#!/usr/bin/env python
"""Load test: seven servers send at the same time (Shelbi, 18 Dec 2026). Not part of the test run; run by hand:

    python load_pos_seven_servers.py [--tree "<...>/03 Software"] [--held] [--bulk] [--json out.json]
                                     [--workers 4] [--pace shared|local]

--tree runs the tablet code of another checkout (to measure the code before a change against the same fake).

What it does, against a FAKE Clover that behaves like the real one as far as limits go (never contacted):
  * Clover's documented limits: 16 requests a second and 5 at the same time per token; over that, 429
    (docs.clover.com/dev/docs/api-usage-rate-limits). Every answer takes 150 to 400 ms.
  * The real HTTP client of the tablet (retries, pacing) runs; only the network call is replaced.
  * 7 servers, each on a table, tap Send in the same second: 8 to 12 items with modifiers, some drinks and a
    dessert set to wait. When every table is done, the 7 tap a second round of additions in the same second.
  * A send Clover did not answer clearly is retried by the "server" with the same key every 2 seconds
    (what the tablet does after "Check and send again"), up to 15 times.
Measured per send: tap to created (the answer says CREATED) and tap to printed (Clover accepted the print
request). Checked: every item on Clover exactly once, no second order, every round printed exactly once.

--workers N stands for N web workers (2 Gunicorn workers x 2 App Runner instances = 4): the servers are spread
over them and each worker has its own pacer object, as separate processes would. --pace shared (default) gives
each worker a SharedPacer with its own connection to one database file, so they take their turns from the same
line; --pace local gives each worker its own in-process Pacer (how every worker paced itself before), with
RFONE_POS_CLOVER_RATE / _CONCURRENT read per worker (default 7 and 2)."""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import statistics
import sys
import tempfile
import threading
import time
from urllib.parse import unquote

HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser()
ap.add_argument("--tree", default=os.path.normpath(os.path.join(HERE, "..", "..")))
ap.add_argument("--held", action="store_true", help="RFONE_POS_HELD_ON_BILL=1 (the dessert goes on the bill)")
ap.add_argument("--bulk", action="store_true", help="RFONE_POS_CLOVER_BULK=1")
ap.add_argument("--json", default="")
ap.add_argument("--seed", type=int, default=18)
ap.add_argument("--workers", type=int, default=1, help="web workers the servers are spread over")
ap.add_argument("--pace", choices=("shared", "local"), default="shared")
args = ap.parse_args()

WEB = os.path.join(args.tree, "RF-One Web")
STORE = os.path.join(args.tree, "RF-One Data Store")
sys.path.insert(0, WEB)
sys.path.insert(0, STORE)
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_load_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-load-test-secret"
os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
os.environ.pop("RFONE_UI_LANGUAGE", None)
for k, on in (("RFONE_POS_HELD_ON_BILL", args.held), ("RFONE_POS_CLOVER_BULK", args.bulk)):
    if on:
        os.environ[k] = "1"
    else:
        os.environ.pop(k, None)

import logging  # noqa: E402
from sqlalchemy import create_engine as _ce, event, select  # noqa: E402
from rfone_data_store import models as _m, people_registry as _pr  # noqa: E402,F401
from rfone_data_store.pos import models as _pm  # noqa: E402,F401
import rfone_data_store.kitchen, rfone_data_store.kitchen_configuration  # noqa: E402,F401
import app as web_app  # noqa: E402
_eng = _ce(os.environ["RFONE_DATABASE_URL"])
_m.Base.metadata.create_all(_eng)
_eng.dispose()
import db as web_db  # noqa: E402
from db import SessionFactory  # noqa: E402
from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import rfone_account_service as account_service  # noqa: E402
from rfone_data_store.pos import clover_pos, service  # noqa: E402
from rfone_data_store.pos.models import PosOrder  # noqa: E402

logging.getLogger("werkzeug").setLevel(logging.ERROR)
web_app.app.logger.setLevel(logging.ERROR)


# The live database is Postgres: two tables never wait on each other (row locks). SQLite locks the whole file,
# and a send keeps its transaction open while Clover answers, so here each table gets its own copy of the
# database (same accounts and floor plan): what is measured is Clover, not SQLite.
from sqlalchemy.orm import sessionmaker as _SM  # noqa: E402
_TL = threading.local()
_orig_call = _SM.__call__


def _per_table(self, **kw):
    if self is SessionFactory and getattr(_TL, "engine", None) is not None:
        kw.setdefault("bind", _TL.engine)
    return _orig_call(self, **kw)


_SM.__call__ = _per_table
_orig_start = threading.Thread.start


def _start_on_same_table(self):
    """A thread a request starts (the waiting items going on the bill) works on that table's database."""
    eng, worker, run = getattr(_TL, "engine", None), getattr(_TL, "worker", 0), self.run

    def run_here():
        _TL.engine, _TL.worker = eng, worker
        run()
    self.run = run_here
    _orig_start(self)


threading.Thread.start = _start_on_same_table


MD = service.MOUNT_DORA_MERCHANT_ID
RATE, AT_ONCE = 16, 5
rng = random.Random(args.seed)


def _fake_store():
    """The fake keeps its orders in THIS checkout's simulator (it knows bulk, the printed mark and what each
    print puts on paper), whatever tablet code --tree runs."""
    import importlib.util
    path = os.path.normpath(os.path.join(HERE, "..", "..", "RF-One Data Store", "rfone_data_store", "pos", "clover_pos.py"))
    spec = importlib.util.spec_from_file_location("fake_clover_store", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["fake_clover_store"] = mod
    spec.loader.exec_module(mod)
    return mod


STORE_MOD = _fake_store()


def _same(r):
    """The store's answer as the tablet code's own CallResult type."""
    return clover_pos.CallResult(r.ok, r.status, r.body, uncertain=r.uncertain, message=r.message)


class FakeClover:
    """Clover's REST API as far as the tablet uses it, with Clover's limits and a slow network."""

    def __init__(self):
        self.store = STORE_MOD.SimulatedCloverPos(MD)
        self.lock = threading.Lock()
        self.window: list[float] = []
        self.inside = 0
        self.stats = {"calls": 0, "429": 0, "peak_at_once": 0}
        self.prints: list[tuple[float, str, list]] = []       # (time, order id, lines printed)

    def call(self, method, path, body):
        now = time.monotonic()
        with self.lock:
            self.stats["calls"] += 1
            self.window = [t for t in self.window if now - t < 1.0]
            if len(self.window) >= RATE or self.inside >= AT_ONCE:
                self.stats["429"] += 1
                return clover_pos.CallResult(False, 429, '{"message":"Too Many Requests"}', message="Too Many Requests")
            self.window.append(now)
            self.inside += 1
            self.stats["peak_at_once"] = max(self.stats["peak_at_once"], self.inside)
        try:
            time.sleep(rng.uniform(0.15, 0.40))
            return _same(self.route(method, path, body or {}))
        finally:
            with self.lock:
                self.inside -= 1

    def route(self, method, path, body):
        s = self.store
        p, _, query = path.partition("?")
        seg = [x for x in p.split("/") if x]
        if method == "POST" and p == "/atomic_order/orders":
            return s.create_order(body["orderCart"])
        if method == "POST" and p == "/atomic_order/checkouts":
            return s.checkout_total(body["orderCart"])
        if method == "GET" and p == "/orders":
            since = int(re.search(r"createdTime>=(\d+)", unquote(query)).group(1))
            r = s.orders_since(since)
            return STORE_MOD.CallResult(r.ok, r.status, {"elements": r.body} if r.ok else r.body, message=r.message)
        if method == "POST" and p == "/print_event":
            r = s.print_order(body["orderRef"]["id"])
            if r.ok:
                with self.lock:
                    self.prints.append((time.monotonic(), body["orderRef"]["id"], s.printed_tickets[-1]["lines"]))
                # The printer prints it about a second later; Clover then marks those lines printed.
                threading.Timer(1.0, s.complete_print, args=(r.body["id"],)).start()
            return r
        if method == "GET" and seg[0] == "print_event":
            return s.get_print_event(seg[1])
        if seg[0] == "orders":
            oid = seg[1]
            if len(seg) == 2:
                return s.get_order(oid) if method == "GET" else s.update_order(oid, body)
            if seg[2] == "bulk_line_items":
                r = s.add_line_items_bulk(oid, body["items"])
                return STORE_MOD.CallResult(r.ok, r.status, {"elements": r.body} if r.ok else r.body,
                                            uncertain=r.uncertain, message=r.message)
            if seg[2] == "line_items" and len(seg) == 3:
                return s.add_line_item(oid, body)
            if len(seg) == 5 and seg[4] == "modifications":
                return s.add_modification(oid, seg[3], body)
            if len(seg) == 4:
                return s.delete_line_item(oid, seg[3]) if method == "DELETE" else s.update_line_item(oid, seg[3], body)
        raise AssertionError(f"fake Clover does not know {method} {path}")


FAKE = FakeClover()


class LoadClover(clover_pos.HttpCloverPos):
    """The real client; only the network call goes to the fake. The menu comes from the store directly
    (loading the menu is not what is measured)."""

    def _request_once(self, method, path, body=None):
        return FAKE.call(method, path, body)

    def fetch_catalog(self):
        return FAKE.store.fetch_catalog()


CLIENT = LoadClover(MD, "fake-token")

# One pacer per web worker. Each worker of the live service is its own process with its own pacer; here each
# server thread is told which worker it is on, and the client asks that worker's pacer.
WORKER_PACERS = []
if hasattr(clover_pos, "SharedPacer"):
    _rate = float(os.environ.get("RFONE_POS_CLOVER_RATE") or (clover_pos.DEFAULT_RATE if args.pace == "shared" else clover_pos.FALLBACK_RATE))
    _conc = int(os.environ.get("RFONE_POS_CLOVER_CONCURRENT") or (clover_pos.DEFAULT_CONCURRENT if args.pace == "shared" else clover_pos.FALLBACK_CONCURRENT))
    for _w in range(max(1, args.workers)):
        if args.pace == "shared":
            WORKER_PACERS.append(clover_pos.SharedPacer(MD, _rate, _conc, clover_pos.Pacer(clover_pos.FALLBACK_RATE, clover_pos.FALLBACK_CONCURRENT),
                                                        engine=_ce(os.environ["RFONE_DATABASE_URL"], connect_args={"timeout": 15, "check_same_thread": False})))
        else:
            WORKER_PACERS.append(clover_pos.Pacer(_rate, _conc))
    clover_pos.pacer_for = lambda merchant_id: WORKER_PACERS[getattr(_TL, "worker", 0) % len(WORKER_PACERS)]  # noqa: E731
clover_pos.client_for = lambda merchant_id, database_url="": CLIENT      # noqa: E731
clover_pos.catalog(CLIENT)                                               # menu already loaded

CSRF_RE = re.compile(r'id="csrf" value="([^"]+)"|name="csrf_token" value="([^"]+)"')


def csrf_of(html: bytes) -> str:
    mt = CSRF_RE.search(html.decode("utf-8"))
    return mt.group(1) or mt.group(2)


N = 7
with SessionFactory() as s:
    for i in range(N):
        a = account_service.create_account(s, username=f"server{i}", display_name=f"Server {i}", password="ServerPass1!", status="ACTIVE")
        account_service.set_domain_access(s, account_id=a.id, domain_code="POS", enabled=True, role_code=None)
    mer = m.Merchant(name="Rome's Flavours - MD", source_merchant_id=MD)
    s.add(mer)
    s.flush()
    loc = m.Location(merchant_id=mer.id, name="Rome's Flavours - MD", timezone="America/New_York")
    s.add(loc)
    s.flush()
    for i in range(N):
        s.add(m.PhysicalTable(location_id=loc.id, table_number=f"In 0{i + 1}", name=f"In 0{i + 1}", area="Main Dining Room", active=True))
    s.commit()
    tids = [t.id for t in s.scalars(select(m.PhysicalTable).order_by(m.PhysicalTable.id))]
web_db._engine.dispose()
import shutil  # noqa: E402
COPIES = []
for i in range(7):
    path = _DB.replace(".db", f"_{i}.db")
    shutil.copyfile(_DB, path)
    COPIES.append(path)

BRU = {"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}
BRU_NG = {"item_id": "ITBRU", "modifier_ids": ["MOGAR"], "note": "", "pivot": 1}
CARB = {"item_id": "ITCARB", "modifier_ids": ["MOFET", "MOPAN"], "note": "", "pivot": 2}
CARB_GF = {"item_id": "ITCARB", "modifier_ids": ["MOGF", "MOPEC"], "note": "well done", "pivot": 3}
BOL = {"item_id": "ITBOL", "modifier_ids": ["MOFET"], "note": "", "pivot": 2}
SODA = {"item_id": "ITSODA", "modifier_ids": [], "note": "", "pivot": 1}
DESSERT = {"item_id": "ITCAL", "modifier_ids": [], "note": "", "pivot": 2}


def table_order(i):
    base = [BRU, BRU_NG, CARB, CARB_GF, BOL, BOL, SODA, SODA]          # 8 items, 4 with modifiers, 2 drinks
    extra = [CARB, SODA, BRU, BOL][: i % 5]                             # 8 to 12
    return [dict(x, pivot=(k % 4) + 1) for k, x in enumerate(base + extra)]


def second_round(i):
    return [SODA, SODA, CARB] + ([BOL] if i % 2 else [])


class Server(threading.Thread):
    def __init__(self, i, barrier):
        super().__init__(name=f"server{i}")
        self.i, self.barrier = i, barrier
        self.engine = _ce(f"sqlite:///{COPIES[i].replace(os.sep, '/')}", connect_args={"timeout": 30})
        _TL.engine = self.engine                # set up in this table's own database
        self.c = web_app.app.test_client()
        self.c.post("/login", data={"username": f"server{i}", "password": "ServerPass1!", "csrf_token": csrf_of(self.c.get("/login").data)})
        self.csrf = csrf_of(self.c.get("/restaurant/pos").data)
        self.asg = self.c.post(f"/restaurant/pos/api/tables/{tids[i]}/assign", data={"csrf_token": self.csrf, "guests": "4"}).json["assignment_id"]
        self.results, self.errors = [], []
        _TL.engine = None

    def send(self, what, lines, key, held_uids=None):
        data = {"csrf_token": self.csrf, "payload": json.dumps(lines), "submission_key": key}
        if held_uids:
            data["held_uids"] = json.dumps(held_uids)
        tap = time.monotonic()
        tries, created_at, body = 0, None, None
        while tries < 15:
            tries += 1
            r = self.c.post(f"/restaurant/pos/api/assignments/{self.asg}/{what}", data=data)
            body = r.json or {}
            if r.status_code != 200:
                self.errors.append(f"{what} answered {r.status_code}: {r.get_data(as_text=True)[:200]}")
            o = body.get("order") or {}
            state = o.get("order_state")
            if what == "add":                   # this send is the last round that is not a waiting one
                rd = [x for x in o.get("rounds") or [] if not x.get("held")]
                state = rd[-1]["state"] if rd else None
            if body.get("ok") and state == "CREATED":
                created_at = time.monotonic()
                break
            time.sleep(2.0)                     # the server taps "Check and send again"
        self.results.append({"what": what, "tap": tap, "created": created_at, "tries": tries, "order": (body or {}).get("order")})
        return tap

    def held_on_bill_after(self, tap):
        """Seconds from the tap until the dessert is on the bill (the tablet polls the kitchen status)."""
        for _ in range(300):
            o = self.c.get(f"/restaurant/pos/api/assignments/{self.asg}/kitchen").json.get("order") or {}
            if o.get("waiting") == 1:
                return time.monotonic() - tap
            time.sleep(0.1)
        return None

    def run(self):
        _TL.engine, _TL.worker = self.engine, self.i % max(1, args.workers)
        try:
            held = None
            if args.held:
                lines = [dict(x, uid=f"u{k}", qty=1, hold=False) for k, x in enumerate(table_order(self.i))]
                lines.append(dict(DESSERT, uid="dessert", qty=1, hold=True))
                self.c.post(f"/restaurant/pos/api/assignments/{self.asg}/draft",
                            data={"csrf_token": self.csrf, "base_version": "0", "draft": json.dumps({"lines": lines, "key": f"t{self.i}-1"})})
                held = ["dessert"]
            self.barrier.wait()
            tap = self.send("submit", table_order(self.i), f"t{self.i}-1", held_uids=held)
            self.held_s = self.held_on_bill_after(tap) if args.held else None
            self.barrier.wait()
            self.send("add", second_round(self.i), f"t{self.i}-2")
        except Exception as e:                  # noqa: BLE001
            self.errors.append(repr(e))
            try:
                self.barrier.abort()
            except Exception:
                pass


barrier = threading.Barrier(N)
servers = [Server(i, barrier) for i in range(N)]
t0 = time.monotonic()
[s.start() for s in servers]
[s.join() for s in servers]
wall = time.monotonic() - t0


def first_print_after(oid, tap, lines):
    want = set(lines)
    for t, o, printed in FAKE.prints:
        if o == oid and t >= tap and want & set(printed):
            return t
    return None


problems = []
rows = {"first": [], "second": []}
by_order = {}
for srv in servers:
    with SessionFactory(bind=srv.engine) as s:
        po = s.scalars(select(PosOrder).where(PosOrder.assignment_id == srv.asg)).first()
        if po is None or not po.clover_order_id:
            problems.append(f"server {srv.i}: no order on Clover ({po.order_state if po else 'none'})")
            continue
        by_order[srv.i] = po
for srv in servers:
    problems += [f"server {srv.i}: {e}" for e in srv.errors]
    po = by_order.get(srv.i)
    if po is None:
        continue
    oid = po.clover_order_id
    on = [li for li in FAKE.store.orders[oid]["lineItems"]["elements"] if (li.get("item") or {}).get("id") != "ITGUEST"]
    ids = sorted((li.get("item") or {}).get("id") for li in on)
    want = sorted([x["item_id"] for x in table_order(srv.i) + second_round(srv.i)] + (["ITCAL"] if args.held else []))
    if ids != want:
        problems.append(f"server {srv.i}: Clover has {ids}, expected {want}")
    payload = po.payload or {}
    first_ids = [li["id"] for li in on[: len(table_order(srv.i))]]
    for which, res in zip(("first", "second"), srv.results):
        if res["created"] is None:
            problems.append(f"server {srv.i}: {which} send never CREATED after {res['tries']} tries")
            continue
        if which == "first":
            lines = first_ids
        else:
            rd = [r for r in payload.get("rounds") or [] if not r.get("held")]
            lines = rd[-1]["line_ids"] if rd else []
        p = first_print_after(oid, res["tap"], lines)
        rows[which].append({"server": srv.i, "created_s": res["created"] - res["tap"], "printed_s": (p - res["tap"]) if p else None,
                            "tries": res["tries"]})
        if p is None:
            problems.append(f"server {srv.i}: {which} send not printed")
    # each line printed at most once (a ticket never repeats an item)
    seen = {}
    for _, o, printed in FAKE.prints:
        if o == oid:
            for lid in printed:
                seen[lid] = seen.get(lid, 0) + 1
    twice = [k for k, v in seen.items() if v > 1]
    if twice:
        problems.append(f"server {srv.i}: {len(twice)} item(s) printed twice")
    if args.held:
        held = {lid for r in payload.get("rounds") or [] if r.get("held") for lid in r.get("line_ids") or []}
        if held & set(seen):
            problems.append(f"server {srv.i}: the waiting dessert was printed before Send now")
if len(FAKE.store.orders) != N:
    problems.append(f"{len(FAKE.store.orders)} orders on Clover for {N} tables")


def summary(rs, key):
    xs = [r[key] for r in rs if r[key] is not None]
    return {"median": round(statistics.median(xs), 2), "max": round(max(xs), 2)} if xs else None


report = {
    "tree": args.tree, "held_on_bill": args.held, "bulk": args.bulk,
    "pacing": {"rate": os.environ.get("RFONE_POS_CLOVER_RATE", "default"), "at_once": os.environ.get("RFONE_POS_CLOVER_CONCURRENT", "default"),
               "mode": args.pace if WORKER_PACERS else "per worker (old code)", "workers": args.workers,
               "shared_calls": sum(getattr(p, "shared_calls", 0) for p in WORKER_PACERS),
               "fallback_calls": sum(getattr(p, "fallback_calls", 0) for p in WORKER_PACERS)}
    if hasattr(clover_pos, "Pacer") else "none",
    "first_send": {"created": summary(rows["first"], "created_s"), "printed": summary(rows["first"], "printed_s"),
                   "retries_by_server": sum(r["tries"] - 1 for r in rows["first"])},
    "second_send": {"created": summary(rows["second"], "created_s"), "printed": summary(rows["second"], "printed_s"),
                    "retries_by_server": sum(r["tries"] - 1 for r in rows["second"])},
    "dessert_on_bill_s": summary([{"v": srv.held_s} for srv in servers if args.held], "v") if args.held else None,
    "clover_calls": FAKE.stats["calls"], "clover_429": FAKE.stats["429"], "peak_at_once": FAKE.stats["peak_at_once"],
    "wall_s": round(wall, 1), "problems": problems,
}
print(json.dumps(report, indent=2))
if args.json:
    with open(args.json, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
for srv in servers:
    srv.engine.dispose()
for p in WORKER_PACERS:
    if getattr(p, "_engine", None) is not None:
        p._engine.dispose()
for path in [_DB] + COPIES:
    try:
        os.remove(path)
    except OSError:
        pass
sys.exit(1 if problems else 0)
