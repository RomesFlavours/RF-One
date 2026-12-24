"""Clover employee writes for the hire flow (HIRE_FLOW_001, Product Owner 2026-12-03).

Ported from «Crea in Clover» (REGISTRY_CLOVER_CREATE_001, branch feature/registry-multisite) and extended
with the role update needed at Confirm hire. RF-One writes only these things, in ONE merchant at a time:

  * create one employee with one existing Clover role (`create_employee`);
  * replace the named roles of one existing employee with the roles assigned in Registry (`set_roles`, which sends
    the existing name or, on an explicit Registry save, its updated name, and the complete list of role IDs);
  * align the merchant's role names to the Registry catalog (Product Owner 2026-12-03, Registry is the
    source of roles): rename a role that exists with a different name (`rename_role`, keeping the systemRole read from Clover), create a missing one
    (`create_role`, Clover tier EMPLOYEE).

It never deletes roles or employees and never changes permissions or the Clover tier of an existing role.
Reading is limited to the role catalogue, the employees of the merchant (to read back roles, to recover after
an uncertain answer by custom ID, and to report people whose card link is uncertain).

Writing is OFF unless the installation enables it explicitly with RFONE_CLOVER_EMPLOYEE_CREATE:

    sandbox     -> https://apisandbox.dev.clover.com, token CLOVER_SANDBOX_API_TOKEN__<MERCHANT_ID>;
                   the sandbox merchant may differ from the production one:
                   CLOVER_SANDBOX_MERCHANT_ID__<PRODUCTION_MERCHANT_ID> (optional)
    production  -> https://api.clover.com, the merchant's own token: RFONE_CLOVER_TOKEN__<MERCHANT_ID>, else
                   (WP) CLOVER_API_TOKEN for CLOVER_MERCHANT_ID, (MD) CLOVER_MD_API_TOKEN for CLOVER_MD_MERCHANT_ID
    simulated   -> a local Clover stand-in kept in a JSON file (RFONE_CLOVER_SIMULATOR_FILE), refused
                   unless RF-One runs on a local SQLite database. Used by tests and the local preview;
                   it never contacts Clover.

The token needs EMPLOYEES_R and EMPLOYEES_W. Verified on Clover production with the test employee RF1-TEST-PR50
(2026-12-17): creation, name update and the ONE-ROLE rule — an employee keeps one role, and an update listing
several role IDs answers 200 but keeps only the first one. `set_roles` therefore accepts exactly one role and
refuses anything else without sending it. A write is never retried automatically: an uncertain answer is
resolved first by reading Clover (custom ID for a creation, the employee's roles for an update).
"""
from __future__ import annotations

import json
import os
import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

ENABLE_ENV = "RFONE_CLOVER_EMPLOYEE_CREATE"
SANDBOX_TOKEN_PREFIX = "CLOVER_SANDBOX_API_TOKEN__"
SANDBOX_MERCHANT_PREFIX = "CLOVER_SANDBOX_MERCHANT_ID__"
SIMULATOR_FILE_ENV = "RFONE_CLOVER_SIMULATOR_FILE"
BASE_URLS = {"sandbox": "https://apisandbox.dev.clover.com", "production": "https://api.clover.com"}
MODES = ("sandbox", "production", "simulated")
TIMEOUT_SECONDS = 20
READ_RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0)   # GET only; a write is never retried
PAGE_SIZE = 100
ONE_ROLE_MESSAGE = "Clover keeps one role per employee: nothing was sent."


class WriterNotAvailable(ValueError):
    """Writing is not enabled, or this merchant has no write credentials. Nothing was sent."""


@dataclass
class RoleLookup:
    ok: bool                           # False: Clover could not be read, nothing is sent
    role_ids: list[str] = field(default_factory=list)   # roles whose name equals the RF-One role name
    error: str | None = None


@dataclass
class WriteResult:
    outcome: str                       # CREATED | UPDATED | REFUSED | UNCERTAIN
    employee_id: str | None = None
    status_code: int = 0
    message: str = ""


@dataclass
class FindResult:
    ok: bool                           # False: Clover could not be read, the outcome stays uncertain
    employee_ids: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class EmployeeView:
    employee_id: str
    name: str
    custom_id: str | None
    roles: list[dict]                  # [{"id": ..., "name": ...}]


# Why reading one employee failed (Registry -> Clover, 2026-12-03): a 404 is not the same as Clover being busy.
READ_ID_MISMATCH = "ID_MISMATCH"      # Clover returned another identity; never adopt it
READ_NOT_FOUND = "NOT_FOUND"          # HTTP 404: no such employee in this merchant (link to verify, nothing written)
READ_RATE_LIMITED = "RATE_LIMITED"    # HTTP 429 still after the read retries
READ_NETWORK = "NETWORK"              # no answer (timeout, connection error) after the read retries
READ_UNAVAILABLE = "UNAVAILABLE"      # any other HTTP error (5xx after retries, 401/403, ...) or an unreadable answer


@dataclass
class EmployeeRead:
    view: EmployeeView | None
    problem: str | None = None         # None when `view` is set, else one of READ_*
    status_code: int = 0


class CloverEmployeeWriter(Protocol):
    merchant_id: str
    mode: str

    def find_roles_by_name(self, name: str) -> RoleLookup: ...
    def create_employee(self, *, name: str, custom_id: str, role_id: str) -> WriteResult: ...
    def set_roles(self, employee_id: str, role_ids: list[str], *, name: str) -> WriteResult: ...
    def get_employee(self, employee_id: str) -> EmployeeView | None: ...
    def read_employee(self, employee_id: str) -> EmployeeRead: ...
    def find_by_custom_id(self, custom_id: str) -> FindResult: ...
    def list_roles(self) -> list[dict] | None: ...
    def create_role(self, name: str, system_role: str = "EMPLOYEE") -> WriteResult: ...
    def rename_role(self, role_id: str, name: str, system_role: str) -> WriteResult: ...
    def list_employees(self) -> list[dict] | None: ...


def same_name_key(name) -> str:
    """The same name: identical text, ignoring surrounding spaces and letter case only."""
    return " ".join(str(name or "").split()).casefold()


def enabled_mode() -> str | None:
    mode = os.environ.get(ENABLE_ENV, "").strip().lower()
    return mode if mode in MODES else None


def _italian() -> bool:
    return os.environ.get("RFONE_UI_LANGUAGE") == "it"


PRODUCTION_TOKEN_PREFIX = "RFONE_CLOVER_TOKEN__"


def _production_token(merchant_id: str) -> str | None:
    """The merchant's own token: RFONE_CLOVER_TOKEN__<MERCHANT_ID> (used by the hire flow only, so other code
    that reads CLOVER_* variables is not affected), else the existing WP / MD pairs."""
    own = os.environ.get(PRODUCTION_TOKEN_PREFIX + merchant_id.strip().upper(), "").strip()
    if own:
        return own
    pairs = (("CLOVER_MERCHANT_ID", "CLOVER_API_TOKEN"), ("CLOVER_MD_MERCHANT_ID", "CLOVER_MD_API_TOKEN"))
    for merchant_env, token_env in pairs:
        if os.environ.get(merchant_env, "").strip() == merchant_id:
            return os.environ.get(token_env, "").strip() or None
    return None


def _target_merchant(merchant_id: str, mode: str) -> str:
    if mode == "sandbox":
        return os.environ.get(SANDBOX_MERCHANT_PREFIX + merchant_id.strip().upper(), "").strip() or merchant_id
    return merchant_id


def _token(merchant_id: str, mode: str) -> str | None:
    if mode == "sandbox":
        return os.environ.get(SANDBOX_TOKEN_PREFIX + _target_merchant(merchant_id, mode).upper(), "").strip() or None
    if mode == "production":
        return _production_token(merchant_id)
    return "simulated"


def availability(merchant_id: str) -> str | None:
    """None when a writer can be built for this merchant, else the reason (no network call)."""
    mode = enabled_mode()
    if mode is None:
        return (f"La scrittura su Clover non è abilitata in questa installazione ({ENABLE_ENV} non impostata)."
                if _italian() else f"Writing to Clover is not enabled on this installation ({ENABLE_ENV} is not set).")
    if mode == "simulated":
        if not (os.environ.get("RFONE_DATABASE_URL") or "").startswith("sqlite:///"):
            return ("Il Clover simulato si usa solo con il database locale." if _italian()
                    else "The simulated Clover is only available on a local database.")
        if not os.environ.get(SIMULATOR_FILE_ENV):
            return f"{SIMULATOR_FILE_ENV} is not set."
        return None
    if not _token(merchant_id, mode):
        expected = (SANDBOX_TOKEN_PREFIX + _target_merchant(merchant_id, mode).upper()) if mode == "sandbox" \
            else f"token for {merchant_id}"
        return (f"Mancano le credenziali Clover {mode} del merchant {merchant_id} (atteso {expected})." if _italian()
                else f"No Clover {mode} credentials for merchant {merchant_id} (expected {expected}).")
    return None


def get_writer(merchant_id: str) -> CloverEmployeeWriter:
    reason = availability(merchant_id)
    if reason:
        raise WriterNotAvailable(reason)
    mode = enabled_mode()
    if mode == "simulated":
        return SimulatedCloverEmployeeWriter(merchant_id=merchant_id, path=os.environ[SIMULATOR_FILE_ENV])
    return HttpCloverEmployeeWriter(merchant_id=_target_merchant(merchant_id, mode),
                                    token=_token(merchant_id, mode), mode=mode)


class HttpCloverEmployeeWriter:
    def __init__(self, *, merchant_id: str, token: str, mode: str, session=None):
        import requests
        self.merchant_id, self.mode = merchant_id, mode
        self._base = BASE_URLS[mode]
        self._token = token
        self._session = session or requests.Session()

    def _headers(self):
        return {"Authorization": f"Bearer {self._token}", "Accept": "application/json",
                "Content-Type": "application/json"}

    def _get(self, path, params=None):
        """Reads only, so they are retried when Clover limits the rate (429) or is briefly unavailable (5xx)."""
        import requests
        import time
        for attempt in range(len(READ_RETRY_DELAYS) + 1):
            try:
                response = self._session.get(self._base + path, headers=self._headers(), params=params,
                                             timeout=TIMEOUT_SECONDS)
            except requests.RequestException as exc:
                if attempt < len(READ_RETRY_DELAYS):
                    self._sleep(READ_RETRY_DELAYS[attempt]); continue
                return 0, None, f"network error: {exc.__class__.__name__}"
            if (response.status_code == 429 or response.status_code >= 500) and attempt < len(READ_RETRY_DELAYS):
                self._sleep(READ_RETRY_DELAYS[attempt]); continue
            try:
                data = response.json()
            except ValueError:
                data = None
            return response.status_code, data, None if response.ok else f"HTTP {response.status_code}"

    @staticmethod
    def _sleep(seconds):
        import time
        time.sleep(seconds)

    def _post(self, path, body, success):
        import requests
        try:
            response = self._session.post(self._base + path, headers=self._headers(), json=body,
                                          timeout=TIMEOUT_SECONDS)
        except requests.Timeout:
            return WriteResult("UNCERTAIN", message="Clover did not answer in time.")
        except requests.RequestException as exc:
            # A connection error is still treated as uncertain: RF-One cannot prove nothing was written.
            return WriteResult("UNCERTAIN", message=f"network error: {exc.__class__.__name__}")
        try:
            data = response.json()
        except ValueError:
            data = {}
        status = response.status_code
        if 200 <= status < 300 and isinstance(data, dict) and data.get("id"):
            return WriteResult(success, employee_id=str(data["id"]), status_code=status)
        if 400 <= status < 500 and status not in (408, 409, 429):
            message = (data.get("message") if isinstance(data, dict) else None) or f"HTTP {status}"
            return WriteResult("REFUSED", status_code=status, message=str(message)[:300])
        return WriteResult("UNCERTAIN", status_code=status, message=f"HTTP {status}")

    def find_roles_by_name(self, name):
        wanted, found, offset = same_name_key(name), [], 0
        while True:
            status, data, error = self._get(f"/v3/merchants/{self.merchant_id}/roles",
                                            {"limit": PAGE_SIZE, "offset": offset})
            if error or not isinstance(data, dict):
                return RoleLookup(ok=False, error=error or "unreadable answer")
            elements = data.get("elements") or []
            found += [str(r["id"]) for r in elements if r.get("id") and same_name_key(r.get("name")) == wanted]
            if len(elements) < PAGE_SIZE:
                return RoleLookup(ok=True, role_ids=sorted(set(found)))
            offset += PAGE_SIZE

    def create_employee(self, *, name, custom_id, role_id):
        body = {"name": name, "customId": custom_id, "roles": [{"id": role_id}]}   # no system level: Clover decides
        return self._post(f"/v3/merchants/{self.merchant_id}/employees", body, "CREATED")

    def set_roles(self, employee_id, role_ids, *, name):
        # Clover "update an employee": the requested name and the employee's ONE role, which replaces the
        # current one. Clover keeps only the first of several IDs (production test C1, 2026-12-17), so more
        # than one is refused here and never sent.
        if len(role_ids) != 1:
            return WriteResult("REFUSED", message=ONE_ROLE_MESSAGE)
        body = {"name": name, "roles": [{"id": r} for r in role_ids]}
        result = self._post(f"/v3/merchants/{self.merchant_id}/employees/{employee_id}", body, "UPDATED")
        if result.employee_id is not None and result.employee_id != employee_id:
            return WriteResult("ID_MISMATCH", employee_id=result.employee_id, status_code=result.status_code,
                               message="Clover returned a different employee ID; no link was changed.")
        return result

    def get_employee(self, employee_id):
        return self.read_employee(employee_id).view

    def read_employee(self, employee_id):
        status, data, error = self._get(f"/v3/merchants/{self.merchant_id}/employees/{employee_id}",
                                        {"expand": "roles"})
        if status == 404:
            return EmployeeRead(None, READ_NOT_FOUND, 404)
        if status == 429:
            return EmployeeRead(None, READ_RATE_LIMITED, 429)
        if status == 0:
            return EmployeeRead(None, READ_NETWORK, 0)
        if error or not isinstance(data, dict) or not data.get("id"):
            return EmployeeRead(None, READ_UNAVAILABLE, status)
        if str(data["id"]) != employee_id:
            return EmployeeRead(None, READ_ID_MISMATCH, status)
        expanded = data.get("roles")
        elements = expanded.get("elements") if isinstance(expanded, dict) else None
        # An absent/malformed expansion is NOT proof of zero roles. Replacing
        # roles without a complete read could revoke existing POS permissions.
        if not isinstance(elements, list) or any(not isinstance(r, dict) or not r.get("id") for r in elements):
            return EmployeeRead(None, READ_UNAVAILABLE, status)
        total = expanded.get("total")
        if expanded.get("next") or (isinstance(total, int) and total > len(elements)):
            return EmployeeRead(None, READ_UNAVAILABLE, status)
        roles = [{"id": str(r["id"]), "name": r.get("name") or ""} for r in elements]
        return EmployeeRead(EmployeeView(str(data["id"]), data.get("name") or "", data.get("customId"), roles), None, status)

    def _all(self, path, params=None):
        out, offset = [], 0
        while True:
            status, data, error = self._get(path, {**(params or {}), "limit": PAGE_SIZE, "offset": offset})
            if error or not isinstance(data, dict):
                return None
            elements = data.get("elements") or []
            out += elements
            if len(elements) < PAGE_SIZE:
                return out
            offset += PAGE_SIZE

    def list_roles(self):
        rows = self._all(f"/v3/merchants/{self.merchant_id}/roles")
        return None if rows is None else [{"id": str(r["id"]), "name": r.get("name") or "", "systemRole": r.get("systemRole")}
                                          for r in rows if r.get("id")]

    def create_role(self, name, system_role="EMPLOYEE"):
        return self._post(f"/v3/merchants/{self.merchant_id}/roles", {"name": name, "systemRole": system_role}, "CREATED")

    def rename_role(self, role_id, name, system_role):
        # The new name and the systemRole already read from Clover (the tier is never changed here).
        return self._post(f"/v3/merchants/{self.merchant_id}/roles/{role_id}", {"name": name, "systemRole": system_role}, "UPDATED")

    def list_employees(self):
        rows = self._all(f"/v3/merchants/{self.merchant_id}/employees")
        return None if rows is None else [{"id": str(e["id"]), "name": e.get("name") or "", "email": e.get("email"),
                                           "customId": e.get("customId")} for e in rows if e.get("id") and not e.get("deletedTime")]

    def find_by_custom_id(self, custom_id):
        found, offset = [], 0
        while True:
            status, data, error = self._get(f"/v3/merchants/{self.merchant_id}/employees",
                                            {"filter": f"customId={custom_id}", "limit": PAGE_SIZE, "offset": offset})
            if error or not isinstance(data, dict):
                return FindResult(ok=False, error=error or "unreadable answer")
            elements = data.get("elements") or []
            # The filter is not trusted: only an exact custom ID counts.
            found += [str(e["id"]) for e in elements if e.get("customId") == custom_id and e.get("id")]
            if len(elements) < PAGE_SIZE:
                return FindResult(ok=True, employee_ids=sorted(set(found)))
            offset += PAGE_SIZE


# ---------------------------------------------------------------------------
# Simulated Clover (local preview and tests only)
# ---------------------------------------------------------------------------

_SIM_LOCK = threading.Lock()


class SimulatedCloverEmployeeWriter:
    """A JSON file per installation: {"merchants": {mid: {"roles": [{id,name}], "employees": {id: {...}}}},
    "faults": [{"merchant": mid, "action": "create"|"set_roles", "kind": "timeout_after"|"timeout_before"|"refuse"}]}.
    A fault is consumed once. `timeout_after` applies the write and then answers UNCERTAIN, like a lost answer;
    `partial` (set_roles) answers UPDATED but leaves the roles as they were (seen on Clover, C1 2026-12-17);
    `set_roles` refuses more or fewer than one role, like the HTTP writer; `readback_fail` (set_roles) applies the write and makes the
    next read fail."""

    mode = "simulated"

    def __init__(self, *, merchant_id: str, path: str):
        self.merchant_id = merchant_id
        self.path = Path(path)

    def _load(self):
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {"merchants": {}, "faults": []}

    def _save(self, data):
        self.path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")

    def _merchant(self, data):
        return data.setdefault("merchants", {}).setdefault(self.merchant_id, {"roles": [], "employees": {}})

    def _fault(self, data, action):
        for fault in list(data.get("faults") or []):
            if fault.get("merchant") == self.merchant_id and fault.get("action") == action:
                data["faults"].remove(fault)
                return fault.get("kind")
        return None

    def find_roles_by_name(self, name):
        with _SIM_LOCK:
            merchant = self._merchant(self._load())
        wanted = same_name_key(name)
        return RoleLookup(ok=True, role_ids=sorted(r["id"] for r in merchant["roles"] if same_name_key(r["name"]) == wanted))

    def create_employee(self, *, name, custom_id, role_id):
        with _SIM_LOCK:
            data = self._load(); merchant = self._merchant(data); fault = self._fault(data, "create")
            if fault == "refuse":
                self._save(data); return WriteResult("REFUSED", status_code=400, message="Simulated refusal.")
            if fault == "timeout_before":
                self._save(data); return WriteResult("UNCERTAIN", message="Clover did not answer in time.")
            employee_id = "SIM" + secrets.token_hex(5).upper()
            merchant["employees"][employee_id] = {"name": name, "customId": custom_id, "roles": [role_id]}
            self._save(data)
        if fault == "timeout_after":
            return WriteResult("UNCERTAIN", message="Clover did not answer in time.")
        return WriteResult("CREATED", employee_id=employee_id, status_code=200)

    def set_roles(self, employee_id, role_ids, *, name):
        with _SIM_LOCK:
            data = self._load(); merchant = self._merchant(data); fault = self._fault(data, "set_roles")
            employee = merchant["employees"].get(employee_id)
            if employee is None or fault == "refuse":
                self._save(data); return WriteResult("REFUSED", status_code=404 if employee is None else 400,
                                                     message="Employee not found." if employee is None else "Simulated refusal.")
            if fault == "timeout_before":
                self._save(data); return WriteResult("UNCERTAIN", message="Clover did not answer in time.")
            if len(role_ids) != 1:                          # same contract as the HTTP writer
                self._save(data); return WriteResult("REFUSED", message=ONE_ROLE_MESSAGE)
            if fault != "partial":
                employee["roles"] = list(role_ids)
            employee["name"] = name
            if fault == "readback_fail":
                merchant["fail_next_read"] = True
            self._save(data)
        if fault == "timeout_after":
            return WriteResult("UNCERTAIN", message="Clover did not answer in time.")
        return WriteResult("UPDATED", employee_id=employee_id, status_code=200)

    def get_employee(self, employee_id):
        return self.read_employee(employee_id).view

    def read_employee(self, employee_id):
        """`read_faults` {employee_id: "rate_limited"|"network"|"unavailable"} fails every read of that employee."""
        with _SIM_LOCK:
            data = self._load(); merchant = self._merchant(data)
            if merchant.pop("fail_next_read", False):
                self._save(data); return EmployeeRead(None, READ_NETWORK, 0)
        fault = (merchant.get("read_faults") or {}).get(employee_id)
        if fault:
            return {"rate_limited": EmployeeRead(None, READ_RATE_LIMITED, 429), "network": EmployeeRead(None, READ_NETWORK, 0)
                    }.get(fault, EmployeeRead(None, READ_UNAVAILABLE, 503))
        employee = merchant["employees"].get(employee_id)
        if employee is None:
            return EmployeeRead(None, READ_NOT_FOUND, 404)
        names = {r["id"]: r["name"] for r in merchant["roles"]}
        return EmployeeRead(EmployeeView(employee_id, employee.get("name", ""), employee.get("customId"),
                                         [{"id": r, "name": names.get(r, "")} for r in employee.get("roles", [])]), None, 200)

    def find_by_custom_id(self, custom_id):
        with _SIM_LOCK:
            merchant = self._merchant(self._load())
        return FindResult(ok=True, employee_ids=sorted(i for i, e in merchant["employees"].items() if e.get("customId") == custom_id))

    def list_roles(self):
        with _SIM_LOCK:
            merchant = self._merchant(self._load())
        return [{"id": r["id"], "name": r["name"], "systemRole": r.get("systemRole", "EMPLOYEE")} for r in merchant["roles"]]

    def create_role(self, name, system_role="EMPLOYEE"):
        with _SIM_LOCK:
            data = self._load(); merchant = self._merchant(data); fault = self._fault(data, "create_role")
            if fault == "refuse":
                self._save(data); return WriteResult("REFUSED", status_code=400, message="Simulated refusal.")
            role_id = "SIMROLE" + secrets.token_hex(4).upper()
            merchant["roles"].append({"id": role_id, "name": name, "systemRole": system_role})
            self._save(data)
        if fault == "timeout_after":
            return WriteResult("UNCERTAIN", message="Clover did not answer in time.")
        return WriteResult("CREATED", employee_id=role_id, status_code=200)

    def rename_role(self, role_id, name, system_role):
        with _SIM_LOCK:
            data = self._load(); merchant = self._merchant(data)
            role = next((r for r in merchant["roles"] if r["id"] == role_id), None)
            if role is None:
                self._save(data); return WriteResult("REFUSED", status_code=404, message="Role not found.")
            role["name"] = name
            role["systemRole"] = system_role
            self._save(data)
        return WriteResult("UPDATED", employee_id=role_id, status_code=200)

    def list_employees(self):
        with _SIM_LOCK:
            merchant = self._merchant(self._load())
        return [{"id": i, "name": e.get("name", ""), "email": e.get("email"), "customId": e.get("customId")}
                for i, e in merchant["employees"].items()]
