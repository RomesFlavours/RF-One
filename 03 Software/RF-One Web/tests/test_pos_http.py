#!/usr/bin/env python
"""HTTP checks for the POS Mount Dora prototype (POS_MD_PROTOTYPE_001).

Throwaway SQLite database migrated to head, Flask test client, Clover SIMULATED (never contacted).
`main()` returns an exit code, like the other tests of this app."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
sys.path.insert(0, APP_DIR)
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-test-secret"
os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
os.environ.pop("RFONE_UI_LANGUAGE", None)
sys.path.insert(0, os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store")))

# The full Alembic chain of the live tree does not run on SQLite (pre-existing: k9g120261112 alters
# constraints), so the schema is created from the models; the POS migration itself is checked on PostgreSQL.
from sqlalchemy import create_engine as _ce  # noqa: E402
from rfone_data_store import models as _m, people_registry as _pr  # noqa: E402,F401
from rfone_data_store.pos import models as _pm  # noqa: E402,F401
import rfone_data_store.kitchen, rfone_data_store.kitchen_configuration  # noqa: E402,F401

import app as web_app  # noqa: E402  (imports every module that declares tables)
_eng = _ce(os.environ["RFONE_DATABASE_URL"])
_m.Base.metadata.create_all(_eng)
_eng.dispose()
from db import SessionFactory  # noqa: E402
from sqlalchemy import select, text  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402
from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import rfone_account_service as account_service  # noqa: E402
from rfone_data_store.pos import clover_pos, service  # noqa: E402
from rfone_data_store.pos.models import PosOrder, PosTableAssignment  # noqa: E402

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

    with SessionFactory() as s:
        a = account_service.create_account(s, username="waiter1", display_name="Mario Rossi", password="Waiter1Pass!", status="ACTIVE")
        b = account_service.create_account(s, username="waiter2", display_name="Lucia Bianchi", password="Waiter2Pass!", status="ACTIVE")
        account_service.create_account(s, username="plain", display_name="Plain User", password="PlainPass1!", status="ACTIVE")
        for acc in (a, b):
            account_service.set_domain_access(s, account_id=acc.id, domain_code="POS", enabled=True, role_code=None)
        s.commit()
        a_id, b_id = a.id, b.id

    anon = web_app.app.test_client()
    r = anon.get("/restaurant/pos")
    check("anonymous visit is sent to the RF-One login", r.status_code == 302 and "/login" in r.headers["Location"])
    plain = web_app.app.test_client()
    login(plain, "plain", "PlainPass1!")
    check("an account without POS access gets 403", plain.get("/restaurant/pos").status_code == 403)

    ca, cb = web_app.app.test_client(), web_app.app.test_client()
    login(ca, "waiter1", "Waiter1Pass!")
    login(cb, "waiter2", "Waiter2Pass!")
    check("Home shows the POS card with access", b'href="/restaurant/pos"' in ca.get("/").data)
    check("without the Mount Dora location the page is 404", ca.get("/restaurant/pos").status_code == 404)

    with SessionFactory() as s:
        mer = m.Merchant(name="Rome's Flavours - MD", source_merchant_id=MD)
        s.add(mer)
        s.flush()
        loc = m.Location(merchant_id=mer.id, name="Rome's Flavours - MD", timezone="America/New_York")
        s.add(loc)
        s.commit()
        loc_id = loc.id

    page = ca.get("/restaurant/pos").data.decode()
    check("no table configured: the page says the list is missing", "The Mount Dora table list is missing" in page)
    check("the RF-One user name is shown at the top", "Mario Rossi" in page)
    check("the tables page has its contextual help (How POS works)", "data-how-works" in page and 'id="pos-tables"' in page)

    with SessionFactory() as s:
        for label, area in (("In 01", "Main Dining Room"), ("In 02", "Main Dining Room"), ("In 03", "Main Dining Room"),
                            ("In 04", "Main Dining Room"), ("Patio 01", "Patio"), ("Back 01", "Backyard")):
            s.add(m.PhysicalTable(location_id=loc_id, table_number=label, name=label, area=area, active=True))
        s.commit()
        tid = {t.name: t.id for t in s.scalars(select(m.PhysicalTable))}

    csrf_a = csrf_of(ca.get("/restaurant/pos").data)
    csrf_b = csrf_of(cb.get("/restaurant/pos").data)
    tables = ca.get("/restaurant/pos/api/tables").json["tables"]
    check("configured tables are listed free", len(tables) == 6 and all(t["state"] == "free" for t in tables))

    r = ca.post(f"/restaurant/pos/api/tables/{tid['In 01']}/assign", data={"csrf_token": csrf_a, "guests": "0"})
    check("0 guests is refused", r.status_code == 400 and r.json["error"] == "guests")
    r = ca.post(f"/restaurant/pos/api/tables/{tid['In 01']}/assign", data={"csrf_token": "bad", "guests": "3"})
    check("assign without CSRF is refused", r.status_code == 400)
    r = ca.post(f"/restaurant/pos/api/tables/{tid['In 01']}/assign", data={"csrf_token": csrf_a, "guests": "3"})
    check("a free table is assigned with its guests", r.status_code == 200 and r.json["ok"] and r.json["guests"] == 3, r.data)
    asg1 = r.json["assignment_id"]
    r = cb.post(f"/restaurant/pos/api/tables/{tid['In 01']}/assign", data={"csrf_token": csrf_b, "guests": "2"})
    check("a second waiter cannot take the same table and sees the holder", r.status_code == 409 and r.json["holder"] == "Rossi M.", r.data)
    tb = {t["label"]: t for t in cb.get("/restaurant/pos/api/tables").json["tables"]}
    check("other waiter sees the table as assigned, with name, not selectable", tb["In 01"]["state"] == "other"
          and tb["In 01"]["holder"] == "Rossi M." and tb["In 01"]["assignment_id"] is None)
    check("the other waiter cannot open the order page", cb.get(f"/restaurant/pos/table/{asg1}").status_code == 403)
    r = ca.post(f"/restaurant/pos/api/tables/{tid['In 01']}/assign", data={"csrf_token": csrf_a, "guests": "3"})
    check("re-choosing your own table returns the same assignment", r.json.get("assignment_id") == asg1)

    # Race: the check passes on both tablets, the database decides.
    with SessionFactory() as s:
        s.add(PosTableAssignment(location_id=loc_id, physical_table_id=tid["In 01"], account_id=b_id, guest_count=2,
                                 status="OPEN", opened_at=datetime.now(timezone.utc)))
        try:
            s.commit()
            check("the database refuses a second OPEN assignment for a table", False)
        except IntegrityError:
            check("the database refuses a second OPEN assignment for a table", True)
    original = service._open_assignment
    calls = {"n": 0}

    def stale_check(db, table_id):
        calls["n"] += 1
        return None if calls["n"] == 1 else original(db, table_id)
    service._open_assignment = stale_check
    try:
        with SessionFactory() as s:
            acc_b = s.get(m.RFOneAccount, b_id)
            try:
                service.assign_table(s, account=acc_b, location_id=loc_id, physical_table_id=tid["In 01"], guests=2)
                check("simultaneous choice: the loser gets TableTaken with the holder", False)
            except service.TableTaken as e:
                check("simultaneous choice: the loser gets TableTaken with the holder", e.holder == "Rossi M.")
    finally:
        service._open_assignment = original

    page = ca.get(f"/restaurant/pos/table/{asg1}").data.decode()
    check("order page renders with buttons, table and guests", all(x in page for x in ("Review order", "Send to Clover", "Table In 01", "3 guests")))
    check("order page has its own contextual help", 'id="pos-order"' in page and "data-how-works" in page)

    # A table opened by mistake is given back; never once a send was attempted, never by someone else.
    r = ca.post(f"/restaurant/pos/api/tables/{tid['Back 01']}/assign", data={"csrf_token": csrf_a, "guests": "4"})
    wrong = r.json["assignment_id"]
    check("another waiter cannot give back this table", cb.post(f"/restaurant/pos/api/assignments/{wrong}/release", data={"csrf_token": csrf_b}).status_code == 403)
    check("release without CSRF is refused", ca.post(f"/restaurant/pos/api/assignments/{wrong}/release", data={"csrf_token": "bad"}).status_code == 400)
    check("a table with nothing sent is given back", ca.post(f"/restaurant/pos/api/assignments/{wrong}/release", data={"csrf_token": csrf_a}).json.get("ok"))
    back = {t["label"]: t for t in cb.get("/restaurant/pos/api/tables").json["tables"]}["Back 01"]
    check("the table given back is free for everyone", back["state"] == "free")
    check("its order page is closed", ca.get(f"/restaurant/pos/table/{wrong}").status_code == 404)
    with SessionFactory() as s:
        ts = s.get(m.TableService, s.get(PosTableAssignment, wrong).table_service_id)
        check("its Table Service is closed with no guests counted", ts.closed_at is not None and ts.declared_guest_count is None)

    cat = ca.get("/restaurant/pos/api/catalog").json["catalog"]
    check("catalog: Clover categories in Clover order", [c["name"] for c in cat["categories"]] == ["Appetizers", "Pasta", "Beverages", "Other"])
    check("catalog: hidden items are excluded", "ITHID" not in cat["items"] and "ITHID" not in cat["categories"][1]["items"])
    check("catalog: item -> modifier groups and limits from Clover", cat["items"]["ITCARB"]["groups"] == ["MGTYPE", "MGADD"]
          and cat["groups"]["MGTYPE"]["min"] == 1 and cat["groups"]["MGADD"]["max"] == 2)

    def submit(client, csrf, asg, lines, key="k1"):
        return client.post(f"/restaurant/pos/api/assignments/{asg}/submit",
                           data={"csrf_token": csrf, "payload": json.dumps(lines), "submission_key": key})

    sim = clover_pos.client_for(MD, database_url=os.environ["RFONE_DATABASE_URL"])
    atomic = lambda: sum(1 for c in sim.calls if c[1] == "atomic_order")  # noqa: E731

    bad_cases = [
        ([{"item_id": "ITCARB", "modifier_ids": [], "note": "", "pivot": 1}], "requires at least 1"),
        ([{"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 4}], "pivot must be 1..3"),
        ([{"item_id": "ITBRU", "modifier_ids": ["MOPAN"], "note": "", "pivot": 1}], "not allowed"),
        ([{"item_id": "ITCARB", "modifier_ids": ["MOFET", "MOPAN", "MOPEC", "MOEGG"], "note": "", "pivot": 1}], "at most 2"),
        ([{"item_id": "ITCARB", "modifier_ids": ["MOFET", "MOGF"], "note": "", "pivot": 1}], "at most 1"),
        ([{"item_id": "ITHID", "modifier_ids": [], "note": "", "pivot": 1}], "not in the Clover catalog"),
        ([{"item_id": "ITPASTALB", "modifier_ids": [], "note": "", "pivot": 1}], "ring it on the Clover station"),
        ([], "empty"),
    ]
    for lines, expect in bad_cases:
        r = submit(ca, csrf_a, asg1, lines)
        check(f"invalid draft refused ({expect})", r.status_code == 400 and expect in (r.json.get("detail") or r.json.get("error") or ""), r.data)
    check("an invalid draft sends nothing to Clover", atomic() == 0)
    r = submit(cb, csrf_b, asg1, [{"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}])
    check("another waiter cannot send this table's order", r.status_code == 403)

    good = [
        {"item_id": "ITCARB", "modifier_ids": ["MOFET", "MOPAN"], "note": "well done", "pivot": 2},
        {"item_id": "ITBRU", "modifier_ids": ["MOGAR"], "note": "", "pivot": 1},
        {"item_id": "ITSODA", "modifier_ids": [], "note": "no ice", "pivot": 3},
        {"item_id": "ITGUEST", "modifier_ids": [], "note": "", "pivot": 3},
    ]
    r = submit(ca, csrf_a, asg1, good)
    o = r.json["order"]
    check("valid draft: order created on Clover and print requested", r.status_code == 200 and o["order_state"] == "CREATED"
          and o["print_state"] == "REQUESTED" and o["clover_order_id"], r.data)
    sent = sim.orders[o["clover_order_id"]]
    check("ticket title: table, waiter, guests", sent["title"] == "Table In 01 · Rossi M. · 3 guests", sent["title"])
    lis = sent["lineItems"]["elements"]
    check("lines sorted by pivot with real item ids", [li["item"]["id"] for li in lis] == ["ITBRU", "ITCARB", "ITSODA", "ITGUEST"])
    check("pivot and note in the line note", [li["note"] for li in lis] == ["P1", "P2 · well done", "P3 · no ice", "P3"])
    check("real modifier ids on the line", [x["modifier"]["id"] for x in lis[1]["modifications"]["elements"]] == ["MOFET", "MOPAN"])
    check("each modification also carries its name and amount, like the Clover station",
          [(x["name"], x["amount"]) for x in lis[1]["modifications"]["elements"]] == [("Fettuccine", 0), ("Pancetta", 400)], lis[1]["modifications"])
    check("# Guest goes with the table's guests as its quantity (3 guests = 3000)", lis[3].get("unitQty") == 3000, lis[3])
    check("fixed-price lines carry no quantity", all("unitQty" not in li for li in lis[:3]))
    check("order note carries the recovery marker", sent["note"].startswith("RF1-POS-"))
    check("waiter without a certain Clover link: not set on Clover", o["employee_state"] == "NOT_LINKED")
    with SessionFactory() as s:
        row = s.scalars(select(PosOrder).where(PosOrder.assignment_id == asg1)).one()
        check("RF-One keeps the Clover order reference", row.clover_order_id == o["clover_order_id"])

    r = ca.post(f"/restaurant/pos/api/assignments/{asg1}/release", data={"csrf_token": csrf_a})
    check("a table with an order is never given back", r.status_code == 409 and r.json["error"] == "order_exists")
    n = atomic()
    for _ in range(3):
        r = submit(ca, csrf_a, asg1, good, key="other-key")
    check("double tap / repeated send never creates a second order", atomic() == n and r.json["order"]["clover_order_id"] == o["clover_order_id"])
    prints = sum(1 for c in sim.calls if c[1] == "print_event")
    r = ca.post(f"/restaurant/pos/api/assignments/{asg1}/print", data={"csrf_token": csrf_a})
    check("retry print on an accepted request sends no second print", sum(1 for c in sim.calls if c[1] == "print_event") == prints)
    r = ca.post(f"/restaurant/pos/api/assignments/{asg1}/print-status", data={"csrf_token": csrf_a})
    check("print status while Clover still holds the job: still 'requested'", r.json["order"]["print_state"] == "REQUESTED")
    sim.complete_print(o["print_event_id"])
    r = ca.post(f"/restaurant/pos/api/assignments/{asg1}/print-status", data={"csrf_token": csrf_a})
    check("printed lines on Clover -> printed (confirmed)", r.json["order"]["print_state"] == "PRINTED", r.data)
    page = ca.get(f"/restaurant/pos/table/{asg1}").data.decode()
    check("after sending, the page reopens on the result (order embedded)", '"order_state": "CREATED"' in page)

    def new_table(label, guests=2):
        r = ca.post(f"/restaurant/pos/api/tables/{tid[label]}/assign", data={"csrf_token": csrf_a, "guests": str(guests)})
        return r.json["assignment_id"]

    one = [{"item_id": "ITCAL", "modifier_ids": [], "note": "", "pivot": 1}]
    # Answer lost after Clover created the order.
    asg2 = new_table("In 02")
    sim.fail["create"] = "timeout_after"
    n = atomic()
    r = submit(ca, csrf_a, asg2, one)
    check("lost answer -> 'not confirmed', no print", r.json["order"]["order_state"] == "UNCERTAIN" and r.json["order"]["print_state"] == "NONE")
    r = submit(ca, csrf_a, asg2, one)
    check("retry finds the order on Clover and adopts it (no second order)", r.json["order"]["order_state"] == "CREATED" and atomic() == n + 1
          and r.json["order"]["print_state"] == "REQUESTED", r.data)
    # Request lost before Clover.
    asg3 = new_table("In 03")
    sim.fail["create"] = "timeout_before"
    n = atomic()
    submit(ca, csrf_a, asg3, one)
    r = submit(ca, csrf_a, asg3, one)
    check("nothing on Clover -> the retry creates the order once", r.json["order"]["order_state"] == "CREATED" and atomic() == n + 2)
    # Refused by Clover, then sent again.
    asg4 = new_table("In 04")
    sim.fail["create"] = "refuse"
    r = submit(ca, csrf_a, asg4, one)
    check("refused order -> 'not created' with the reason", r.json["order"]["order_state"] == "FAILED" and "refused" in r.json["order"]["order_message"])
    r = submit(ca, csrf_a, asg4, one)
    check("a refused draft can be sent again", r.json["order"]["order_state"] == "CREATED")
    # Print fails, the order stays; retry the print only.
    asg5 = new_table("Patio 01")
    sim.fail["print"] = "refuse"
    n = atomic()
    r = submit(ca, csrf_a, asg5, one)
    o5 = r.json["order"]
    check("print refused: order kept, print failed (shown separately)", o5["order_state"] == "CREATED" and o5["print_state"] == "FAILED")
    sim.fail["print"] = "timeout"
    r = ca.post(f"/restaurant/pos/api/assignments/{asg5}/print", data={"csrf_token": csrf_a})
    check("print retry without answer -> print not confirmed", r.json["order"]["print_state"] == "UNCERTAIN")
    r = ca.post(f"/restaurant/pos/api/assignments/{asg5}/print", data={"csrf_token": csrf_a})
    check("retry print only: requested, same order, no new order", r.json["order"]["print_state"] == "REQUESTED"
          and r.json["order"]["clover_order_id"] == o5["clover_order_id"] and atomic() == n + 1)

    # A send in progress (another tap / tablet) is not repeated.
    asg6 = new_table("Back 01")
    with SessionFactory() as s:
        acc = s.get(m.RFOneAccount, a_id)
        s.add(PosOrder(assignment_id=asg6, account_id=a_id, merchant_id=MD, submission_key="x", marker="RF1-POS-TESTLEASE",
                       payload={"lines": one}, order_state="SUBMITTING", attempts=1, print_state="NONE",
                       attempt_started_at=datetime.now(timezone.utc), created_at=datetime.now(timezone.utc),
                       updated_at=datetime.now(timezone.utc)))
        s.commit()
    n = atomic()
    r = submit(ca, csrf_a, asg6, one)
    check("while a send is in progress a second tap waits (no Clover call)", r.json["order"]["order_state"] == "SUBMITTING" and atomic() == n)

    # Waiter linked with certainty to one Mount Dora Clover employee.
    with SessionFactory() as s:
        emp = m.Employee(location_id=loc_id, display_name="Lucia Bianchi")
        s.add(emp)
        s.flush()
        s.add(m.EmployeeContextLink(employee_id=emp.id, rfone_account_id=b_id))
        s.add(m.EmployeeCloverLink(employee_id=emp.id, location_id=loc_id, merchant_id=MD, external_employee_id="EMPB1", state="PRESENT"))
        s.commit()
        check("certain link -> the Clover employee", service.resolve_clover_employee(s, b_id, MD) == ("EMPB1", "LINKED"))
        s.add(m.EmployeeCloverLink(employee_id=emp.id, location_id=loc_id, merchant_id=MD, external_employee_id="EMPB2", state="PRESENT"))
        s.commit()
        check("two Clover identities -> ambiguous, not set", service.resolve_clover_employee(s, b_id, MD) == (None, "AMBIGUOUS"))
        s.execute(text("delete from employee_clover_links where external_employee_id='EMPB2'"))
        s.commit()
    csrf_b = csrf_of(cb.get("/restaurant/pos").data)
    rb = cb.post(f"/restaurant/pos/api/tables/{tid['In 02']}/assign", data={"csrf_token": csrf_b, "guests": "1"})
    check("table held by another waiter stays refused", rb.status_code == 409)
    with SessionFactory() as s:
        s.add(m.PhysicalTable(location_id=loc_id, table_number="In 05", name="In 05", area="Main Dining Room", active=True))
        s.commit()
        t5 = s.scalars(select(m.PhysicalTable).where(m.PhysicalTable.name == "In 05")).one().id
    rb = cb.post(f"/restaurant/pos/api/tables/{t5}/assign", data={"csrf_token": csrf_b, "guests": "1"})
    r = submit(cb, csrf_b, rb.json["assignment_id"], one)
    o = r.json["order"]
    check("linked waiter: employee set on the Clover order", o["employee_state"] == "SET"
          and sim.orders[o["clover_order_id"]].get("employee") == {"id": "EMPB1"})

    # Clover not configured on the server.
    os.environ.pop("RFONE_POS_CLOVER_MODE")
    try:
        page = ca.get("/restaurant/pos").data.decode()
        check("no Clover configuration: the page says so", "Clover is not configured on this server" in page)
        r = submit(ca, csrf_a, asg1, good)
        check("no Clover configuration: sending is refused", r.status_code == 503 and r.json["error"] == "clover_off")
    finally:
        os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
    try:
        clover_pos.client_for(MD, database_url="postgresql://x")
        check("the simulator is refused on a shared database", False)
    except clover_pos.CloverNotConfigured:
        check("the simulator is refused on a shared database", True)

    print(f"{len(passed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    code = main()
    try:
        os.remove(_DB)
    except OSError:
        pass
    sys.exit(code)
