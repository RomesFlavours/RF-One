#!/usr/bin/env python
"""HTTP checks for "waiting items are never lost" and "seven servers at once" (Shelbi, 18 Dec 2026).

1. The draft of a table (what was tapped in and not sent, and every item set to wait) is kept on the server: a
   second tablet sees it, a save never overwrites a newer one, sent lines leave it only once Clover has them.
2. With RFONE_POS_HELD_ON_BILL=1 the waiting items go on the Clover bill at the first send, marked printed
   so the next ticket leaves them off; Send now clears the mark and prints them; a void still works.
3. Clover calls are paced per restaurant (rate and at-once limits), bulk is used when switched on (one call
   per send, with a per-line fallback), and an unclear send is finished by the server, never twice.

Throwaway SQLite database, Flask test client, Clover SIMULATED (never contacted). `main()` returns an exit
code, like the other tests of this app."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
from datetime import timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
sys.path.insert(0, APP_DIR)
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_safe_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-safe-test-secret"
os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
os.environ.pop("RFONE_UI_LANGUAGE", None)
os.environ.pop("RFONE_POS_HELD_ON_BILL", None)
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
from rfone_data_store.pos import clover_pos, drafts, service  # noqa: E402
from rfone_data_store.pos.models import PosOrder  # noqa: E402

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

    with SessionFactory() as s:
        a = account_service.create_account(s, username="waiter1", display_name="Mario Rossi", password="Waiter1Pass!", status="ACTIVE")
        account_service.set_domain_access(s, account_id=a.id, domain_code="POS", enabled=True, role_code=None)
        t = account_service.create_account(s, username="mdtablet-test", display_name="Tablet", password=PASS, status="ACTIVE")
        t.username = __import__("pos_routes").TABLET_USERNAME
        mer = m.Merchant(name="Rome's Flavours - MD", source_merchant_id=MD)
        s.add(mer)
        s.flush()
        loc = m.Location(merchant_id=mer.id, name="Rome's Flavours - MD", timezone="America/New_York")
        s.add(loc)
        s.flush()
        loc_id = loc.id
        for label in ("In 01", "In 02", "In 03", "In 04", "In 05", "In 06", "In 07", "In 08", "In 09"):
            s.add(m.PhysicalTable(location_id=loc.id, table_number=label, name=label, area="Main Dining Room", active=True))
        s.commit()
        tid = {t.name: t.id for t in s.scalars(select(m.PhysicalTable))}

    ca, cb = web_app.app.test_client(), web_app.app.test_client()   # two tablets of the same server
    login(ca, "waiter1", "Waiter1Pass!")
    login(cb, "waiter1", "Waiter1Pass!")
    csrf_a, csrf_b = csrf_of(ca.get("/restaurant/pos").data), csrf_of(cb.get("/restaurant/pos").data)
    sim = clover_pos.client_for(MD, database_url=os.environ["RFONE_DATABASE_URL"])
    calls = lambda kind: sum(1 for c in sim.calls if c[1] == kind)  # noqa: E731

    def open_table(label, guests=3):
        r = ca.post(f"/restaurant/pos/api/tables/{tid[label]}/assign", data={"csrf_token": csrf_a, "guests": str(guests)})
        return r.json["assignment_id"]

    def put_draft(asg, lines, base, client=None, csrf=None, key="k"):
        return (client or ca).post(f"/restaurant/pos/api/assignments/{asg}/draft",
                                   data={"csrf_token": csrf or csrf_a, "base_version": str(base),
                                         "draft": json.dumps({"lines": lines, "key": key, "sending": []})})

    def post(asg, what, lines, key, uids=(), held_uids=(), client=None, csrf=None):
        data = {"csrf_token": csrf or csrf_a, "payload": json.dumps(lines), "submission_key": key, "uids": json.dumps(list(uids))}
        if held_uids:
            data["held_uids"] = json.dumps(list(held_uids))
        return (client or ca).post(f"/restaurant/pos/api/assignments/{asg}/{what}", data=data)

    def view(asg):
        return ca.get(f"/restaurant/pos/api/assignments/{asg}/kitchen").json["order"]

    def settled(asg, waiting):
        """The waiting items go on the bill in the background: wait (up to 5 s) until `waiting` are there."""
        for _ in range(100):
            o = view(asg)
            if o["waiting"] == waiting and all(r["state"] == "CREATED" for r in o["rounds"]):
                return o
            time.sleep(0.05)
        return view(asg)

    def draft_of(asg):
        return ca.get(f"/restaurant/pos/api/assignments/{asg}/draft").json["draft"]

    def table_row(label, client=None):
        return next(t for t in (client or ca).get("/restaurant/pos/api/tables").json["tables"] if t["label"].startswith(label))

    def lines_of(order_id):
        return sim.orders[order_id]["lineItems"]["elements"]

    def order_row(asg):
        with SessionFactory() as s:
            return s.scalars(select(PosOrder).where(PosOrder.assignment_id == asg)).one()

    bru = {"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}
    carb = {"item_id": "ITCARB", "modifier_ids": ["MOFET", "MOPAN"], "note": "well done", "pivot": 2}
    soda = {"item_id": "ITSODA", "modifier_ids": [], "note": "", "pivot": 3}
    cal = {"item_id": "ITCAL", "modifier_ids": [], "note": "", "pivot": 2}     # the "dessert" that waits
    D = lambda uid, item, hold=False: dict(item, uid=uid, qty=1, hold=hold)  # noqa: E731

    # ======================= 1. the draft is kept on the server =======================
    with SessionFactory() as s:
        check("the pos_drafts table is there in this database", drafts.available(s))
    asg = open_table("In 01")
    r = ca.get(f"/restaurant/pos/api/assignments/{asg}/draft")
    check("a new table has an empty draft", r.status_code == 200 and r.json["draft"]["lines"] == [] and r.json["draft"]["version"] == 0, r.json)
    r = put_draft(asg, [D("u-bru", bru), D("u-cal", cal, hold=True)], 0)
    check("tablet A saves the draft", r.status_code == 200 and r.json["draft"]["version"] == 1, r.json)
    v1 = r.json["draft"]["version"]
    r = put_draft(asg, [D("u-bru", bru), D("u-cal", cal, hold=True)], v1)
    check("saving the same draft again does not count as a change", r.json["draft"]["version"] == v1)
    r = cb.get(f"/restaurant/pos/api/assignments/{asg}/draft")
    check("tablet B opening the same table sees the waiting dessert",
          [ln["uid"] for ln in r.json["draft"]["lines"]] == ["u-bru", "u-cal"] and r.json["draft"]["lines"][1]["hold"] is True, r.json)
    page = cb.get(f"/restaurant/pos/table/{asg}").get_data(as_text=True)
    check("the order page of tablet B starts from the server's draft", '"u-cal"' in page and "SERVER_DRAFT" in page)
    r = put_draft(asg, [D("u-soda", soda)], 0, client=cb, csrf=csrf_b)
    check("a save based on an old copy is refused with the newer draft (nothing overwritten)",
          r.status_code == 409 and r.json["error"] == "draft_conflict" and len(r.json["draft"]["lines"]) == 2, r.json)
    r = put_draft(asg, [{"uid": "x", "item_id": "ITBRU", "qty": 1, "evil": "<script>"}], v1, key="kk")
    check("unknown fields are dropped", r.status_code == 200 and "evil" not in r.json["draft"]["lines"][0], r.json)
    r = put_draft(asg, [D("u-bru", bru), D("u-cal", cal, hold=True)], r.json["draft"]["version"], key="send-1")
    v = r.json["draft"]["version"]
    check("the Tables screen shows the waiting badge from the server", table_row("In 01", cb).get("waiting") == 1, table_row("In 01", cb))

    # The first send carries the Bruschetta; the dessert keeps waiting in the draft (switch off).
    r = post(asg, "submit", [bru], "send-1", uids=["u-bru"])
    j = r.json
    check("first send goes through", j["ok"] and j["order"]["order_state"] == "CREATED", j)
    check("the sent line leaves the server's draft, the waiting one stays",
          [ln["uid"] for ln in j["draft"]["lines"]] == ["u-cal"] and j["draft"]["version"] > v, j.get("draft"))
    check("the draft gets a new send key (a retry of the next send is a new send)", j["draft"]["key"] != "send-1")
    creates = calls("atomic_order")
    r = post(asg, "submit", [bru], "send-1", uids=["u-bru"], client=cb, csrf=csrf_b)
    check("the same send repeated from tablet B creates nothing new", r.json["ok"] and calls("atomic_order") == creates)
    check("switch off: nothing waits on the bill", r.json["order"]["waiting"] == 0 and table_row("In 01")["waiting"] == 1)

    # A refused send keeps the lines in the draft (the server fixes and sends again).
    asg2 = open_table("In 02")
    put_draft(asg2, [D("r-bru", bru)], 0, key="refused")
    sim.fail["create"] = "refuse"
    r = post(asg2, "submit", [bru], "refused", uids=["r-bru"])
    check("a refused send leaves the lines in the draft",
          r.json["order"]["order_state"] == "FAILED" and [ln["uid"] for ln in r.json["draft"]["lines"]] == ["r-bru"], r.json)

    # ======================= 2. waiting items on the bill (switch on) =======================
    os.environ["RFONE_POS_HELD_ON_BILL"] = "1"
    try:
        asg = open_table("In 03")
        put_draft(asg, [D("h-bru", bru), D("h-carb", carb), D("h-cal", cal, hold=True)], 0, key="h-1")
        tickets_before = len(sim.printed_tickets)
        r = post(asg, "submit", [bru, carb], "h-1", uids=["h-bru", "h-carb"], held_uids=["h-cal"])
        j = r.json
        check("the first send answers without waiting for the dessert", j["ok"] and j.get("held_pending") is True, j)
        o = settled(asg, 1)
        oid = o["clover_order_id"]
        on = {(li.get("item") or {}).get("id"): li for li in lines_of(oid)}
        check("the dessert is on the bill too, a moment later", set(on) >= {"ITBRU", "ITCARB", "ITCAL"}, list(on))
        check("the dessert is added marked printed (Clover keeps it off the next ticket)", on["ITCAL"].get("printed") is True)
        first_ticket = sim.printed_tickets[tickets_before]
        check("the first ticket has the food and not the dessert",
              on["ITCAL"]["id"] not in first_ticket["lines"] and on["ITBRU"]["id"] in first_ticket["lines"], first_ticket)
        d = draft_of(asg)
        check("nothing is left in the draft, and the sent uids are remembered", d["lines"] == [] and "h-cal" in d["gone"], d)
        check("the tablet shows 1 waiting on the bill", o["waiting"] == 1 and table_row("In 03")["waiting"] == 1)
        held_round = next(rd for rd in o["rounds"] if rd["held"])
        check("the waiting round is not printed", held_round["print_state"] == "NONE" and not held_round["fired"], held_round)
        with SessionFactory() as s_:
            po = s_.scalars(select(PosOrder).where(PosOrder.assignment_id == asg)).one()
            check("the waiting line is known as held (the kitchen screen leaves it off)", service.held_line_ids(po) == {on["ITCAL"]["id"]})
        n_lines = len(lines_of(oid))
        post(asg, "submit", [bru, carb], "h-1", uids=["h-bru", "h-carb"], held_uids=["h-cal"])
        post(asg, "add", [], "h-1b", held_uids=["h-cal"])
        settled(asg, 1)
        check("a repeated tap, or a second send naming the same dessert, adds nothing", len(lines_of(oid)) == n_lines)
        r = put_draft(asg, [D("h-cal", cal, hold=True), D("h-new", soda)], d["version"])
        check("an offline tablet saving the sent dessert again does not bring it back",
              [ln["uid"] for ln in r.json["draft"]["lines"]] == ["h-new"], r.json)
        put_draft(asg, [], r.json["draft"]["version"])
        # Second round of drinks: Clover prints what is not marked, so the dessert stays off this ticket too.
        for ev in list(sim.print_events):
            sim.complete_print(ev)
        before = len(sim.printed_tickets)
        r = post(asg, "add", [soda], "h-2", uids=[])
        soda_id = next(li["id"] for li in lines_of(oid) if (li.get("item") or {}).get("id") == "ITSODA")
        t2 = sim.printed_tickets[before]
        check("the drinks round prints the soda only", r.json["ok"] and t2["lines"] == [soda_id], t2)
        # Only a waiting item, added later: it goes on the bill, nothing prints.
        d = draft_of(asg)
        put_draft(asg, [D("h-cal2", cal, hold=True)], d["version"])
        before = len(sim.printed_tickets)
        r = post(asg, "add", [], "h-3", held_uids=["h-cal2"])
        o = settled(asg, 2)
        check("a waiting item alone goes on the bill without a print",
              r.json["ok"] and r.json.get("held_pending") and o["waiting"] == 2 and len(sim.printed_tickets) == before, (r.json, o["waiting"]))
        # Send now (the drinks ticket came out first).
        for ev in list(sim.print_events):
            sim.complete_print(ev)
        updates = calls("line_item_update")
        r = ca.post(f"/restaurant/pos/api/assignments/{asg}/fire", data={"csrf_token": csrf_a})
        j = r.json
        cal_ids = {li["id"] for li in lines_of(oid) if (li.get("item") or {}).get("id") == "ITCAL"}
        fired_ticket = sim.printed_tickets[-1]
        check("Send now clears Clover's mark on both desserts", calls("line_item_update") - updates == 2)
        check("Send now prints both desserts on one ticket", set(fired_ticket["lines"]) == cal_ids, fired_ticket)
        check("after Send now nothing waits", j["ok"] and j["order"]["waiting"] == 0 and table_row("In 03")["waiting"] == 0, j)
        check("the fired rounds share the print", all(rd["print_state"] == "REQUESTED" for rd in j["order"]["rounds"] if rd["held"]), j["order"]["rounds"])
        prints = calls("print_event")
        r = ca.post(f"/restaurant/pos/api/assignments/{asg}/fire", data={"csrf_token": csrf_a})
        check("a second Send now prints nothing again", r.json["ok"] and calls("print_event") == prints)

        # Void a waiting item (manager passcode), before it is fired.
        asg = open_table("In 04")
        put_draft(asg, [D("v-bru", bru), D("v-cal", cal, hold=True)], 0)
        post(asg, "submit", [bru], "v-1", uids=["v-bru"], held_uids=["v-cal"])
        o = settled(asg, 1)
        oid = o["clover_order_id"]
        hr = next(rd for rd in o["rounds"] if rd["held"])
        r = ca.post(f"/restaurant/pos/api/assignments/{asg}/void",
                    data={"csrf_token": csrf_a, "ref": f"{hr['n']}:0", "reason": "Changed their mind", "passcode": PASS})
        check("a waiting item can be voided", r.status_code == 200 and r.json["order"]["waiting"] == 0, r.json)
        check("the voided dessert is off the Clover bill", all((li.get("item") or {}).get("id") != "ITCAL" for li in lines_of(oid)))
        prints = calls("print_event")
        ca.post(f"/restaurant/pos/api/assignments/{asg}/fire", data={"csrf_token": csrf_a})
        check("Send now with only a voided item prints nothing", calls("print_event") == prints)

        # Clover refuses to clear the mark: the screens still get it, the server is told about the paper.
        asg = open_table("In 05")
        put_draft(asg, [D("p-bru", bru), D("p-cal", cal, hold=True)], 0)
        post(asg, "submit", [bru], "p-1", uids=["p-bru"], held_uids=["p-cal"])
        settled(asg, 1)
        sim.fail["line_update"] = "refuse"
        r = ca.post(f"/restaurant/pos/api/assignments/{asg}/fire", data={"csrf_token": csrf_a})
        hr = next(rd for rd in r.json["order"]["rounds"] if rd["held"])
        check("a refused un-mark still fires and says the paper may not print",
              hr["fired"] and hr.get("fire_message") == "fire_paper", hr)

        # Clover's answer for the dessert is lost: the finisher completes it, never twice.
        asg = open_table("In 06")
        put_draft(asg, [D("u-bru", bru), D("u-cal", cal, hold=True)], 0)
        sim.fail["line"] = "timeout_after"
        post(asg, "submit", [bru], "u-1", uids=["u-bru"], held_uids=["u-cal"])
        for _ in range(100):
            o = view(asg)
            if any(rd["held"] and rd["state"] == "UNCERTAIN" for rd in o["rounds"]):
                break
            time.sleep(0.05)
        check("the dessert's answer was lost: the round is unclear", any(rd["held"] and rd["state"] == "UNCERTAIN" for rd in o["rounds"]), o["rounds"])
        check("the dessert is still counted as waiting (in the draft)", table_row("In 06")["waiting"] == 1)
        service.FINISH_AFTER = timedelta(0)
        with SessionFactory() as s_:
            step = service.finish_unclear(s_, sim, asg)
        o = view(asg)
        oid = o["clover_order_id"]
        check("the finisher completes the dessert without adding it twice",
              step == "round" and o["waiting"] == 1 and sum(1 for li in lines_of(oid) if (li.get("item") or {}).get("id") == "ITCAL") == 1, (step, o))
        check("the finisher never prints a waiting item", all(rd["print_state"] == "NONE" for rd in o["rounds"] if rd["held"]))
        service.FINISH_AFTER = timedelta(seconds=20)
    finally:
        os.environ.pop("RFONE_POS_HELD_ON_BILL", None)

    asg = open_table("In 07")
    put_draft(asg, [D("o-bru", bru), D("o-cal", cal, hold=True)], 0)
    r = post(asg, "submit", [bru], "off-1", uids=["o-bru"], held_uids=["o-cal"])
    time.sleep(0.3)
    check("switch off: waiting items stay in the draft, nothing extra on the bill",
          r.json["ok"] and "held_pending" not in r.json and len(lines_of(r.json["order"]["clover_order_id"])) == 1
          and [ln["uid"] for ln in draft_of(asg)["lines"]] == ["o-cal"], r.json)

    # ======================= 3. pacing, bulk, the finisher =======================
    p = clover_pos.Pacer(rate=20, concurrent=2)
    starts, inside, peak = [], [0], [0]
    lock = threading.Lock()

    def one():
        with p:
            with lock:
                starts.append(time.monotonic())
                inside[0] += 1
                peak[0] = max(peak[0], inside[0])
            time.sleep(0.05)
            with lock:
                inside[0] -= 1

    ths = [threading.Thread(target=one) for _ in range(12)]
    t0 = time.monotonic()
    [x.start() for x in ths]
    [x.join() for x in ths]
    starts.sort()
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    check("the pacer keeps calls 1/rate apart", min(gaps) >= 0.045, gaps)
    check("the pacer never lets more than `concurrent` run at once", peak[0] <= 2, peak[0])
    check("12 calls at 20 a second take about 0.55 s", 0.5 <= time.monotonic() - t0 < 1.5, time.monotonic() - t0)
    os.environ["RFONE_POS_CLOVER_RATE"], os.environ["RFONE_POS_CLOVER_CONCURRENT"] = "9", "3"
    clover_pos._PACERS.clear()
    pp = clover_pos.pacer_for("X1")
    check("the pacing comes from the environment, one pacer per restaurant",
          pp.rate == 9 and pp is clover_pos.pacer_for("X1") and pp is not clover_pos.pacer_for("X2"))
    os.environ.pop("RFONE_POS_CLOVER_RATE"), os.environ.pop("RFONE_POS_CLOVER_CONCURRENT")
    clover_pos._PACERS.clear()
    check("bulk is off unless switched on", clover_pos.HttpCloverPos("M", "t").bulk is False)

    sim.bulk = True
    try:
        asg = open_table("In 08")
        r = post(asg, "submit", [bru], "b-1")
        oid = r.json["order"]["clover_order_id"]
        bulk_calls, line_calls = calls("bulk_line_items"), calls("line_item")
        r = post(asg, "add", [soda, soda, carb, cal], "b-2")
        check("a send of 4 items is one bulk call", r.json["ok"] and calls("bulk_line_items") == bulk_calls + 1
              and calls("line_item") == line_calls, (calls("bulk_line_items"), calls("line_item")))
        carb_li = next(li for li in lines_of(oid) if (li.get("item") or {}).get("id") == "ITCARB")
        check("modifiers still go on after a bulk add",
              {mo["modifier"]["id"] for mo in carb_li["modifications"]["elements"]} == {"MOFET", "MOPAN"})
        check("the bulk round is printed", r.json["order"]["rounds"][-1]["print_state"] == "REQUESTED")
        sim.fail["bulk"] = "refuse"
        n = len(lines_of(oid))
        r = post(asg, "add", [soda, cal], "b-3")
        check("a refused bulk falls back to one line at a time", r.json["ok"] and len(lines_of(oid)) == n + 2
              and r.json["order"]["rounds"][-1]["state"] == "CREATED")
        sim.fail["bulk"] = "timeout_after"
        n = len(lines_of(oid))
        r = post(asg, "add", [soda, cal], "b-4")
        check("an unclear bulk answer is uncertain", r.json["order"]["rounds"][-1]["state"] == "UNCERTAIN")
        r = post(asg, "add", [soda, cal], "b-4")
        check("the retry adopts the lines Clover added, never twice",
              r.json["order"]["rounds"][-1]["state"] == "CREATED" and len(lines_of(oid)) == n + 2, len(lines_of(oid)) - n)
    finally:
        sim.bulk = False

    # The finisher: an unclear first send is completed by the server, once.
    service.FINISH_AFTER = timedelta(0)
    asg = open_table("In 09")
    sim.fail["create"] = "timeout_after"        # Clover made the order, the answer was lost
    orders_before = len(sim.orders)
    r = post(asg, "submit", [bru, soda], "f-1")
    check("the send is unclear", r.json["order"]["order_state"] == "UNCERTAIN")
    with SessionFactory() as s:
        check("the finisher lists the unclear table", asg in service.unfinished(s, loc_id))
    with SessionFactory() as s:
        step = service.finish_unclear(s, sim, asg)
    o = order_row(asg)
    check("the server finishes it by finding the order by its marker", step == "order" and o.order_state == "CREATED", (step, o.order_state))
    check("no second order", len(sim.orders) == orders_before + 1)
    check("the ticket print is asked", o.print_state == "REQUESTED", o.print_state)
    with SessionFactory() as s:
        check("nothing left to finish", asg not in service.unfinished(s, loc_id) and service.finish_unclear(s, sim, asg) is None)
    # An unclear round, finished from the Tables poll.
    sim.fail["line"] = "timeout_after"
    r = post(asg, "add", [cal], "f-2")
    check("the round is unclear", r.json["order"]["rounds"][-1]["state"] == "UNCERTAIN")
    n = len(lines_of(o.clover_order_id))
    web_app_pos = __import__("pos_routes")
    check("FINISH_EVERY keeps it to one look every few seconds", web_app_pos.FINISH_EVERY >= 5)
    web_app_pos.FINISH_EVERY = 0                # the earlier polls of this test just looked
    ca.get("/restaurant/pos/api/tables")
    for _ in range(50):
        if order_row(asg).payload["rounds"][-1]["state"] == "CREATED":
            break
        time.sleep(0.1)
    check("the Tables poll finishes the unclear round in the background",
          order_row(asg).payload["rounds"][-1]["state"] == "CREATED", order_row(asg).payload["rounds"][-1])
    check("the line Clover had is adopted, not added again", len(lines_of(o.clover_order_id)) == n)

    # ======================= before migration p5d120261218 is applied =======================
    from sqlalchemy import text as _text
    with SessionFactory() as s_:
        s_.execute(_text("DROP TABLE pos_drafts"))
        s_.commit()
    drafts._AVAILABLE.clear()
    r = ca.get(f"/restaurant/pos/api/assignments/{asg}/draft")
    check("no drafts table: the draft API says so (the tablet keeps its own copy)", r.status_code == 503 and r.json["error"] == "draft_off")
    tables = ca.get("/restaurant/pos/api/tables")
    check("no drafts table: the Tables screen works, each tablet counts its own waiting items",
          tables.status_code == 200 and all("waiting" not in t for t in tables.json["tables"]))
    page = ca.get(f"/restaurant/pos/table/{asg}")
    check("no drafts table: the order page opens", page.status_code == 200 and "SERVER_DRAFT = null" in page.get_data(as_text=True))
    os.environ["RFONE_POS_HELD_ON_BILL"] = "1"
    r = post(asg, "add", [soda], "nodraft-1", uids=["x"], held_uids=["y"])
    os.environ.pop("RFONE_POS_HELD_ON_BILL")
    check("no drafts table: a send still goes through (waiting items stay on the tablet)",
          r.json["ok"] and r.json["order"]["rounds"][-1]["state"] == "CREATED" and "draft" not in r.json, r.json)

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
