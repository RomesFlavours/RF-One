#!/usr/bin/env python
"""HTTP checks for POS Add to order and Close table (Mount Dora prototype).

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
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_add_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-add-test-secret"
os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
os.environ.pop("RFONE_UI_LANGUAGE", None)
sys.path.insert(0, os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store")))

from sqlalchemy import create_engine as _ce  # noqa: E402
from rfone_data_store import models as _m, people_registry as _pr  # noqa: E402,F401
from rfone_data_store.pos import models as _pm  # noqa: E402,F401
import rfone_data_store.kitchen, rfone_data_store.kitchen_configuration  # noqa: E402,F401

import app as web_app  # noqa: E402
# These checks drive Close table by hand; the table freeing itself once paid has its own checks
# (test_pos_free_table.py), so here the background look never runs.
__import__("pos_routes").PAID_EVERY = float("inf")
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

    with SessionFactory() as s:
        a = account_service.create_account(s, username="waiter1", display_name="Mario Rossi", password="Waiter1Pass!", status="ACTIVE")
        b = account_service.create_account(s, username="waiter2", display_name="Lucia Bianchi", password="Waiter2Pass!", status="ACTIVE")
        for acc in (a, b):
            account_service.set_domain_access(s, account_id=acc.id, domain_code="POS", enabled=True, role_code=None)
        mer = m.Merchant(name="Rome's Flavours - MD", source_merchant_id=MD)
        s.add(mer)
        s.flush()
        loc = m.Location(merchant_id=mer.id, name="Rome's Flavours - MD", timezone="America/New_York")
        s.add(loc)
        s.flush()
        for label in ("In 01", "In 02", "In 03", "In 04", "In 05", "In 06", "In 07", "PT01"):
            s.add(m.PhysicalTable(location_id=loc.id, table_number=label, name=label, area="Main Dining Room", active=True))
        s.commit()
        tid = {t.name: t.id for t in s.scalars(select(m.PhysicalTable))}

    ca, cb = web_app.app.test_client(), web_app.app.test_client()
    login(ca, "waiter1", "Waiter1Pass!")
    login(cb, "waiter2", "Waiter2Pass!")
    csrf_a = csrf_of(ca.get("/restaurant/pos").data)
    csrf_b = csrf_of(cb.get("/restaurant/pos").data)
    sim = clover_pos.client_for(MD, database_url=os.environ["RFONE_DATABASE_URL"])
    calls = lambda kind: sum(1 for c in sim.calls if c[1] == kind)  # noqa: E731

    def open_table(label, guests=3):
        r = ca.post(f"/restaurant/pos/api/tables/{tid[label]}/assign", data={"csrf_token": csrf_a, "guests": str(guests)})
        return r.json["assignment_id"]

    def first_send(asg, lines=None):
        lines = lines or [{"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}]
        r = ca.post(f"/restaurant/pos/api/assignments/{asg}/submit",
                    data={"csrf_token": csrf_a, "payload": json.dumps(lines), "submission_key": f"first-{asg}"})
        return r.json["order"]

    def add(asg, lines, key, client=None, csrf=None, **extra):
        return (client or ca).post(f"/restaurant/pos/api/assignments/{asg}/add",
                                   data={"csrf_token": csrf or csrf_a, "payload": json.dumps(lines), "submission_key": key, **extra})

    def close(asg, client=None, csrf=None):
        return (client or ca).post(f"/restaurant/pos/api/assignments/{asg}/close", data={"csrf_token": csrf or csrf_a})

    def clover_lines(order_id):
        return sim.orders[order_id]["lineItems"]["elements"]

    carb = {"item_id": "ITCARB", "modifier_ids": ["MOFET", "MOPAN"], "note": "well done", "pivot": 2}
    soda = {"item_id": "ITSODA", "modifier_ids": [], "note": "no ice", "pivot": 3}
    cal = {"item_id": "ITCAL", "modifier_ids": [], "note": "", "pivot": 1}

    # ---- the normal path ----
    asg = open_table("In 01")
    r = add(asg, [soda], "early")
    check("before the first send, Add to order is refused", r.status_code == 409 and r.json["error"] == "no_order")
    o = first_send(asg)
    oid = o["clover_order_id"]
    check("first send creates the Clover order", o["order_state"] == "CREATED" and len(clover_lines(oid)) == 1)
    page = ca.get(f"/restaurant/pos/table/{asg}").data.decode()
    check("the order page offers Send additions and Close table", "Send additions" in page and "Close table" in page)
    total_before = sim.orders[oid]["total"]
    atomic = calls("atomic_order")
    r = add(asg, [carb, soda], "round-a")
    o = r.json["order"]
    rnd = o["rounds"][-1]
    lis = clover_lines(oid)
    check("additions go onto the SAME Clover order (no new order)", r.status_code == 200 and calls("atomic_order") == atomic
          and o["clover_order_id"] == oid and len(lis) == 3, r.data)
    check("the round is created and numbered after the first send", rnd["state"] == "CREATED" and rnd["n"] == 2)
    check("added lines: real item ids, pivot and note in the line note",
          [(li["item"]["id"], li["note"]) for li in lis[1:]] == [("ITCARB", "P2 · well done"), ("ITSODA", "P3 · no ice")])
    check("modifiers applied to the added line, with name and amount",
          [(x["modifier"]["id"], x["name"], x["amount"]) for x in lis[1]["modifications"]["elements"]] == [("MOFET", "Fettuccine", 0), ("MOPAN", "Pancetta", 400)])
    check("the order total is raised by Clover's price of the new lines",
          sim.orders[oid]["total"] == total_before + 1900 + 400 + 350 and rnd["total_state"] == "SET", (sim.orders[oid]["total"], total_before))
    check("the kitchen print of the addition is requested", rnd["print_state"] == "REQUESTED")
    n_lines, n_prints = len(lis), calls("print_event")
    for _ in range(3):
        add(asg, [carb, soda], "round-a")
    check("double tap / repeated Send additions never adds the lines twice",
          len(clover_lines(oid)) == n_lines and calls("print_event") == n_prints)
    r = add(asg, [cal], "round-b")
    check("a second addition, with its own key, is added once", r.json["order"]["rounds"][-1]["n"] == 3 and len(clover_lines(oid)) == n_lines + 1)
    check("another waiter cannot add to this table", add(asg, [cal], "x", client=cb, csrf=csrf_b).status_code == 403)
    check("another waiter cannot close this table", close(asg, client=cb, csrf=csrf_b).status_code == 403)
    r = add(asg, [{"item_id": "ITCARB", "modifier_ids": [], "note": "", "pivot": 1}], "bad")
    check("an invalid addition is refused and sends nothing", r.status_code == 400 and "requires at least 1" in r.json["detail"]
          and len(clover_lines(oid)) == n_lines + 1)

    # ---- closing ----
    r = close(asg)
    check("Close table before payment is refused (not paid)", r.status_code == 409 and r.json["error"] == "not_paid")
    tb = {t["label"]: t for t in ca.get("/restaurant/pos/api/tables").json["tables"]}
    check("the table stays yours while unpaid", tb["In 01"]["state"] == "mine")
    sim.pay(oid)
    r = add(asg, [cal], "after-pay")
    check("nothing can be added once Clover shows the order paid", r.status_code == 409 and r.json["error"] == "order_paid"
          and len(clover_lines(oid)) == n_lines + 1)
    r = close(asg)
    check("Close table after payment frees the table", r.status_code == 200 and r.json["ok"], r.data)
    tb = {t["label"]: t for t in cb.get("/restaurant/pos/api/tables").json["tables"]}
    check("the closed table is free for everyone", tb["In 01"]["state"] == "free")
    check("the closed table's page is gone", ca.get(f"/restaurant/pos/table/{asg}").status_code == 404)
    with SessionFactory() as s:
        row = s.get(PosTableAssignment, asg)
        ts = s.get(m.TableService, row.table_service_id)
        check("assignment and Table Service closed, guests kept", row.status == "CLOSED" and row.closed_at
              and ts.closed_at is not None and ts.declared_guest_count == 3)

    asg_n = open_table("In 07")
    r = close(asg_n)
    check("Close table with nothing sent is refused (Give table back is the way)", r.status_code == 409 and r.json["error"] == "no_order")
    ca.post(f"/restaurant/pos/api/assignments/{asg_n}/release", data={"csrf_token": csrf_a})

    # ---- unclear answers ----
    asg = open_table("In 02")
    oid = first_send(asg)["clover_order_id"]
    sim.fail["line"] = "timeout_after"          # Clover added the line but the answer was lost
    r = add(asg, [cal, soda], "lost")
    rnd = r.json["order"]["rounds"][-1]
    check("lost answer on an added line -> not confirmed, no print", rnd["state"] == "UNCERTAIN" and rnd["print_state"] == "NONE")
    r = add(asg, [cal], "another")
    check("no new addition while the last one is not confirmed", r.status_code == 409 and r.json["error"] == "round_pending")
    r = close(asg)
    check("no closing while the last addition is not confirmed", r.status_code == 409 and r.json["error"] == "round_pending")
    r = add(asg, [], "lost")
    rnd = r.json["order"]["rounds"][-1]
    notes = [li["note"] for li in clover_lines(oid)]
    check("retry finds the lost line on Clover and adopts it (no duplicate)", rnd["state"] == "CREATED"
          and notes.count("P1") == 2 and notes.count("P3 · no ice") == 1, notes)

    asg = open_table("In 03")
    oid = first_send(asg)["clover_order_id"]
    sim.fail["line"] = "timeout_before"         # the request never reached Clover
    add(asg, [soda], "never")
    r = add(asg, [], "never")
    check("nothing reached Clover -> the retry adds the line once", r.json["order"]["rounds"][-1]["state"] == "CREATED"
          and [li["note"] for li in clover_lines(oid)].count("P3 · no ice") == 1)

    sim.fail["mod"] = "timeout_after"
    r = add(asg, [carb], "mod-lost")
    check("lost answer on a modifier -> not confirmed", r.json["order"]["rounds"][-1]["state"] == "UNCERTAIN")
    r = add(asg, [], "mod-lost")
    carb_line = [li for li in clover_lines(oid) if li["item"]["id"] == "ITCARB"]
    check("retry does not apply the modifier twice", r.json["order"]["rounds"][-1]["state"] == "CREATED" and len(carb_line) == 1
          and [x["modifier"]["id"] for x in carb_line[0]["modifications"]["elements"]] == ["MOFET", "MOPAN"], carb_line)

    # ---- refusals ----
    asg = open_table("In 04")
    oid = first_send(asg)["clover_order_id"]
    sim.fail["line"] = "refuse"
    r = add(asg, [soda], "refused")
    rnd = r.json["order"]["rounds"][-1]
    check("refused addition -> not created, with the reason", rnd["state"] == "FAILED" and "refused" in rnd["message"] and not rnd["partial"])
    r = add(asg, [cal], "refused")
    check("a refused addition can be fixed and sent again", r.json["order"]["rounds"][-1]["state"] == "CREATED"
          and [li["item"]["id"] for li in clover_lines(oid)] == ["ITBRU", "ITCAL"])

    asg = open_table("In 05")
    oid = first_send(asg)["clover_order_id"]
    real_add, seen = sim.add_line_item, {"n": 0}

    def second_refused(order_id, line):
        seen["n"] += 1
        return CallResult(False, 400, "bad", message="Item not available") if seen["n"] == 2 else real_add(order_id, line)
    sim.add_line_item = second_refused
    try:
        r = add(asg, [cal, soda], "half")
    finally:
        sim.add_line_item = real_add
    rnd = r.json["order"]["rounds"][-1]
    check("half sent: the round says what is already on Clover", rnd["state"] == "FAILED" and rnd["partial"] and "already on the order" in rnd["message"])
    r = add(asg, [], "half", drop_rest="1")
    rnd = r.json["order"]["rounds"][-1]
    check("'keep only what reached Clover' ends the round without re-adding", rnd["state"] == "CREATED" and rnd["dropped"] == ["US-Soda Can"]
          and [li["item"]["id"] for li in clover_lines(oid)] == ["ITBRU", "ITCAL"], (rnd, clover_lines(oid)))

    # ---- print of an addition ----
    asg = open_table("In 06")
    first_send(asg)
    sim.fail["print"] = "refuse"
    r = add(asg, [cal], "pr")
    check("addition kept when its print is refused", r.json["order"]["rounds"][-1]["state"] == "CREATED"
          and r.json["order"]["rounds"][-1]["print_state"] == "FAILED")
    r = ca.post(f"/restaurant/pos/api/assignments/{asg}/round-print", data={"csrf_token": csrf_a, "n": "2"})
    check("retry print of the addition only", r.json["order"]["rounds"][-1]["print_state"] == "REQUESTED")
    n_prints = calls("print_event")
    ca.post(f"/restaurant/pos/api/assignments/{asg}/round-print", data={"csrf_token": csrf_a, "n": "2"})
    check("an accepted print is not sent again", calls("print_event") == n_prints)

    # ---- Clover unreadable / order gone ----
    sim.fail["read"] = "error"
    n_line_calls = calls("line_item")
    r = add(asg, [cal], "unreadable")
    check("Clover unreadable at the start: refused, nothing sent", r.status_code == 409 and r.json["error"] == "clover_read"
          and calls("line_item") == n_line_calls)
    with SessionFactory() as s:
        oid = s.scalars(select(_pm.PosOrder).where(_pm.PosOrder.assignment_id == asg)).one().clover_order_id
    sim.orders.pop(oid)
    r = close(asg)
    check("order deleted on Clover: the table can be closed, and says so", r.status_code == 200 and r.json["clover_order_missing"])

    # ---- void one sent item, with the manager passcode (Shelbi, 16 Dec 2026) ----
    PASS = "Manager-test-1"
    with SessionFactory() as s:
        t = account_service.create_account(s, username="mdtablet-test", display_name="Tablet", password=PASS, status="ACTIVE")
        t.username = __import__("pos_routes").TABLET_USERNAME
        s.commit()

    def void(asg, ref, reason="Entered by mistake", code=PASS, client=None, csrf=None):
        return (client or ca).post(f"/restaurant/pos/api/assignments/{asg}/void",
                                   data={"csrf_token": csrf or csrf_a, "ref": ref, "reason": reason, "passcode": code})

    asg = open_table("In 07")
    first = [{"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}, {"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}]
    oid = first_send(asg, first)["clover_order_id"]
    add(asg, [carb, soda], "void-round")
    ids = [li["id"] for li in clover_lines(oid)]
    start = sim.orders[oid]["total"]
    page = ca.get(f"/restaurant/pos/table/{asg}").data.decode()
    check("the order page has the void window and the remove button", 'id="m-void"' in page and "cl-rm" in page)
    check("a wrong passcode voids nothing", void(asg, "2:0", code="nope").json["error"] == "pc_wrong" and len(clover_lines(oid)) == 4)
    check("a void needs a reason", void(asg, "2:0", reason=" ").json["error"] == "void_reason" and len(clover_lines(oid)) == 4)
    check("another waiter cannot void on this table", void(asg, "2:0", client=cb, csrf=csrf_b).status_code == 403)
    check("an item that was never sent cannot be voided", void(asg, "2:9").json["error"] == "void_unknown" and void(asg, "x").json["error"] == "void_unknown")
    r = void(asg, "2:0")
    check("the void takes exactly that item off the Clover order", r.status_code == 200 and [li["id"] for li in clover_lines(oid)] == [ids[0], ids[1], ids[3]], r.data)
    check("the total goes down by the item and its modifiers", sim.orders[oid]["total"] == start - 2300, sim.orders[oid]["total"])
    check("the tablet shows it as voided, the others not",
          [x["voided"] for x in r.json["order"]["rounds"][0]["lines"]] == [True, False] and not any(x["voided"] for x in r.json["order"]["lines"]))
    void(asg, "2:0")
    check("a double tap never voids a second item", len(clover_lines(oid)) == 3 and sim.orders[oid]["total"] == start - 2300)
    void(asg, "1:0")
    check("one of two identical items: only one comes off", [li["id"] for li in clover_lines(oid)] == [ids[1], ids[3]])
    void(asg, "1:1")
    check("then the other one", [li["id"] for li in clover_lines(oid)] == [ids[3]])
    with SessionFactory() as s:
        v = service.order_for_assignment(s, asg).payload["voids"]
    check("who, why and when are recorded", len(v) == 3 and all(x["by"] and x["reason"] == "Entered by mistake" and x["at"] for x in v))
    sim.fail["delete"] = "refuse"
    r = void(asg, "2:1")
    check("a refusal by Clover leaves the item sent", r.json["error"] == "void_refused" and len(clover_lines(oid)) == 1)
    sim.fail["delete"] = "timeout_after"
    before = sim.orders[oid]["total"]
    r = void(asg, "2:1")
    check("no clear answer but the item is gone: the void is finished, total included",
          r.status_code == 200 and clover_lines(oid) == [] and sim.orders[oid]["total"] == before - 350)
    check("a table whose items were all voided can be closed", close(asg).json.get("closed") is True)

    asg = open_table("PT01")
    oid = first_send(asg)["clover_order_id"]
    sim.pay(oid)
    check("a paid bill is never changed by a void", void(asg, "1:0").json["error"] == "void_paid" and len(clover_lines(oid)) == 1)
    for _ in range(6):
        last = void(asg, "1:0", code="nope")
    check("too many wrong passcodes lock the void", last.status_code == 429 and void(asg, "1:0").json["error"] == "pc_wait")

    # ---- "too many requests" on a write is tried again; nothing else is ----
    real = clover_pos.HttpCloverPos("M", "t")
    answers, seen = [429, 429, 200], []
    real._request_once = lambda me, pa, bo=None: (seen.append(me), CallResult(answers[len(seen) - 1] == 200, answers[len(seen) - 1]))[1]
    keep, clover_pos.WRITE_RETRY_DELAYS = clover_pos.WRITE_RETRY_DELAYS, (0, 0, 0)
    check("a 429 on a write is tried again until it goes through", real.update_order("O", {}).ok and len(seen) == 3)
    for status in (400, 500, 0):
        answers[:], seen[:] = [status] * 5, []
        real.print_order("O")
        check(f"a {status} on a write is not repeated", len(seen) == 1, len(seen))
    clover_pos.WRITE_RETRY_DELAYS = keep

    names = ["In10", "In 02", "In09", "In 01", "In19", "In 08"]
    check("Clover table names with and without a space sort as one series",
          sorted(names, key=service._natural) == ["In 01", "In 02", "In 08", "In09", "In10", "In19"])

    print(f"{len(passed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    code = main()
    try:
        os.remove(_DB)
    except OSError:
        pass
    sys.exit(code)
