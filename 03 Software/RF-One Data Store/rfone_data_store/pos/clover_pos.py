"""The Clover calls of the POS prototype (POS_MD_PROTOTYPE_001).

Credentials never leave the server: the token is read from the environment of the web service
(`RFONE_POS_CLOVER_TOKEN__<MERCHANT_ID>`, filled from Secrets Manager). A POS-specific variable name keeps
the existing Clover writers (hire flow) unaffected by this token.

Mode, `RFONE_POS_CLOVER_MODE`:
    production -> https://api.clover.com
    simulated  -> an in-memory stand-in (tests and local preview only; refused on a non-SQLite database)
    unset      -> the POS shows that Clover is not configured and sends nothing.

Writes are never retried automatically, except after Clover's "too many requests" (429), which means Clover did
nothing. A write without a clear answer (timeout, connection drop, 5xx) is reported as uncertain: the caller must
check Clover (order marker) before trying again. Reads retry on rate limits and transient errors.

Pacing (Shelbi, 18 Dec 2026: seven servers sending at once must all go through). Clover allows 16 requests a
second and 5 at the same time per token (docs.clover.com/dev/docs/api-usage-rate-limits). Going over is answered
with 429, and on 16 Dec 2026 a burst like that left orders without their server. Every call now waits for its
turn in this process: at most RFONE_POS_CLOVER_RATE calls a second (default 7) and RFONE_POS_CLOVER_CONCURRENT at
the same time (default 2). The web service runs 2 Gunicorn workers per instance, so one instance stays at 14 a
second and 4 at once, under Clover's limits. App Runner can start more instances under heavy load (each paces
itself); the 429 retry stays as the safety net for that case.

Catalog: categories in Clover order, the items of each category in Clover order, item modifier groups and
their limits (minRequired / maxAllowed), read live because RF-One's Clover download does not keep the
item -> modifier group links, the limits or the ordering. Kept in memory and refreshed in the background.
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
PRINT_DEVICE_PREFIX = "RFONE_POS_PRINT_DEVICE_"
BASE_URL = "https://api.clover.com"
TIMEOUT_SECONDS = 25
READ_RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0)
WRITE_RETRY_DELAYS = (0.5, 1.0, 2.0)   # only after a 429: Clover did nothing
CATALOG_TTL_SECONDS = 300        # after this the kept copy is still served at once and refreshed behind it
CATALOG_MAX_AGE_SECONDS = 6 * 3600   # older than this (refresh failing for hours) the copy is not served
CATEGORY_READERS = 2             # parallel category reads, well below Clover's per-token limit
PAGE = 1000
RATE_ENV = "RFONE_POS_CLOVER_RATE"
CONCURRENT_ENV = "RFONE_POS_CLOVER_CONCURRENT"
BULK_ENV = "RFONE_POS_CLOVER_BULK"
DEFAULT_RATE = 7.0
DEFAULT_CONCURRENT = 2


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
# Pacing: every Clover call of this process takes its turn
# ---------------------------------------------------------------------------


class Pacer:
    """Calls start at least 1/rate seconds apart, and at most `concurrent` run at the same time. rate <= 0 turns
    pacing off (tests of other things)."""

    def __init__(self, rate: float, concurrent: int):
        self.rate = float(rate)
        self._slots = threading.BoundedSemaphore(max(1, int(concurrent)))
        self._lock = threading.Lock()
        self._next = 0.0

    def __enter__(self):
        if self.rate <= 0:
            return self
        self._slots.acquire()
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + 1.0 / self.rate
        if start > now:
            time.sleep(start - now)
        return self

    def __exit__(self, *exc):
        if self.rate > 0:
            self._slots.release()
        return False


_PACERS: dict[str, Pacer] = {}
_PACERS_LOCK = threading.Lock()


def _env_number(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def pacer_for(merchant_id: str) -> Pacer:
    with _PACERS_LOCK:
        p = _PACERS.get(merchant_id)
        if p is None:
            p = _PACERS[merchant_id] = Pacer(_env_number(RATE_ENV, DEFAULT_RATE),
                                             int(_env_number(CONCURRENT_ENV, DEFAULT_CONCURRENT)))
        return p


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
        # Clover's bulk_line_items needs each line's price and name; off until tried on the real Clover.
        self.bulk = os.environ.get(BULK_ENV, "").strip() == "1"

    def _request(self, method: str, path: str, body: dict | None = None) -> CallResult:
        """One call. A write Clover refuses for "too many requests" (429) was not carried out, so it is
        tried again after a pause: on 16 Dec 2026 such a refusal left two Mount Dora orders without their
        server and one unprinted. Any other refusal or unclear answer goes back to the caller as it is."""
        result = self._paced(method, path, body)
        if method != "GET":                                # reads have their own retries in _get
            for delay in WRITE_RETRY_DELAYS:
                if result.status != 429:
                    break
                time.sleep(delay)
                result = self._paced(method, path, body)
        return result

    def _paced(self, method: str, path: str, body: dict | None = None) -> CallResult:
        with pacer_for(self.merchant_id):
            return self._request_once(method, path, body)

    def _request_once(self, method: str, path: str, body: dict | None = None) -> CallResult:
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
        """Categories, items and modifier groups read at the same time; the items of each category (the
        only per-category call, needed for Clover's order inside the category) a few at a time. Before
        4 Dec 2026 every category was read one after the other, which made the first load of the menu slow."""
        from concurrent.futures import ThreadPoolExecutor

        def category_items_of(category_id):
            return category_id, [i["id"] for i in self._get_all(f"/categories/{category_id}/items")]

        with ThreadPoolExecutor(max_workers=CATEGORY_READERS + 2) as pool:
            items_f = pool.submit(self._get_all, "/items?expand=modifierGroups")
            groups_f = pool.submit(self._get_all, "/modifier_groups?expand=modifiers")
            categories = self._get_all("/categories")
            with ThreadPoolExecutor(max_workers=CATEGORY_READERS) as readers:
                category_items = dict(readers.map(category_items_of, [c["id"] for c in categories if not c.get("deleted")]))
            items, groups = items_f.result(), groups_f.result()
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

    def orders_since(self, since_ms: int) -> CallResult:
        """Read only: the orders created since `since_ms` (newest first, up to 200), body = list.
        Used to find a bill a server already opened for a table on the Clover station."""
        r = self._get(f"/orders?filter=createdTime%3E%3D{since_ms}&limit=200&orderBy=createdTime%20DESC")
        if not r.ok:
            return r
        return CallResult(True, r.status, list((r.body or {}).get("elements", [])))

    def get_order(self, order_id: str) -> CallResult:
        return self._get(f"/orders/{order_id}?expand=lineItems,lineItems.modifications")

    # Additions to an order already on Clover (Add to order). One line per call: an inventory line built by
    # Clover from the item's current price and taxes, then each modifier applied to that line.
    def add_line_item(self, order_id: str, line: dict) -> CallResult:
        return self._request("POST", f"/orders/{order_id}/line_items", line)

    def add_modification(self, order_id: str, line_item_id: str, modification: dict) -> CallResult:
        return self._request("POST", f"/orders/{order_id}/line_items/{line_item_id}/modifications", modification)

    def delete_line_item(self, order_id: str, line_item_id: str) -> CallResult:
        return self._request("DELETE", f"/orders/{order_id}/line_items/{line_item_id}")

    def update_line_item(self, order_id: str, line_item_id: str, fields: dict) -> CallResult:
        """Used to clear the `printed` mark of a waiting item when it is fired."""
        return self._request("POST", f"/orders/{order_id}/line_items/{line_item_id}", fields)

    def add_line_items_bulk(self, order_id: str, lines: list[dict]) -> CallResult:
        """Several lines in one call (docs.clover.com/dev/docs/creating-custom-orders, bulk_line_items). The
        body is the list of new lines, in the order sent."""
        r = self._request("POST", f"/orders/{order_id}/bulk_line_items", {"items": lines})
        if r.ok:
            body = r.body
            if isinstance(body, dict):
                body = body.get("elements") if isinstance(body.get("elements"), list) else body.get("items")
            return CallResult(True, r.status, body if isinstance(body, list) else None)
        return r

    def checkout_total(self, order_cart: dict) -> CallResult:
        """Clover's own calculation (items, modifiers, taxes) of a cart, without creating anything."""
        return self._request("POST", "/atomic_order/checkouts", {"orderCart": order_cart})

    def print_order(self, order_id: str) -> CallResult:
        """Clover prints on the merchant's default firing device. RFONE_POS_PRINT_DEVICE_<merchant> names
        another device; if Clover refuses it, the order still prints on the default one."""
        body = {"orderRef": {"id": order_id}}
        device = os.environ.get(PRINT_DEVICE_PREFIX + self.merchant_id.upper(), "").strip()
        if device:
            res = self._request("POST", "/print_event", {**body, "deviceRef": {"id": device}})
            if res.ok or res.uncertain:
                return res
        return self._request("POST", "/print_event", body)

    def get_print_event(self, event_id: str) -> CallResult:
        return self._get(f"/print_event/{event_id}")


# ---------------------------------------------------------------------------
# Simulator (tests, local preview)
# ---------------------------------------------------------------------------


SAMPLE_RAW = {
    "categories": [{"id": "CATAPP", "name": "Appetizers", "sortOrder": 0},
                   {"id": "CATPASTA", "name": "Pasta", "sortOrder": 1},
                   {"id": "CATBEV", "name": "Beverages", "sortOrder": 2},
                   {"id": "CATOTHER", "name": "Other", "sortOrder": 3}],
    "category_items": {"CATAPP": ["ITBRU", "ITCAL"], "CATPASTA": ["ITCARB", "ITBOL", "ITHID"], "CATBEV": ["ITSODA"], "CATOTHER": ["ITGUEST", "ITPASTALB"]},
    "items": [
        {"id": "ITBRU", "name": "Bruschetta", "price": 1100, "modifierGroups": {"elements": [{"id": "MGREM"}]}},
        {"id": "ITCAL", "name": "Calamari", "price": 1600},
        {"id": "ITCARB", "name": "Carbonara", "price": 1900,
         "modifierGroups": {"elements": [{"id": "MGTYPE"}, {"id": "MGADD"}]}},
        {"id": "ITBOL", "name": "Bolognese", "price": 1900, "modifierGroups": {"elements": [{"id": "MGTYPE"}]}},
        {"id": "ITHID", "name": "Hidden dish", "price": 100, "hidden": True},
        {"id": "ITSODA", "name": "US-Soda Can", "price": 350},
        {"id": "ITGUEST", "name": "# Guest", "price": 0, "priceType": "PER_UNIT"},
        {"id": "ITPASTALB", "name": "Fresh Pasta - By the Pound", "price": 1200, "priceType": "PER_UNIT"},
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
        self.printed_tickets: list[dict] = []     # what each print request put on paper (line ids)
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
            # The two refusals the real Clover gave on 4 Dec 2026, so tests catch them.
            items = {it["id"]: it for it in self.raw["items"]}
            for li in order_cart.get("lineItems", []):
                if (items.get(li["item"]["id"]) or {}).get("priceType") == "PER_UNIT" and not li.get("unitQty"):
                    return CallResult(False, 400, "No unit qty specified", message="No unit qty specified")
                if any("name" not in mo or "amount" not in mo for mo in li.get("modifications") or []):
                    return CallResult(False, 400, "validation", message="The operation could not be completed due to a data validation error.")
            if mode == "timeout_before":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            oid = self._id()
            order = {"id": oid, "title": order_cart.get("title"), "note": order_cart.get("note"),
                     "state": "open", "paymentState": "OPEN", "createdTime": int(time.time() * 1000),
                     "total": self._total(order_cart.get("lineItems", [])),
                     "lineItems": {"elements": [self._line(li) for li in order_cart.get("lineItems", [])]}}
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

    def orders_since(self, since_ms: int) -> CallResult:
        self.calls.append(("GET", "orders_since"))
        if self.fail.pop("list", None) == "error":
            return CallResult(False, 503, "unavailable", message="Service Unavailable")
        found = [copy.deepcopy(o) for o in self.orders.values() if o["createdTime"] >= since_ms]
        return CallResult(True, 200, sorted(found, key=lambda o: -o["createdTime"]))

    def add_station_order(self, title: str, *, total: int = 0, employee: str = "", payment_state: str = "OPEN",
                          state: str = "locked", created_ms: int | None = None) -> str:
        """Tests and the local preview: a bill opened on the Clover station's table map (Clover Dining
        writes the title "In 05 - Main Dining Room", no note, state locked)."""
        oid = self._id()
        self.orders[oid] = {"id": oid, "title": title, "note": None, "state": state, "paymentState": payment_state,
                            "createdTime": created_ms if created_ms is not None else int(time.time() * 1000),
                            "total": total, "employee": {"id": "EMP" + oid[:5], "name": employee},
                            "lineItems": {"elements": []}}
        return oid

    def get_order(self, order_id: str) -> CallResult:
        self.calls.append(("GET", "order"))
        if self.fail.pop("read", None) == "error":
            return CallResult(False, 503, "unavailable", message="Service Unavailable")
        o = self.orders.get(order_id)
        return CallResult(True, 200, copy.deepcopy(o)) if o else CallResult(False, 404, message="Not Found")

    def _line(self, li: dict) -> dict:
        mods = [dict(mo, id=self._id()) for mo in li.get("modifications") or []]
        out = {k: v for k, v in li.items() if k != "modifications"}
        return dict(out, id=self._id(), printed=bool(li.get("printed")), modifications={"elements": mods})

    def _total(self, lines: list[dict]) -> int:
        prices = {it["id"]: int(it.get("price") or 0) for it in self.raw["items"]}
        total = 0
        for li in lines:
            mods = li.get("modifications") or []
            if isinstance(mods, dict):
                mods = mods.get("elements", [])
            total += prices.get(li["item"]["id"], 0) + sum(int(mo.get("amount") or 0) for mo in mods)
        return total

    def _write(self, key: str):
        """Injected outcome of the next write of this kind: None, "refuse", "timeout_before", "timeout_after"."""
        return self.fail.pop(key, None)

    def add_line_item(self, order_id: str, line: dict) -> CallResult:
        with self._lock:
            self.calls.append(("POST", "line_item"))
            mode = self._write("line")
            o = self.orders.get(order_id)
            if o is None:
                return CallResult(False, 404, "not found", message="Not Found")
            if mode == "refuse":
                return CallResult(False, 400, "bad request", message="Bad Request")
            if mode == "timeout_before":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            li = self._line(dict(line, modifications=[]))
            o["lineItems"]["elements"].append(li)
            if mode == "timeout_after":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            return CallResult(True, 200, copy.deepcopy(li))

    def add_modification(self, order_id: str, line_item_id: str, modification: dict) -> CallResult:
        with self._lock:
            self.calls.append(("POST", "modification"))
            mode = self._write("mod")
            o = self.orders.get(order_id)
            li = next((x for x in (o or {}).get("lineItems", {}).get("elements", []) if x["id"] == line_item_id), None)
            if li is None:
                return CallResult(False, 404, "not found", message="Not Found")
            if mode == "refuse":
                return CallResult(False, 400, "bad request", message="Bad Request")
            if mode == "timeout_before":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            mo = dict(modification, id=self._id())
            li["modifications"]["elements"].append(mo)
            if mode == "timeout_after":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            return CallResult(True, 200, copy.deepcopy(mo))

    def delete_line_item(self, order_id: str, line_item_id: str) -> CallResult:
        with self._lock:
            self.calls.append(("DELETE", "line_item"))
            mode = self._write("delete")
            o = self.orders.get(order_id)
            els = (o or {}).get("lineItems", {}).get("elements", [])
            if not any(x["id"] == line_item_id for x in els):
                return CallResult(False, 404, "not found", message="Not Found")
            if mode == "refuse":
                return CallResult(False, 400, "bad request", message="Bad Request")
            if mode == "timeout_before":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            o["lineItems"]["elements"] = [x for x in els if x["id"] != line_item_id]   # the total stays, as on Clover
            if mode == "timeout_after":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            return CallResult(True, 200, {})

    def update_line_item(self, order_id: str, line_item_id: str, fields: dict) -> CallResult:
        with self._lock:
            self.calls.append(("POST", "line_item_update"))
            mode = self._write("line_update")
            o = self.orders.get(order_id)
            li = next((x for x in (o or {}).get("lineItems", {}).get("elements", []) if x["id"] == line_item_id), None)
            if li is None:
                return CallResult(False, 404, "not found", message="Not Found")
            if mode == "refuse":
                return CallResult(False, 400, "bad request", message="Bad Request")
            li.update({k: v for k, v in fields.items() if k in ("printed", "note")})
            return CallResult(True, 200, copy.deepcopy(li))

    def add_line_items_bulk(self, order_id: str, lines: list[dict]) -> CallResult:
        with self._lock:
            self.calls.append(("POST", "bulk_line_items"))
            mode = self._write("bulk")
            o = self.orders.get(order_id)
            if o is None:
                return CallResult(False, 404, "not found", message="Not Found")
            if mode == "refuse" or any("price" not in li or "name" not in li for li in lines):
                return CallResult(False, 400, "bad request", message="Each item must include a price")
            if mode == "timeout_before":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            made = [self._line(dict(li, modifications=[])) for li in lines]
            o["lineItems"]["elements"].extend(made)
            if mode == "timeout_after":
                return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
            return CallResult(True, 200, copy.deepcopy(made))

    def checkout_total(self, order_cart: dict) -> CallResult:
        self.calls.append(("POST", "checkout"))
        if self._write("checkout") == "refuse":
            return CallResult(False, 400, "bad request", message="Bad Request")
        return CallResult(True, 200, {"total": self._total(order_cart.get("lineItems", []))})

    def pay(self, order_id: str) -> None:
        """Test helper: the guests paid on the Clover station."""
        self.orders[order_id]["paymentState"] = "PAID"
        self.orders[order_id]["state"] = "locked"

    def print_order(self, order_id: str) -> CallResult:
        self.calls.append(("POST", "print_event"))
        mode = self.fail.pop("print", None)
        if mode == "refuse":
            return CallResult(False, 400, "no printer", message="No order printer available")
        if mode == "timeout":
            return CallResult(False, 0, None, uncertain=True, message="TimeoutError: simulated")
        eid = self._id()
        # Clover prints the lines not marked printed yet (they go on the ticket), as the real device does.
        pending = [li["id"] for li in self.orders.get(order_id, {}).get("lineItems", {}).get("elements", [])
                   if not li.get("printed")]
        ev = {"id": eid, "orderRef": {"id": order_id}, "deviceRef": {"id": "SIMDEVICE"}, "state": "CREATED"}
        self.print_events[eid] = ev
        self.printed_tickets.append({"event": eid, "order": order_id, "lines": pending})
        return CallResult(True, 200, copy.deepcopy(ev))

    def complete_print(self, event_id: str) -> None:
        """Test helper: the device printed the job (Clover then forgets the event)."""
        ev = self.print_events.pop(event_id)
        ticket = next((t for t in self.printed_tickets if t["event"] == event_id), None)
        for li in self.orders[ev["orderRef"]["id"]]["lineItems"]["elements"]:
            if ticket is None or li["id"] in ticket["lines"]:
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


_REFRESHING: set[str] = set()


def _refresh_in_background(client, key: str) -> None:
    """One background refresh per merchant at a time; a failure keeps the copy already kept."""
    with _CATALOG_LOCK:
        if key in _REFRESHING:
            return
        _REFRESHING.add(key)

    def run():
        try:
            fresh = client.fetch_catalog()
            with _CATALOG_LOCK:
                _CATALOG[key] = (time.time(), fresh)
        except Exception:
            pass
        finally:
            with _CATALOG_LOCK:
                _REFRESHING.discard(key)

    threading.Thread(target=run, name=f"pos-catalog-{key}", daemon=True).start()


def catalog(client, *, refresh: bool = False) -> dict:
    """The catalog of the client's merchant. A copy younger than CATALOG_TTL_SECONDS is served as it is; an
    older one (up to CATALOG_MAX_AGE_SECONDS) is served at once and refreshed in the background, so a server
    never waits for Clover once the menu has been read. `refresh` (Try again)
    reads Clover now; if that fails the last good copy is served. With no copy at all the error goes to
    the caller."""
    key = f"{client.mode}:{client.merchant_id}"
    with _CATALOG_LOCK:
        hit = _CATALOG.get(key)
    age = time.time() - hit[0] if hit else None
    if hit and not refresh:
        if age < CATALOG_TTL_SECONDS:
            return hit[1]
        if age < CATALOG_MAX_AGE_SECONDS:
            _refresh_in_background(client, key)
            return hit[1]
    try:
        fresh = client.fetch_catalog()
    except Exception:
        if hit:
            return hit[1]
        raise
    with _CATALOG_LOCK:
        _CATALOG[key] = (time.time(), fresh)
    return fresh


def warm(client) -> None:
    """Start reading the menu if no copy is kept yet (opening the tables page), so it is ready by the time a
    table is opened. Never waits and never raises."""
    key = f"{client.mode}:{client.merchant_id}"
    with _CATALOG_LOCK:
        hit = _CATALOG.get(key)
    if hit is None or time.time() - hit[0] >= CATALOG_TTL_SECONDS:
        _refresh_in_background(client, key)


def reset_for_tests() -> None:
    _SIMULATORS.clear()
    _PACERS.clear()
    _CATALOG.clear()
    _REFRESHING.clear()
