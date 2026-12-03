"""The Clover calls of the POS prototype (POS_MD_PROTOTYPE_001).

Credentials never leave the server: the token is read from the environment of the web service
(`RFONE_POS_CLOVER_TOKEN__<MERCHANT_ID>`, filled from Secrets Manager). A POS-specific variable name keeps
the existing Clover writers (hire flow) unaffected by this token.

Mode, `RFONE_POS_CLOVER_MODE`:
    production -> https://api.clover.com
    simulated  -> an in-memory stand-in (tests and local preview only; refused on a non-SQLite database)
    unset      -> the POS shows that Clover is not configured and sends nothing.

Writes are never retried automatically. A write without a clear answer (timeout, connection drop, 5xx) is
reported as uncertain: the caller must check Clover (order marker) before trying again. Reads retry on rate
limits and transient errors.

Catalog: categories in Clover order, the items of each category in Clover order, item modifier groups and
their limits (minRequired / maxAllowed), read live because RF-One's Clover download does not keep the
item -> modifier group links, the limits or the ordering. Cached in memory for a few minutes.
"""
from __future__ import annotations

import copy
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

MODE_ENV = "RFONE_POS_CLOVER_MODE"
TOKEN_PREFIX = "RFONE_POS_CLOVER_TOKEN__"
BASE_URL = "https://api.clover.com"
TIMEOUT_SECONDS = 25
READ_RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0)
CATALOG_TTL_SECONDS = 600
PAGE = 1000


class CloverNotConfigured(RuntimeError):
    """No Clover mode or no token for this merchant: nothing can be sent."""


@dataclass
class CallResult:
    ok: bool
    status: int = 0
    body: Any = None
    uncertain: bool = False     # a write whose outcome is unknown
    message: str = ""


def configured_mode() -> str | None:
    mode = os.environ.get(MODE_ENV, "").strip().lower()
    return mode if mode in ("production", "simulated") else None


# ---------------------------------------------------------------------------
# Catalog assembly (shared by the real client and the simulator)
# ---------------------------------------------------------------------------


def build_catalog(categories: list[dict], category_items: dict[str, list[str]], items: list[dict],
                  groups: list[dict]) -> dict:
    """Clover lists -> the catalog the POS shows and validates against."""
    group_map = {}
    for g in groups:
        if g.get("deleted"):
            continue
        mods = [{"id": mo["id"], "name": mo.get("name") or "", "price": int(mo.get("price") or 0)}
                for mo in (g.get("modifiers") or {}).get("elements", []) if not mo.get("deleted")]
        group_map[g["id"]] = {
            "id": g["id"], "name": g.get("name") or "",
            "min": g.get("minRequired"), "max": g.get("maxAllowed"),
            "show_by_default": g.get("showByDefault", True) is not False,
            "modifiers": mods,
        }
    item_map = {}
    for it in items:
        if it.get("deleted") or it.get("hidden"):
            continue
        gids = [g["id"] for g in (it.get("modifierGroups") or {}).get("elements", []) if g.get("id") in group_map]
        gids.sort(key=lambda gid: 0 if group_map[gid]["show_by_default"] else 1)
        item_map[it["id"]] = {
            "id": it["id"], "name": it.get("name") or "", "price": int(it.get("price") or 0),
            "price_type": it.get("priceType") or "FIXED",
            "available": it.get("available", True) is not False, "groups": gids,
        }
    cats = []
    for c in sorted((c for c in categories if not c.get("deleted")), key=lambda c: (c.get("sortOrder") is None, c.get("sortOrder") or 0)):
        ids = [i for i in category_items.get(c["id"], []) if i in item_map]
        cats.append({"id": c["id"], "name": c.get("name") or "", "items": ids})
    return {"categories": cats, "items": item_map, "groups": group_map,
            "fetched_at": datetime.now(timezone.utc).isoformat()}


# ---------------------------------------------------------------------------
# Real client
# ---------------------------------------------------------------------------


class HttpCloverPos:
    mode = "production"

    def __init__(self, merchant_id: str, token: str):
        self.merchant_id, self._token = merchant_id, token

    def _request(self, method: str, path: str, body: dict | None = None) -> CallResult:
        url = f"{BASE_URL}/v3/merchants/{self.merchant_id}{path}"
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, method=method, data=data, headers={
            "Authorization": f"Bearer {self._token}", "Accept": "application/json",
            "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as r:
                raw = r.read()
                return CallResult(True, r.status, json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")[:500]
            try:
                parsed = json.loads(text)
                msg = parsed.get("message") or parsed.get("details") or text
            except ValueError:
                msg = text
            # 5xx on a write: Clover may have done it anyway.
            return CallResult(False, e.code, text, uncertain=(method != "GET" and e.code >= 500), message=str(msg))
        except Exception as e:  # timeout, connection reset, DNS...
            return CallResult(False, 0, None, uncertain=(method != "GET"), message=f"{type(e).__name__}: {e}")

    def _get(self, path: str) -> CallResult:
        result = self._request("GET", path)
        for delay in READ_RETRY_DELAYS:
            if result.ok or not (result.status in (0, 429) or result.status >= 500):
                break
            time.sleep(delay)
            result = self._request("GET", path)
        return result

    def _get_all(self, path: str) -> list[dict]:
        out, offset = [], 0
        sep = "&" if "?" in path else "?"
        while True:
            r = self._get(f"{path}{sep}limit={PAGE}&offset={offset}")
            if not r.ok:
                raise RuntimeError(f"Clover read failed ({r.status}): {r.message}")
            els = (r.body or {}).get("elements", [])
            out.extend(els)
            if len(els) < PAGE:
                return out
            offset += PAGE

    def fetch_catalog(self) -> dict:
        categories = self._get_all("/categories")
        category_items = {}
        for c in categories:
            category_items[c["id"]] = [i["id"] for i in self._get_all(f"/categories/{c['id']}/items")]
            time.sleep(0.07)   # stay well below Clover's per-token rate limit
        items = self._get_all("/items?expand=modifierGroups")
        groups = self._get_all("/modifier_groups?expand=modifiers")
        return build_catalog(categories, category_items, items, groups)

    def create_order(self, order_cart: dict) -> CallResult:
        return self._request("POST", "/atomic_order/orders", {"orderCart": order_cart})

    def update_order(self, order_id: str, fields: dict) -> CallResult:
        return self._request("POST", f"/orders/{order_id}", fields)

    def find_order_by_marker(self, marker: str, since_ms: int) -> CallResult:
        """Look for an order created since `since_ms` whose note carries `marker`.
        ok=False: Clover could not be read, the outcome stays uncertain."""
        r = self._get(f"/orders?filter=createdTime%3E%3D{since_ms}&limit=200&orderBy=createdTime%20DESC")
        if not r.ok:
            return r
        found = [o for o in (r.body or {}).get("elements", []) if marker in (o.get("note") or "")]
        return CallResult(True, r.status, found[0] if found else None)

    def get_order(self, order_id: str) -> CallResult:
        return self._get(f"/orders/{order_id}?expand=lineItems")

    def print_order(self, order_id: str) -> CallResult:
        return self._request("POST", "/print_event", {"orderRef": {"id": order_id}})

    def get_print_event(self, event_id: str) -> CallResult:
        return self._get(f"/print_event/{event_id}")


# ---------------------------------------------------------------------------
# Simulator (tests, local preview)
# ---------------------------------------------------------------------------


SAMPLE_RAW = {
    "categories": [{"id": "CATAPP", "name": "Appetizers", "sortOrder": 0},
                   {"id": "CATPASTA", "name": "Pasta", "sortOrder": 1},
                   {"id": "CATBEV", "name": "Beverages", "sortOrder": 2}],
    "category_items": {"CATAPP": ["ITBRU", "ITCAL"], "CATPASTA": ["ITCARB", "ITBOL", "ITHID"], "CATBEV": ["ITSODA"]},
    "items": [
        {"id": "ITBRU", "name": "Bruschetta", "price": 1100, "modifierGroups": {"elements": [{"id": "MGREM"}]}},
        {"id": "ITCAL", "name": "Calamari", "price": 1600},
        {"id": "ITCARB", "name": "Carbonara", "price": 1900,
         "modifierGroups": {"elements": [{"id": "MGTYPE"}, {"id": "MGADD"}]}},
        {"id": "ITBOL", "name": "Bolognese", "price": 1900, "modifierGroups": {"elements": [{"id": "MGTYPE"}]}},
        {"id": "ITHID", "name": "Hidden dish", "price": 100, "hidden": True},
        {"id": "ITSODA", "name": "US-Soda Can", "price": 350},
    ],
    "groups": [
        {"id": "MGTYPE", "name": "Pasta Type", "minRequired": 1, "maxAllowed": 1,
         "modifiers": {"elements": [{"id": "MOFET", "name": "Fettuccine", "price": 0},
                                    {"id": "MOGF", "name": "Gluten free", "price": 300}]}},
        {"id": "MGADD", "name": "Add/Extra", "minRequired": None, "maxAllowed": 2,
         "modifiers": {"elements": [{"id": "MOPAN", "name": "Pancetta", "price": 400},
                                    {"id": "MOPEC", "name": "Pecorino", "price": 200},
                                    {"id": "MOEGG", "name": "Egg", "price": 150}]}},
        {"id": "MGREM", "name": "Remove", "minRequired": None, "maxAllowed": None,
         "modifiers": {"elements": [{"id": "MOGAR", "name": "No garlic", "price": 0}]}},
    ],
}


class SimulatedCloverPos:
    """In-memory Clover. `fail` injects outcomes for the next calls, e.g. {"create": "timeout_after"}:
    "timeout_after" = the order IS created but the answer is lost; "timeout_before" = nothing created;
    "refuse" = 400. {"print": "refuse" | "timeout"}."""

    mode = "simulated"

    def __init__(self, merchant_id: str, raw: dict | None = None):
        self.merchant_id = merchant_id
        self.raw = copy.deepcopy(raw or SAMPLE_RAW)
        self.orders: dict[str, dict] = {}
        self.print_events: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail: dict[str, str] = {}
        self._lock = threading.Lock()

    def _id(self) -> str:
        return secrets.token_hex(7).upper()[:13]

    def fetch_catalog(self) -> dict:
        self.calls.append(("GET", "catalog"))
        r = self.raw
        return build_catalog(r["categories"], r["category_items"], r["items"], r["groups"])

    def create_order(self, order_cart: dict) -> CallResult:
        with self._lock:
            self.calls.append(("POST", "atomic_order"))
            mode = self.fail.pop("create", None)
            if mode == "refuse":
                return CallResult(False, 400, "bad request", message="Bad Request")
            if mode == "timeout_before":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            oid = self._id()
            order = {"id": oid, "title": order_cart.get("title"), "note": order_cart.get("note"),
                     "state": "open", "createdTime": int(time.time() * 1000),
                     "lineItems": {"elements": [dict(li, id=self._id(), printed=False) for li in order_cart.get("lineItems", [])]}}
            self.orders[oid] = order
            if mode == "timeout_after":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            return CallResult(True, 200, copy.deepcopy(order))

    def update_order(self, order_id: str, fields: dict) -> CallResult:
        self.calls.append(("POST", "order_update"))
        if order_id not in self.orders:
            return CallResult(False, 404, "not found", message="Not Found")
        self.orders[order_id].update(fields)
        return CallResult(True, 200, copy.deepcopy(self.orders[order_id]))

    def find_order_by_marker(self, marker: str, since_ms: int) -> CallResult:
        self.calls.append(("GET", "orders_by_marker"))
        for o in self.orders.values():
            if marker in (o.get("note") or "") and o["createdTime"] >= since_ms:
                return CallResult(True, 200, copy.deepcopy(o))
        return CallResult(True, 200, None)

    def get_order(self, order_id: str) -> CallResult:
        o = self.orders.get(order_id)
        return CallResult(True, 200, copy.deepcopy(o)) if o else CallResult(False, 404, message="Not Found")

    def print_order(self, order_id: str) -> CallResult:
        self.calls.append(("POST", "print_event"))
        mode = self.fail.pop("print", None)
        if mode == "refuse":
            return CallResult(False, 400, "no printer", message="No order printer available")
        if mode == "timeout":
            return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
        eid = self._id()
        ev = {"id": eid, "orderRef": {"id": order_id}, "deviceRef": {"id": "SIMDEVICE"}, "state": "CREATED"}
        self.print_events[eid] = ev
        return CallResult(True, 200, copy.deepcopy(ev))

    def complete_print(self, event_id: str) -> None:
        """Test helper: the device printed the job (Clover then forgets the event)."""
        ev = self.print_events.pop(event_id)
        for li in self.orders[ev["orderRef"]["id"]]["lineItems"]["elements"]:
            li["printed"] = True

    def get_print_event(self, event_id: str) -> CallResult:
        ev = self.print_events.get(event_id)
        if ev is None:
            return CallResult(False, 400, '{"message":"The print event is missing"}', message="The print event is missing")
        return CallResult(True, 200, copy.deepcopy(ev))


# ---------------------------------------------------------------------------
# Factory and catalog cache
# ---------------------------------------------------------------------------

_SIMULATORS: dict[str, SimulatedCloverPos] = {}
_CATALOG: dict[str, tuple[float, dict]] = {}
_CATALOG_LOCK = threading.Lock()


def client_for(merchant_id: str, *, database_url: str = ""):
    mode = configured_mode()
    if mode is None:
        raise CloverNotConfigured("Clover is not configured for the POS on this server.")
    if mode == "simulated":
        if database_url and not database_url.startswith("sqlite"):
            raise CloverNotConfigured("The simulated Clover is refused on a shared database.")
        return _SIMULATORS.setdefault(merchant_id, SimulatedCloverPos(merchant_id))
    token = os.environ.get(TOKEN_PREFIX + merchant_id.upper(), "").strip()
    if not token:
        raise CloverNotConfigured(f"No Clover credential for merchant {merchant_id} on this server.")
    return HttpCloverPos(merchant_id, token)


def catalog(client, *, refresh: bool = False) -> dict:
    """The catalog of the client's merchant, cached CATALOG_TTL_SECONDS. A failed refresh keeps serving the
    last good copy; with no copy at all the error goes to the caller."""
    key = f"{client.mode}:{client.merchant_id}"
    with _CATALOG_LOCK:
        hit = _CATALOG.get(key)
        if hit and not refresh and time.time() - hit[0] < CATALOG_TTL_SECONDS:
            return hit[1]
        try:
            fresh = client.fetch_catalog()
        except Exception:
            if hit:
                return hit[1]
            raise
        _CATALOG[key] = (time.time(), fresh)
        return fresh


def reset_for_tests() -> None:
    _SIMULATORS.clear()
    _CATALOG.clear()
