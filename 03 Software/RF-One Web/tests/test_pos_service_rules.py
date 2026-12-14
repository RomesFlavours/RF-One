#!/usr/bin/env python
"""HTTP checks for the rules of service on the POS tablet (Pino, 13 Dec 2026): what waits for the kitchen's
release, the countdown, Whole Table, and the Clover-style screens.

Throwaway SQLite database, Flask test client, Clover SIMULATED (never contacted). `main()` returns an exit
code, like the other tests of this app."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
sys.path.insert(0, APP_DIR)
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_rules_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-rules-test-secret"
os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
os.environ.pop("RFONE_UI_LANGUAGE", None)
sys.path.insert(0, os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store")))

from sqlalchemy import create_engine as _ce  # noqa: E402
from rfone_data_store import models as _m, people_registry as _pr  # noqa: E402,F401
from rfone_data_store.pos import models as _pm  # noqa: E402,F401
import rfone_data_store.kitchen, rfone_data_store.kitchen_configuration  # noqa: E402,F401

import app as web_app  # noqa: E402
_eng = _ce(os.environ["RFONE_DATABASE_URL"])
_m.Base.metadata.create_all(_eng)
_eng.dispose()
from db import SessionFactory  # noqa: E402
from sqlalchemy import select  # noqa: E402
from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import rfone_account_service as account_service  # noqa: E402
from rfone_data_store.pos import clover_pos, service  # noqa: E402
from rfone_data_store.pos.clover_pos import CallResult  # noqa: E402
from rfone_data_store.pos.models import PosTableAssignment  # noqa: E402

CSRF_RE = re.compile(r'id="csrf" value="([^"]+)"|name="csrf_token" value="([^"]+)"')
MD = service.MOUNT_DORA_MERCHANT_ID


def csrf_of(html: bytes) -> str:
    mt = CSRF_RE.search(html.decode("utf-8"))
    return mt.group(1) or mt.group(2)


def login(client, username, password):
    csrf = csrf_of(client.get("/login").data)
    return client.post("/login", data={"username": username, "password": password, "csrf_token": csrf})


def main() -> int:
    passed, failed = [], []

    def check(desc, cond, detail=""):
        (passed if cond else failed).append(desc)
        if not cond:
            print(f"FAILED: {desc}" + (f" ({detail})" if detail else ""))

    from datetime import datetime, timedelta, timezone
    import sqlalchemy as sa
    from rfone_data_store.pos import service_rules as sr

    # the Kitchen Board's ticket table, as on AWS (Kitchen Board/store.py)
    with SessionFactory() as s:
        s.execute(sa.text("CREATE TABLE IF NOT EXISTS kitchen_tickets (location_id INTEGER NOT NULL, order_id VARCHAR(128) NOT NULL, "
                          "rfone_order_id INTEGER, created_at DATETIME, payload JSON, synced_at DATETIME, released_at DATETIME, "
                          "released_by VARCHAR(255), PRIMARY KEY (location_id, order_id))"))
        s.commit()

    # pure rules
    check("Dessert waits for the kitchen release by default", sr.default_timing("Dessert") == sr.AFTER_RELEASE)
    check("drinks and wines are bar items by default", all(sr.default_timing(n) == sr.BAR for n in ("Beverages", "Beer", "Wine Red - Glass", "Coffee - Milk - Tea", "BBC Wines", "Various")))
    check("food goes with the order by default", all(sr.default_timing(n) == sr.KITCHEN for n in ("Pasta", "Appetizers", "Meat & Fish", "Pizza Personal")))
    lines = [{"timing": "KITCHEN", "prep": 12}, {"timing": "KITCHEN", "prep": None}, {"timing": "KITCHEN", "prep": 8},
             {"timing": "BAR", "prep": None}, {"timing": "AFTER_RELEASE", "prep": 30}]
    check("countdown: longest dish (or standard) plus extra seconds per further kitchen dish",
          sr.target_minutes(lines, 15, 60) == 17 and sr.target_minutes(lines, None, 0) == 12 and sr.target_minutes(lines, None, 90) == 15)
    check("no minutes set, or nothing for the kitchen: no countdown",
          sr.target_minutes([{"timing": "KITCHEN", "prep": None}], None, 60) is None and sr.target_minutes([{"timing": "BAR", "prep": 5}], 15, 0) is None)

    with SessionFactory() as s:
        a = account_service.create_account(s, username="waiter1", display_name="Mario Rossi", password="Waiter1Pass!", status="ACTIVE")
        boss = account_service.create_account(s, username="boss", display_name="Pino", password="BossPass123!", status="ACTIVE")
        boss.is_admin = True
        for acc in (a, boss):
            account_service.set_domain_access(s, account_id=acc.id, domain_code="POS", enabled=True, role_code=None)
        mer = m.Merchant(name="Rome's Flavours - MD", source_merchant_id=MD)
        s.add(mer)
        s.flush()
        loc = m.Location(merchant_id=mer.id, name="Rome's Flavours - MD", timezone="America/New_York")
        s.add(loc)
        s.flush()
        for label, area, seats in (("In 01", "Main Dining Room", 4), ("In 02", "Main Dining Room", 2), ("PT01", "Patio", 4), ("Bar 01", "Bar", 1)):
            s.add(m.PhysicalTable(location_id=loc.id, table_number=label, name=label, area=area, seat_capacity=seats, active=True))
        s.commit()
        tid = {t.name: t.id for t in s.scalars(select(m.PhysicalTable))}
        loc_id = loc.id

    ca, cboss = web_app.app.test_client(), web_app.app.test_client()
    login(ca, "waiter1", "Waiter1Pass!")
    login(cboss, "boss", "BossPass123!")
    csrf_a = csrf_of(ca.get("/restaurant/pos").data)

    # the rules page: administrators only
    check("a server cannot open the rules of service", ca.get("/restaurant/pos/rules").status_code == 403)
    page = cboss.get("/restaurant/pos/rules").data.decode()
    check("the rules page lists every Clover category with its default", all(n in page for n in ("Appetizers", "Pasta", "Beverages", "Other")) and "not saved yet" in page)
    check("Beverages starts as a bar item", re.search(r'name="timing_CATBEV"[^>]*>\s*<option value="KITCHEN">[^<]*</option><option value="AFTER_RELEASE">[^<]*</option><option value="BAR" selected', page) is not None, page[page.find('timing_CATBEV'):][:300])
    csrf_boss = csrf_of(page.encode())
    bad = cboss.post("/restaurant/pos/rules", data={"csrf_token": csrf_boss, "standard_minutes": "15", "minutes_CATPASTA": "999"}).data.decode()
    check("an out-of-range minute saves nothing", "Nothing saved" in bad and "Pasta" in bad)
    with SessionFactory() as s:
        check("nothing was written", s.get(_pm.PosServiceRules, loc_id) is None)
    ok = cboss.post("/restaurant/pos/rules", data={"csrf_token": csrf_boss, "standard_minutes": "15", "extra_seconds": "60",
                                                    "minutes_CATPASTA": "12", "timing_CATAPP": "KITCHEN", "timing_CATPASTA": "KITCHEN",
                                                    "timing_CATBEV": "BAR", "timing_CATOTHER": "AFTER_RELEASE"}).data.decode()
    check("the rules are saved", "Saved." in ok and "not saved yet" not in ok)
    r = ca.get("/restaurant/pos/api/rules").json
    check("the tablet reads each item's rule", r["ok"] and r["items"]["ITCARB"] == {"timing": "KITCHEN", "minutes": 12}
          and r["items"]["ITSODA"]["timing"] == "BAR" and r["items"]["ITGUEST"]["timing"] == "AFTER_RELEASE"
          and r["standard_minutes"] == 15 and r["extra_seconds"] == 60, r)
    tp = ca.get("/restaurant/pos").data.decode()
    check("servers do not see the rules link; the boss does", "/restaurant/pos/rules" not in tp and "/restaurant/pos/rules" in cboss.get("/restaurant/pos").data.decode())

    # tables page: rooms, seats
    tables = ca.get("/restaurant/pos/api/tables").json["tables"]
    check("each table carries its seats", {t["label"]: t["seats"] for t in tables} == {"In 01": 4, "In 02": 2, "PT01": 4, "Bar 01": 1})
    check("the tables page has the rooms and the Station's guest pad", 'id="rooms"' in tp and 'id="guest-keys"' in tp and "Number of Guests" in tp and "Bar &amp; More" in tp or "'Bar': 'Bar & More'" in tp)

    # Whole Table, sending, countdown
    asg = ca.post(f"/restaurant/pos/api/tables/{tid['In 01']}/assign", data={"csrf_token": csrf_a, "guests": "2"}).json["assignment_id"]
    op = ca.get(f"/restaurant/pos/table/{asg}").data.decode()
    check("the order page has the Station layout: guests panel, QTY row, modifier tabs, line screen",
          all(x in op for x in ('id="seats"', 'id="qty"', 'id="m-mod"', 'id="mm-tabs"', 'id="m-line"', 'id="ml-hold"', "Whole Table")))
    check("the order page carries the countdown and Main Dining Room", 'id="clock"' in op and "Main Dining Room" in op and "/kitchen'" in op)
    sent = ca.post(f"/restaurant/pos/api/assignments/{asg}/submit", data={"csrf_token": csrf_a, "submission_key": "k1", "payload": json.dumps([
        {"item_id": "ITCARB", "modifier_ids": ["MOFET"], "note": "", "pivot": 1},
        {"item_id": "ITCAL", "modifier_ids": [], "note": "", "pivot": 0},
        {"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 2},
        {"item_id": "ITSODA", "modifier_ids": [], "note": "", "pivot": 2}])}).json
    check("a Whole Table line is accepted", sent["ok"] and sent["order"]["order_state"] == "CREATED", sent)
    sim = clover_pos.client_for(MD, database_url=os.environ["RFONE_DATABASE_URL"])
    created = [c for c in sim.calls if c[1] == "create"]
    notes = [li["note"] for li in created[-1][2]["lineItems"]] if created and len(created[-1]) > 2 else None
    with SessionFactory() as s:
        po = service.order_for_assignment(s, asg)
        ls = po.payload["lines"]
        check("each sent line carries its rule", [(l["item_id"], l["timing"], l["prep"]) for l in ls] ==
              [("ITCARB", "KITCHEN", 12), ("ITCAL", "KITCHEN", None), ("ITBRU", "KITCHEN", None), ("ITSODA", "BAR", None)], ls)
        check("the whole table is written 'Table' on the kitchen line", service.line_note(dict(ls[1])) == "Table")
        cid = po.clover_order_id
    k = ca.get(f"/restaurant/pos/api/assignments/{asg}/kitchen").json["kitchen"]
    check("countdown: 15 standard + 2 further kitchen dishes x 60 s = 17 minutes", k["minutes"] == 17 and k["sent_at"] and k["food_sent"] and not k["released"], k)
    check("not on the board yet: not released", k["on_board"] is False)
    mine = [t for t in ca.get("/restaurant/pos/api/tables").json["tables"] if t["label"] == "In 01"][0]
    check("the server's table carries its countdown on the tables page", mine["kitchen"] and mine["kitchen"]["minutes"] == 17)

    # the kitchen board: ticket open, then released, then an addition
    now = datetime.now(timezone.utc)
    with SessionFactory() as s:
        s.execute(sa.text("INSERT INTO kitchen_tickets (location_id, order_id, created_at, payload, synced_at) VALUES (:l, :o, :t, '{}', :t)"),
                  {"l": loc_id, "o": cid, "t": now})
        s.execute(sa.text("INSERT INTO kitchen_tickets (location_id, order_id, created_at, payload, synced_at, released_at) VALUES (:l, :o, :t, '{}', :t, :t)"),
                  {"l": loc_id, "o": "bar:" + cid, "t": now})
        s.commit()
    k = ca.get(f"/restaurant/pos/api/assignments/{asg}/kitchen").json["kitchen"]
    check("on the board, not released: still counting", k["on_board"] and not k["released"])
    with SessionFactory() as s:
        s.execute(sa.text("UPDATE kitchen_tickets SET released_at = :t WHERE order_id = :o"), {"t": now + timedelta(minutes=14), "o": cid})
        s.commit()
    k = ca.get(f"/restaurant/pos/api/assignments/{asg}/kitchen").json["kitchen"]
    check("the kitchen released the food: the tablet knows", k["released"] and k["released_at"])
    with SessionFactory() as s:
        s.execute(sa.text("INSERT INTO kitchen_tickets (location_id, order_id, created_at, payload, synced_at) VALUES (:l, :o, :t, '{}', :t)"),
                  {"l": loc_id, "o": cid + "-add1", "t": now})
        s.commit()
    k = ca.get(f"/restaurant/pos/api/assignments/{asg}/kitchen").json["kitchen"]
    check("an addition still open in the kitchen: not released", not k["released"])
    # an addition sent later (desserts after the release) restarts the countdown on its own dishes
    add = ca.post(f"/restaurant/pos/api/assignments/{asg}/add", data={"csrf_token": csrf_a, "submission_key": "k2", "payload": json.dumps([
        {"item_id": "ITBOL", "modifier_ids": ["MOFET"], "note": "", "pivot": 0}])}).json
    k = ca.get(f"/restaurant/pos/api/assignments/{asg}/kitchen").json["kitchen"]
    check("the addition carries its rule and restarts the countdown on its dishes", add["ok"] and k["minutes"] == 12, (add.get("order") or {}).get("rounds"))

    # no Kitchen Board table at all: nothing breaks
    with SessionFactory() as s:
        s.execute(sa.text("DROP TABLE kitchen_tickets"))
        s.commit()
    r = ca.get(f"/restaurant/pos/api/assignments/{asg}/kitchen")
    check("without the Kitchen Board the tablet still answers (nothing released)", r.status_code == 200 and r.json["kitchen"]["released"] is False)
    check("another server cannot read this table's kitchen status", cboss.get(f"/restaurant/pos/api/assignments/{asg}/kitchen").status_code in (403, 404))

    print(f"{len(passed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
