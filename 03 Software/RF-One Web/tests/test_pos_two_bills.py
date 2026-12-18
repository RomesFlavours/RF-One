#!/usr/bin/env python
"""HTTP checks for the "two bills" warning (Mount Dora, Shelbi 18 Dec 2026).

Clover Dining cannot see the tablet's bills, so a server can open a second bill in Dining for a table already
open on the tablet. While a table is open on the tablet with a bill on Clover, today's Clover orders are read
(at most once a minute per restaurant, for every worker together) and any other open bill for the same table is
shown: a red "2 bills" mark on every tablet, a banner in the table, and in the manager's Free this table. Nothing
is blocked and nothing is written to Clover. RFONE_POS_TWO_BILLS_WARNING=0 switches it off.

Throwaway SQLite database, Flask test client, Clover SIMULATED (never contacted). `main()` returns an exit
code, like the other tests of this app."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
sys.path.insert(0, APP_DIR)
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_twobills_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-twobills-test-secret"
os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
os.environ.pop("RFONE_UI_LANGUAGE", None)
os.environ.pop("RFONE_POS_HELD_ON_BILL", None)
os.environ.pop("RFONE_POS_TWO_BILLS_WARNING", None)
sys.path.insert(0, os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store")))

from sqlalchemy import create_engine as _ce, text  # noqa: E402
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
from rfone_data_store.pos import clover_pos, service, two_bills  # noqa: E402
from rfone_data_store.pos.clover_pos import CallResult  # noqa: E402
from rfone_data_store.pos.models import PosTwoBills  # noqa: E402

pos_routes = __import__("pos_routes")
CSRF_RE = re.compile(r'id="csrf" value="([^"]+)"|name="csrf_token" value="([^"]+)"')
MD = service.MOUNT_DORA_MERCHANT_ID
PASS = "Manager-test-1"
TIME_RE = re.compile(r"^\d{1,2}:\d{2} (AM|PM)$")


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

    TWO_EVERY_DEFAULT = pos_routes.TWO_BILLS_EVERY
    pos_routes.PAID_EVERY = float("inf")         # only the two-bills look runs in the background
    pos_routes.TWO_BILLS_EVERY = float("inf")    # ... and only where a check asks for it
    with SessionFactory() as s:
        for user, name in (("waiter1", "Mario Rossi"), ("waiter2", "Anna Bianchi")):
            a = account_service.create_account(s, username=user, display_name=name, password="WaiterPass1!", status="ACTIVE")
            account_service.set_domain_access(s, account_id=a.id, domain_code="POS", enabled=True, role_code=None)
        t = account_service.create_account(s, username="mdtablet-test", display_name="Tablet", password=PASS, status="ACTIVE")
        t.username = pos_routes.TABLET_USERNAME
        mer = m.Merchant(name="Rome's Flavours - MD", source_merchant_id=MD)
        s.add(mer)
        s.flush()
        loc = m.Location(merchant_id=mer.id, name="Rome's Flavours - MD", timezone="America/New_York")
        s.add(loc)
        s.flush()
        loc_id = loc.id
        for label in ("In 01", "In 02", "In 03", "In 04", "In 05", "In 06", "In18"):
            s.add(m.PhysicalTable(location_id=loc.id, table_number=label, name=label, area="Main Dining Room", active=True))
        s.commit()
        tid = {t.name: t.id for t in s.scalars(select(m.PhysicalTable))}

    ca, cb = web_app.app.test_client(), web_app.app.test_client()   # Mario's tablet, Anna's tablet
    login(ca, "waiter1", "WaiterPass1!")
    login(cb, "waiter2", "WaiterPass1!")
    csrf_a, csrf_b = csrf_of(ca.get("/restaurant/pos").data), csrf_of(cb.get("/restaurant/pos").data)
    sim = clover_pos.client_for(MD, database_url=os.environ["RFONE_DATABASE_URL"])
    reads = lambda: sum(1 for c in sim.calls if c[1] == "orders_since")  # noqa: E731
    writes = lambda: sum(1 for c in sim.calls if c[0] == "POST")  # noqa: E731
    bru = {"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}
    clock = [time.time()]

    def tick(seconds=61):
        clock[0] += seconds
        return clock[0]

    def open_table(client, csrf, label):
        return client.post(f"/restaurant/pos/api/tables/{tid[label]}/assign", data={"csrf_token": csrf, "guests": "2"}).json["assignment_id"]

    def send(client, csrf, asg, key):
        r = client.post(f"/restaurant/pos/api/assignments/{asg}/submit",
                        data={"csrf_token": csrf, "payload": json.dumps([bru]), "submission_key": key})
        return r.json["order"]["clover_order_id"]

    def refresh(now=None, client=sim):
        with SessionFactory() as s_:
            return two_bills.refresh(s_, client, loc_id, now_ts=clock[0] if now is None else now)

    def shown(now=None):
        with SessionFactory() as s_:
            return two_bills.by_table(s_, loc_id, now_ts=clock[0] if now is None else now)

    def row(label, client):
        return next(t for t in client.get("/restaurant/pos/api/tables").json["tables"] if t["label"] == label)

    # ======================= nothing open on the tablet: Clover is not read =======================
    r0 = reads()
    check("no tablet table on Clover: no read at all", refresh() == "idle" and reads() == r0)

    # ======================= 1. detection =======================
    asg5 = open_table(ca, csrf_a, "In 05")
    own5 = send(ca, csrf_a, asg5, "s5")
    check("the tablet's bill for In 05 is on Clover", bool(own5) and "RF1-POS-" in (sim.orders[own5]["note"] or ""))
    w0 = writes()
    second = sim.add_station_order("In 05 - Main Dining Room", total=4250, employee="Alyssa Long", state="locked")
    r0 = reads()
    check("the look reads Clover once", refresh(tick()) == "read" and reads() == r0 + 1)
    found = shown().get(tid["In 05"]) or []
    check("the Dining bill for In 05 is found", [b["id"] for b in found] == [second], found)
    b = found[0] if found else {}
    check("with who opened it, when (local time) and how much",
          b.get("employee") == "Alyssa Long" and TIME_RE.match(b.get("at") or "") and b.get("total") == 4250
          and b.get("total_text") == "$42.50", b)
    ra = row("In 05", ca)
    check("Mario's tablet: In 05 carries the second bill", [x["id"] for x in ra.get("two_bills") or []] == [second], ra)
    rb = row("In 05", cb)
    check("Anna's tablet sees it too (not her table)", rb["state"] == "other" and [x["id"] for x in rb.get("two_bills") or []] == [second], rb)
    page = ca.get(f"/restaurant/pos/table/{asg5}").get_data(as_text=True)
    check("the table's page carries the banner data", "Alyssa Long" in page and "$42.50" in page and "twoBills()" in page)
    k = ca.get(f"/restaurant/pos/api/assignments/{asg5}/kitchen").json
    check("the table's poll carries it too", [x["id"] for x in k.get("two_bills") or []] == [second], k.get("two_bills"))
    fc = cb.get(f"/restaurant/pos/api/tables/{tid['In 05']}/free-check").json
    check("the manager's Free this table shows it", fc["ok"] and [x["id"] for x in fc.get("two_bills") or []] == [second], fc)
    text_en = pos_routes.TEXT["en"]["two_bills"].format(employee=b.get("employee"), time=b.get("at"), total=b.get("total_text"))
    check("the banner reads as asked",
          text_en.startswith("Second bill opened in Dining by Alyssa Long at ") and ", $42.50. Move it onto one bill or delete "
          "the extra one in Clover before the guest pays." in text_en, text_en)
    check("nothing was written to Clover", writes() == w0)
    third = sim.add_station_order("In05 - Main Dining Room", total=0, employee="", state="open")
    sim.orders[third]["employee"] = {"id": "EMPX1"}                    # Clover often sends only the id
    with SessionFactory() as s_:
        s_.add(m.EmployeeCloverLink(location_id=loc_id, merchant_id=MD, external_employee_id="EMPX1",
                                    snapshot={"name": "Ben  Carter"}, state="PRESENT"))
        s_.commit()
    refresh(tick())
    found = shown().get(tid["In 05"]) or []
    check("several second bills: each is listed, oldest first", [x["id"] for x in found] == [second, third], found)
    check("a name Clover leaves out comes from the Clover employee record", found[-1].get("employee") == "Ben Carter", found)
    check("the mark counts the bills", len(row("In 05", cb).get("two_bills") or []) + 1 == 3)
    del sim.orders[third]

    # ======================= 2. our own bills never count =======================
    station3 = sim.add_station_order("In 03 - Main Dining Room", total=1500, employee="Alyssa Long")
    asg3 = open_table(ca, csrf_a, "In 03")
    joined = send(ca, csrf_a, asg3, "s3")
    check("In 03: the tablet joined the Dining bill (one-bill fix)", joined == station3)
    refresh(tick())
    now_shown = shown()
    check("the bill the tablet joined is not a second bill", tid["In 03"] not in now_shown, now_shown.get(tid["In 03"]))
    check("the tablet's own bill for In 05 is not a second bill", own5 not in [x["id"] for x in now_shown.get(tid["In 05"]) or []])
    asg1 = open_table(cb, csrf_b, "In 01")
    own1 = send(cb, csrf_b, asg1, "s1")
    sim.orders[own1]["title"] = "In 01 - Main Dining Room"            # even titled like a Dining bill
    refresh(tick())
    check("another tablet bill (note RF1-POS-) never counts", tid["In 01"] not in shown())

    # ======================= 3. other tables never count =======================
    sim.add_station_order("In 02 - Main Dining Room", total=900, employee="Alyssa Long")   # In 02 is free on the tablet
    sim.add_station_order("In 06 - Main Dining Room", total=900, employee="Alyssa Long")
    sim.add_station_order("In 01 - Main Dining Room", total=900, employee="Alyssa Long",
                          created_ms=int((datetime.now(timezone.utc) - timedelta(days=2)).timestamp() * 1000))
    sim.add_station_order("Bar tab Joe", total=900, employee="Alyssa Long")
    sim.add_station_order("In 1 - Main Dining Room", total=900, employee="Alyssa Long")     # In 1 is not In 01
    refresh(tick())
    now_shown = shown()
    check("only In 05 is flagged", set(now_shown) == {tid["In 05"]}, now_shown)
    check("a free table never carries a mark", "two_bills" not in row("In 02", ca) and "two_bills" not in row("In 06", cb))
    check("a bill from an earlier day does not count", tid["In 01"] not in now_shown)

    # ======================= 4. clears by itself =======================
    sim.orders[second]["paymentState"] = "PAID"
    sim.orders[second]["state"] = "open"
    refresh(tick())
    check("paid but still open on Clover: still shown", tid["In 05"] in shown())
    sim.orders[second]["state"] = "locked"
    refresh(tick())
    check("paid and closed: cleared", tid["In 05"] not in shown() and "two_bills" not in row("In 05", ca))
    second = sim.add_station_order("In 05 - Main Dining Room", total=1200, employee="Alyssa Long")
    refresh(tick())
    check("a new second bill shows again", [x["id"] for x in shown().get(tid["In 05"]) or []] == [second])
    del sim.orders[second]                                          # deleted in Clover
    refresh(tick())
    check("deleted in Clover: cleared on every tablet", tid["In 05"] not in shown()
          and "two_bills" not in row("In 05", ca) and "two_bills" not in row("In 05", cb))
    second = sim.add_station_order("In 05 - Main Dining Room", total=1200, employee="Alyssa Long")
    refresh(tick())
    check("shown before the table is freed", tid["In 05"] in shown())
    r = cb.post(f"/restaurant/pos/api/tables/{tid['In 05']}/free", data={"csrf_token": csrf_b, "passcode": PASS, "bill": "unpaid"})
    check("a manager frees In 05", r.status_code == 200 and r.json["closed"], r.json)
    check("the tablet table is free: no warning any more", tid["In 05"] not in shown() and "two_bills" not in row("In 05", ca))
    check("the extra bill is left on Clover untouched", second in sim.orders and sim.orders[second]["total"] == 1200)

    # ======================= 5. one Clover read per minute, however many page loads =======================
    asg18 = open_table(ca, csrf_a, "In18")
    send(ca, csrf_a, asg18, "s18")
    dining18 = sim.add_station_order("In18 - Main Dining Room", total=3100, employee="Alyssa Long")
    with SessionFactory() as s_:                                    # the last read was a minute ago
        s_.execute(text("UPDATE pos_two_bills SET next_read_at = 0, read_at = 0"))
        s_.commit()
    pos_routes.TWO_BILLS_EVERY = 0
    r0 = reads()
    for i in range(30):                                            # 3 tablets polling for a few minutes
        (ca if i % 3 else cb).get("/restaurant/pos/api/tables")
        if i % 5 == 0:
            ca.get(f"/restaurant/pos/api/assignments/{asg18}/kitchen")
            ca.get("/restaurant/pos")
        time.sleep(0.02)
    last, steady = reads(), 0
    for _ in range(100):
        time.sleep(0.05)
        steady = steady + 1 if reads() == last else 0
        last = reads()
        if steady >= 10:
            break
    check("30 polls and page loads from several tablets: ONE Clover read", reads() == r0 + 1, reads() - r0)
    check("and it found the In18 bill for every tablet",
          [x["id"] for x in row("In18", cb).get("two_bills") or []] == [dining18], row("In18", cb))
    with SessionFactory() as s_:
        nxt = s_.get(PosTwoBills, loc_id).next_read_at
    check("another worker inside the minute waits for the same read",
          refresh(time.time()) == "wait" and reads() == r0 + 1)
    check("after the minute the next one reads", refresh(nxt + 0.5) == "read" and reads() == r0 + 2)
    pos_routes.TWO_BILLS_EVERY = float("inf")
    check("TWO_BILLS_EVERY keeps the look to one every few seconds per worker", 5 <= TWO_EVERY_DEFAULT <= 30, TWO_EVERY_DEFAULT)
    check("a Clover read at most once a minute per restaurant", two_bills.READ_EVERY >= 60)
    clock[0] = nxt + 0.5

    # ======================= 6. Clover down: no false alarm, no crash =======================
    sim.fail["list"] = "error"
    r0 = reads()
    check("Clover refuses the read: 'unread', no crash", refresh(tick()) == "unread" and reads() == r0 + 1)
    check("the last known answer stays while it is recent", [x["id"] for x in shown().get(tid["In18"]) or []] == [dining18])
    with SessionFactory() as s_:
        read_at = s_.get(PosTwoBills, loc_id).read_at
    check("an answer older than five minutes is not shown", shown(read_at + two_bills.SHOW_FOR + 1) == {})

    class Broken:
        merchant_id = MD

        def orders_since(self, since_ms):
            raise OSError("network down")

    check("a client that raises: 'unread', no crash", refresh(tick(), client=Broken()) == "unread")

    class Refusing:
        merchant_id = MD

        def orders_since(self, since_ms):
            return CallResult(False, 503, None, message="Service Unavailable")

    with SessionFactory() as s_:                                     # never read before: nothing to show
        s_.execute(text("UPDATE pos_two_bills SET read_at = 0, orders = '[]', next_read_at = 0"))
        s_.commit()
    check("Clover down with no earlier read", refresh(tick(), client=Refusing()) == "unread")
    check("... shows nothing new", shown() == {} and "two_bills" not in row("In18", ca))
    r = ca.get("/restaurant/pos/api/tables")
    check("the Tables poll still answers", r.status_code == 200 and r.json["ok"])

    # ======================= 7. switched off =======================
    refresh(tick())
    check("on again: In18 shown", tid["In18"] in shown())
    os.environ["RFONE_POS_TWO_BILLS_WARNING"] = "0"
    try:
        r0 = reads()
        check("flag off: no Clover read", refresh(tick()) == "off" and reads() == r0)
        check("flag off: nothing shown", shown() == {} and "two_bills" not in row("In18", ca) and "two_bills" not in row("In18", cb))
        page = ca.get(f"/restaurant/pos/table/{asg18}").get_data(as_text=True)
        check("flag off: no banner data on the table's page", "let TWO = [];" in page)
        k = ca.get(f"/restaurant/pos/api/assignments/{asg18}/kitchen").json
        check("flag off: the table's poll carries nothing", k.get("two_bills") == [])
        pos_routes.TWO_BILLS_EVERY = 0
        for _ in range(5):
            ca.get("/restaurant/pos/api/tables")
        time.sleep(0.3)
        check("flag off: the polls read nothing either", reads() == r0)
        pos_routes.TWO_BILLS_EVERY = float("inf")
    finally:
        os.environ.pop("RFONE_POS_TWO_BILLS_WARNING", None)
    check("unset: on by default", two_bills.enabled())
    os.environ["RFONE_POS_TWO_BILLS_WARNING"] = "1"
    check("any value other than 0 keeps it on", two_bills.enabled())
    os.environ.pop("RFONE_POS_TWO_BILLS_WARNING", None)

    # Texts
    check("texts in English and Italian, no em dashes",
          all(k_ in pos_routes.TEXT["it"] and k_ in pos_routes.TEXT["en"] for k_ in ("two_bills", "two_bills_n", "two_bills_someone"))
          and not any("\u2014" in str(v) for lang in ("en", "it") for k_, v in pos_routes.TEXT[lang].items() if k_.startswith("two_bills")))

    print(f"{len(passed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        try:
            os.remove(_DB)
        except OSError:
            pass
    sys.exit(code)
