#!/usr/bin/env python
"""HTTP checks for "a table frees itself once paid" and "a manager can free any table" (Shelbi, 18 Dec 2026).

1. Once Clover shows a table's bill paid, the table is freed for every tablet without anyone tapping Close
   table. The kitchen screens' order reader copy answers first (no Clover call); Clover itself is asked only
   when that copy says nothing, at most once a minute per table.
2. Paid, but something ordered was never sent: the table is NOT freed, every tablet sees "paid, N not sent".
3. A manager frees any table (also another server's) with the manager passcode, with the usual lockout.
   An unpaid bill stays on Clover untouched; unsent items are listed first and set aside.

Throwaway SQLite database, Flask test client, Clover SIMULATED (never contacted). `main()` returns an exit
code, like the other tests of this app."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
sys.path.insert(0, APP_DIR)
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_free_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-free-test-secret"
os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
os.environ.pop("RFONE_UI_LANGUAGE", None)
os.environ.pop("RFONE_POS_HELD_ON_BILL", None)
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
from rfone_data_store.pos import clover_pos, drafts, service  # noqa: E402
from rfone_data_store.pos.models import PosDraft, PosOrder, PosTableAssignment  # noqa: E402

pos_routes = __import__("pos_routes")
CSRF_RE = re.compile(r'id="csrf" value="([^"]+)"|name="csrf_token" value="([^"]+)"')
MD = service.MOUNT_DORA_MERCHANT_ID
PASS = "Manager-test-1"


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

    PAID_EVERY_DEFAULT = pos_routes.PAID_EVERY
    pos_routes.PAID_EVERY = float("inf")        # the background look runs only where a check asks for it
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
        for label in ("In 01", "In 02", "In 03", "In 04", "In 05", "In 06", "In 07", "In 08"):
            s.add(m.PhysicalTable(location_id=loc.id, table_number=label, name=label, area="Main Dining Room", active=True))
        s.commit()
        tid = {t.name: t.id for t in s.scalars(select(m.PhysicalTable))}

    ca, cb = web_app.app.test_client(), web_app.app.test_client()   # Mario's tablet, Anna's tablet
    login(ca, "waiter1", "WaiterPass1!")
    login(cb, "waiter2", "WaiterPass1!")
    csrf_a, csrf_b = csrf_of(ca.get("/restaurant/pos").data), csrf_of(cb.get("/restaurant/pos").data)
    sim = clover_pos.client_for(MD, database_url=os.environ["RFONE_DATABASE_URL"])
    gets = lambda: sum(1 for c in sim.calls if c[:2] == ("GET", "order"))  # noqa: E731
    bru = {"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}
    cal = {"item_id": "ITCAL", "modifier_ids": [], "note": "", "pivot": 2}

    def open_table(label):
        return ca.post(f"/restaurant/pos/api/tables/{tid[label]}/assign", data={"csrf_token": csrf_a, "guests": "3"}).json["assignment_id"]

    def send(asg, key):
        r = ca.post(f"/restaurant/pos/api/assignments/{asg}/submit",
                    data={"csrf_token": csrf_a, "payload": json.dumps([bru]), "submission_key": key})
        return r.json["order"]["clover_order_id"]

    def put_draft(asg, lines, base):
        return ca.post(f"/restaurant/pos/api/assignments/{asg}/draft",
                       data={"csrf_token": csrf_a, "base_version": str(base),
                             "draft": json.dumps({"lines": lines, "key": "k", "sending": []})}).json["draft"]

    def row(label, client):
        return next(t for t in client.get("/restaurant/pos/api/tables").json["tables"] if t["label"] == label)

    def free_if_paid(asg, now_ts):
        with SessionFactory() as s_:
            return service.free_if_paid(s_, sim, asg, now_ts=now_ts)

    def order_of(asg):
        with SessionFactory() as s_:
            return s_.scalars(select(PosOrder).where(PosOrder.assignment_id == asg)).one()

    def status_of(asg):
        with SessionFactory() as s_:
            return s_.get(PosTableAssignment, asg).status

    # ======================= 1. freed once paid (no reader copy: Clover is asked) =======================
    asg = open_table("In 01")
    oid = send(asg, "s1")
    check("Anna's tablet sees Mario's table gray, with his name", row("In 01", cb)["state"] == "other" and row("In 01", cb)["holder"])
    g = gets()
    check("not paid: the table stays taken", free_if_paid(asg, 1000) is None and status_of(asg) == "OPEN")
    check("with no reader copy, Clover is asked once", gets() == g + 1, gets() - g)
    check("asked again 10 seconds later: no new Clover call", free_if_paid(asg, 1010) is None and gets() == g + 1)
    check("a minute later Clover is asked again", free_if_paid(asg, 1061) is None and gets() == g + 2)
    sim.pay(oid)
    check("within the minute the paid bill is not seen yet (bounded calls)", free_if_paid(asg, 1062) is None and gets() == g + 2)
    check("paid on Clover: the table frees itself", free_if_paid(asg, 1122) == "closed" and status_of(asg) == "CLOSED")
    check("free for Mario and for Anna", row("In 01", ca)["state"] == "free" and row("In 01", cb)["state"] == "free")
    check("the order says who closed it", (order_of(asg).payload.get("closed") or {}).get("how") == "paid")
    check("nothing changed on Clover: the bill is still there, paid", sim.orders[oid]["paymentState"] == "PAID")
    with SessionFactory() as s_:
        check("a table with nothing on Clover yet is never a candidate",
              all(service.order_for_assignment(s_, x) is not None for x in service.paid_candidates(s_, loc_id)))

    # ======================= 2. RF-One's copy of the orders: it can say "paid", never "not paid" =======================
    # Live on 18 Dec 2026 orders.payment_state stayed OPEN for every Mount Dora bill, and payments arrive only with the
    # nightly import: OPEN with no payments must never stop the look at Clover.
    def reader(oid, state, total, pays=()):
        with SessionFactory() as s_:
            o = m.Order(location_id=loc_id, source_order_id=oid, created_at=datetime.now(timezone.utc),
                        payment_state=state, total=total)
            s_.add(o)
            s_.flush()
            for amount, result in pays:
                s_.add(m.Payment(order_id=o.id, created_at=datetime.now(timezone.utc), amount=amount, result=result))
            s_.commit()

    asg = open_table("In 02")
    oid = send(asg, "s2")
    reader(oid, "OPEN", 2500)
    g = gets()
    check("copy says OPEN with no payments: not taken as 'not paid', Clover is asked", free_if_paid(asg, 5000) is None and gets() == g + 1)
    check("asked again 30 seconds later: no new Clover call (paced)", free_if_paid(asg, 5030) is None and gets() == g + 1)
    sim.pay(oid)
    check("a minute later Clover shows it paid: freed", free_if_paid(asg, 5061) == "closed" and gets() == g + 2)

    asg = open_table("In 03")
    oid = send(asg, "s3")
    reader(oid, "OPEN", 2500, [(2000, "SUCCESS"), (500, "FAIL")])
    g = gets()
    check("a failed payment does not count: 20 of 25 paid is not paid (Clover agrees)",
          free_if_paid(asg, 6000) is None and status_of(asg) == "OPEN" and gets() == g + 1)
    with SessionFactory() as s_:
        oid_row = s_.scalars(select(m.Order).where(m.Order.source_order_id == oid)).one()
        s_.add(m.Payment(order_id=oid_row.id, created_at=datetime.now(timezone.utc), amount=500, result="SUCCESS"))
        s_.commit()
    check("successful payments covering the total: freed with no Clover call",
          free_if_paid(asg, 6010) == "closed" and gets() == g + 1)

    asg = open_table("In 08")
    oid = send(asg, "s3b")
    reader(oid, "PAID", 2500)
    g = gets()
    check("copy says PAID: freed with no Clover call", free_if_paid(asg, 6100) == "closed" and gets() == g)
    with SessionFactory() as s_:
        check("a zero total with no payments is never 'paid' from the copy",
              service.paid_from_reader(s_, loc_id, "NO-SUCH") is None)

    # ======================= 3. paid, but something was never sent =======================
    asg = open_table("In 04")
    oid = send(asg, "s4")
    d = put_draft(asg, [dict(cal, uid="u-cal", qty=1, hold=True)], 0)
    sim.pay(oid)
    check("paid with a dessert never sent: NOT freed", free_if_paid(asg, 7000) == "unsent" and status_of(asg) == "OPEN")
    check("Mario's tablet shows it", row("In 04", ca).get("paid_unsent") == 1, row("In 04", ca))
    check("Anna's tablet shows it too", row("In 04", cb).get("paid_unsent") == 1, row("In 04", cb))
    check("the table's page says so", ca.get(f"/restaurant/pos/api/assignments/{asg}/kitchen").json["order"]["paid_unsent"] == 1)
    put_draft(asg, [], d["version"])
    check("once the dessert is removed, the next look frees it", free_if_paid(asg, 7061) == "closed")

    # ======================= 4. the Tables poll does it in the background =======================
    asg = open_table("In 05")
    oid = send(asg, "s5")
    reader(oid, "PAID", 2500)
    pos_routes.PAID_EVERY = 0
    g = gets()
    r = cb.get("/restaurant/pos/api/tables")              # any tablet's poll, even Anna's
    check("the poll answers at once (the look runs after it)", r.status_code == 200)
    for _ in range(50):
        if status_of(asg) == "CLOSED":
            break
        time.sleep(0.1)
    check("a Tables poll frees the paid table in the background", status_of(asg) == "CLOSED")
    check("from the reader's copy, with no Clover call", gets() == g)
    pos_routes.PAID_EVERY = float("inf")
    check("PAID_EVERY keeps it to one look every few seconds per restaurant", 5 <= PAID_EVERY_DEFAULT <= 30, PAID_EVERY_DEFAULT)
    check("a direct Clover look at the same table at most once a minute", service.CLOVER_CHECK_EVERY >= 60)

    # ======================= 5. a manager frees another server's table =======================
    asg = open_table("In 06")
    oid = send(asg, "s6")
    with SessionFactory() as s_:
        s_.execute(text("DELETE FROM orders WHERE source_order_id = :o"), {"o": oid})   # no reader copy: Clover read
        s_.commit()
    lines_before = len(sim.orders[oid]["lineItems"]["elements"])
    r = cb.get(f"/restaurant/pos/api/tables/{tid['In 06']}/free-check")
    j = r.json
    check("Anna sees who has the table and that the bill is not paid", r.status_code == 200 and j["bill"] == "unpaid"
          and j["holder"] and j["table"] == "In 06", j)
    r = cb.post(f"/restaurant/pos/api/tables/{tid['In 06']}/free", data={"csrf_token": csrf_b, "passcode": "wrong-1", "bill": "unpaid"})
    check("wrong manager passcode: refused", r.status_code == 403 and r.json["error"] == "pc_wrong" and status_of(asg) == "OPEN")
    r = cb.post(f"/restaurant/pos/api/tables/{tid['In 06']}/free", data={"csrf_token": csrf_b, "passcode": PASS, "bill": "unpaid"})
    check("right manager passcode: Anna frees Mario's table", r.status_code == 200 and r.json["closed"] and status_of(asg) == "CLOSED", r.json)
    check("free on every tablet", row("In 06", ca)["state"] == "free" and row("In 06", cb)["state"] == "free")
    rec = order_of(asg).payload.get("closed") or {}
    check("who freed it is written on the order, and that the bill was unpaid",
          rec.get("how") == "manager" and "manager passcode" in rec.get("by", "") and rec.get("unpaid") is True, rec)
    check("the unpaid bill stays on Clover untouched", oid in sim.orders and sim.orders[oid].get("paymentState") != "PAID"
          and len(sim.orders[oid]["lineItems"]["elements"]) == lines_before)
    check("Mario's old page for that table is gone", ca.get(f"/restaurant/pos/table/{asg}").status_code == 404)
    r = cb.post(f"/restaurant/pos/api/tables/{tid['In 06']}/free", data={"csrf_token": csrf_b, "passcode": PASS})
    check("freeing a free table: 'already free'", r.status_code == 409 and r.json["error"] == "not_taken")
    check("free-check on a free table: 'already free'", cb.get(f"/restaurant/pos/api/tables/{tid['In 06']}/free-check").json["error"] == "not_taken")

    # Unsent items are listed first, then set aside (kept, never sent).
    asg = open_table("In 07")
    put_draft(asg, [dict(bru, uid="u1", qty=2), dict(cal, uid="u2", qty=1, hold=True)], 0)
    j = ca.get(f"/restaurant/pos/api/tables/{tid['In 07']}/free-check").json
    check("nothing sent: the manager sees 'nothing was sent' and the items by name",
          j["bill"] == "none" and sorted((x["name"], x["qty"]) for x in j["unsent"]) == [("Bruschetta", 2), ("Calamari", 1)], j)
    r = ca.post(f"/restaurant/pos/api/tables/{tid['In 07']}/free", data={"csrf_token": csrf_a, "passcode": PASS, "bill": "none"})
    check("a manager frees their own table too", r.status_code == 200 and status_of(asg) == "CLOSED")
    with SessionFactory() as s_:
        dr = s_.get(PosDraft, asg).draft
    check("the unsent items are set aside on the server, not lost and not sendable",
          dr["lines"] == [] and len(dr["set_aside"]["lines"]) == 2 and dr["set_aside"]["how"] == "manager", dr)

    # Pages
    page = ca.get("/restaurant/pos").get_data(as_text=True)
    check("the Tables page has the free dialog", 'id="free-modal"' in page and "free-check" in page)
    asg = open_table("In 08")
    page = ca.get(f"/restaurant/pos/table/{asg}").get_data(as_text=True)
    check("a table's page has 'Free this table'", 'id="btn-free"' in page and f"/restaurant/pos?free={tid['In 08']}" in page)
    it = pos_routes.TEXT["it"]
    check("texts in English and Italian, no em dashes",
          all(k in it and k in pos_routes.TEXT["en"] for k in ("free_table", "free_unpaid", "paid_unsent_n", "not_taken"))
          and not any("—" in str(v) for lang in ("en", "it") for k, v in pos_routes.TEXT[lang].items()
                      if k.startswith(("free_", "paid_unsent", "not_taken"))))

    # Lockout: five wrong tries, then even the right passcode waits.
    for i in range(5):
        cb.post(f"/restaurant/pos/api/tables/{tid['In 08']}/free", data={"csrf_token": csrf_b, "passcode": f"bad-{i}"})
    r = cb.post(f"/restaurant/pos/api/tables/{tid['In 08']}/free", data={"csrf_token": csrf_b, "passcode": PASS})
    check("after five wrong passcodes: wait, the table stays taken", r.status_code == 429 and r.json["error"] == "pc_wait"
          and status_of(asg) == "OPEN")
    r = cb.post(f"/restaurant/pos/api/tables/{tid['In 08']}/free", data={"passcode": PASS})
    check("no CSRF token: refused", r.status_code in (400, 403))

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
