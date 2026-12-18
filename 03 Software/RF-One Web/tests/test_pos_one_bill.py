#!/usr/bin/env python
"""HTTP checks for One bill per table (Mount Dora, Shelbi 17 Dec 2026).

On 16 Dec four tables had two bills: one from the tablet, one typed on the Clover station. Before its first
send the tablet now looks for an open, unpaid bill for the same table typed on the station today and adds to
it; with more than one it asks the server; it never guesses and never makes a second order on a retry.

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
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_onebill_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-onebill-test-secret"
os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
os.environ.pop("RFONE_UI_LANGUAGE", None)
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
from rfone_data_store.pos import clover_pos, service, service_rules  # noqa: E402
from rfone_data_store.pos.models import PosOrder  # noqa: E402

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
        account_service.set_domain_access(s, account_id=a.id, domain_code="POS", enabled=True, role_code=None)
        mer = m.Merchant(name="Rome's Flavours - MD", source_merchant_id=MD)
        s.add(mer)
        s.flush()
        loc = m.Location(merchant_id=mer.id, name="Rome's Flavours - MD", timezone="America/New_York")
        s.add(loc)
        s.flush()
        loc_id = loc.id
        for label in ("In 01", "In 02", "In 03", "In 04", "In 05", "In 06", "In 07", "In 08", "In09", "PT01"):
            s.add(m.PhysicalTable(location_id=loc.id, table_number=label, name=label, area="Main Dining Room", active=True))
        s.commit()
        tid = {t.name: t.id for t in s.scalars(select(m.PhysicalTable))}

    ca = web_app.app.test_client()
    login(ca, "waiter1", "Waiter1Pass!")
    csrf = csrf_of(ca.get("/restaurant/pos").data)
    sim = clover_pos.client_for(MD, database_url=os.environ["RFONE_DATABASE_URL"])
    calls = lambda kind: sum(1 for c in sim.calls if c[1] == kind)  # noqa: E731

    def open_table(label, guests=3):
        r = ca.post(f"/restaurant/pos/api/tables/{tid[label]}/assign", data={"csrf_token": csrf, "guests": str(guests)})
        return r.json["assignment_id"]

    def first_send(asg, lines, key, **extra):
        return ca.post(f"/restaurant/pos/api/assignments/{asg}/submit",
                       data={"csrf_token": csrf, "payload": json.dumps(lines), "submission_key": key, **extra}).json

    def add(asg, lines, key):
        return ca.post(f"/restaurant/pos/api/assignments/{asg}/add",
                       data={"csrf_token": csrf, "payload": json.dumps(lines), "submission_key": key}).json

    def lines_of(order_id):
        return sim.orders[order_id]["lineItems"]["elements"]

    bru = {"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}
    carb = {"item_id": "ITCARB", "modifier_ids": ["MOFET", "MOPAN"], "note": "well done", "pivot": 2}
    soda = {"item_id": "ITSODA", "modifier_ids": [], "note": "", "pivot": 3}

    # ---- a bill already open on the station for this table: the tablet adds to it ----
    station = sim.add_station_order("In 05 - Main Dining Room", total=2500, employee="Alyssa Long")
    sim.orders[station]["lineItems"]["elements"].append({"id": "STLINE1", "item": {"id": "ITCAL"}, "printed": True})
    orders_before, creates_before = len(sim.orders), calls("atomic_order")
    asg = open_table("In 05")
    j = first_send(asg, [bru, carb], "k-in05")
    o = j["order"]
    check("the first send goes onto the station's bill", o["order_state"] == "CREATED" and o["clover_order_id"] == station, o)
    check("no second order is created on Clover", len(sim.orders) == orders_before and calls("atomic_order") == creates_before)
    check("the tablet's items are on the station's bill, after its own",
          [li["item"]["id"] for li in lines_of(station)] == ["ITCAL", "ITBRU", "ITCARB"])
    carb_line = lines_of(station)[2]
    check("modifiers go on too", {mo["modifier"]["id"] for mo in carb_line["modifications"]["elements"]} == {"MOFET", "MOPAN"})
    check("the tablet says which bill it joined", (o["attached"] or {}).get("title") == "In 05 - Main Dining Room")
    check("the station's title and server are left alone",
          sim.orders[station]["title"] == "In 05 - Main Dining Room" and sim.orders[station]["employee"]["name"] == "Alyssa Long")
    check("the items are sent to print (as a round)", o["rounds"] and o["rounds"][-1]["print_state"] == "REQUESTED", o["rounds"])
    check("the total goes up by the new items", sim.orders[station]["total"] > 2500, sim.orders[station]["total"])
    page = ca.get(f"/restaurant/pos/table/{asg}")
    check("the table page opens on a station bill", page.status_code == 200)
    j = first_send(asg, [bru, carb], "k-in05")
    check("a repeated tap adds nothing", len(lines_of(station)) == 3 and len(sim.orders) == orders_before)
    j = add(asg, [soda], "k-in05-2")
    check("Add to order keeps going onto the same bill",
          j["ok"] and [li["item"]["id"] for li in lines_of(station)][-1] == "ITSODA" and len(sim.orders) == orders_before)
    with SessionFactory() as s:
        check("the kitchen screen sees the tablet's items as sent",
              len(sum((r["line_ids"] for r in s.scalars(select(PosOrder).where(PosOrder.assignment_id == asg)).one().payload["rounds"]), [])) == 3)
    r = ca.post(f"/restaurant/pos/api/assignments/{asg}/close", data={"csrf_token": csrf})
    check("Close table waits for the payment", r.status_code == 409 and r.json["error"] == "not_paid")
    sim.orders[station]["paymentState"] = "PAID"
    r = ca.post(f"/restaurant/pos/api/assignments/{asg}/close", data={"csrf_token": csrf})
    check("Close table works once the station's bill is paid", r.status_code == 200 and r.json["closed"])

    # ---- the same table written without the space ----
    station9 = sim.add_station_order("In 09 - Main Dining Room")
    asg = open_table("In09")
    o = first_send(asg, [bru], "k-in09")["order"]
    check("'In 09' on the station is the tablet's 'In09'", o["clover_order_id"] == station9)

    # ---- nothing open on the station: a new bill, as before ----
    sim.add_station_order("In 01 - Main Dining Room")                # another table
    sim.add_station_order("In 03 - Main Dining Room", payment_state="PAID")
    sim.add_station_order("In 03 - Patio", payment_state="PARTIALLY_PAID")
    yesterday = int((datetime.now(timezone.utc) - timedelta(days=1, hours=2)).timestamp() * 1000)
    sim.add_station_order("In 03 - Main Dining Room", created_ms=yesterday)
    n_orders = len(sim.orders)
    asg = open_table("In 03")
    o = first_send(asg, [bru], "k-in03")["order"]
    check("a paid, part paid, yesterday's or other table's bill is never used: a new bill is made",
          o["order_state"] == "CREATED" and len(sim.orders) == n_orders + 1 and not o["attached"], o)
    check("the new bill is the tablet's own", "RF1-POS-" in (sim.orders[o["clover_order_id"]]["note"] or ""))
    asg2 = open_table("PT01")
    o = first_send(asg2, [soda], "k-pt01")["order"]
    check("no station bill at all: a new bill", o["order_state"] == "CREATED" and not o["attached"])

    # ---- two bills open for the same table: the server chooses ----
    s1 = sim.add_station_order("In 06 - Main Dining Room", total=1000, employee="Anna Friend")
    s2 = sim.add_station_order("In 06 - Main Dining Room", total=2000, employee="Sophie Rao")
    n_orders, n_lines = len(sim.orders), calls("line_item")
    asg = open_table("In 06")
    o = first_send(asg, [bru], "k-in06")["order"]
    check("two open bills: nothing is guessed", o["order_state"] == "FAILED" and o["order_message"] == "bills_choose")
    check("the server is shown both bills", {c["id"] for c in o["choices"]} == {s1, s2}, o["choices"])
    check("nothing was written to Clover", len(sim.orders) == n_orders and calls("line_item") == n_lines)
    o = first_send(asg, [bru], "k-in06", attach_to=s2)["order"]
    check("the chosen bill takes the items", o["clover_order_id"] == s2 and len(lines_of(s2)) == 1 and not lines_of(s1))
    check("the choice is cleared once used", o["choices"] == [])

    # ---- a chosen bill that was paid meanwhile ----
    s3 = sim.add_station_order("In 07 - Main Dining Room")
    s4 = sim.add_station_order("In 07 - Main Dining Room")
    asg = open_table("In 07")
    first_send(asg, [bru], "k-in07")
    sim.orders[s3]["paymentState"] = "PAID"
    o = first_send(asg, [bru], "k-in07", attach_to=s3)["order"]
    check("a bill paid meanwhile is not used", o["order_state"] == "FAILED" and o["order_message"] == "bills_changed" and not lines_of(s3))
    o = first_send(asg, [bru], "k-in07")["order"]
    check("sent again: the one bill still open takes the items", o["clover_order_id"] == s4 and len(lines_of(s4)) == 1)

    # ---- an unclear answer while adding: the retry never adds twice ----
    s5 = sim.add_station_order("In 04 - Main Dining Room")
    asg = open_table("In 04")
    sim.fail["line"] = "timeout_after"
    o = first_send(asg, [bru], "k-in04")["order"]
    check("unclear answer: the send waits to be checked", o["rounds"][-1]["state"] == "UNCERTAIN" and len(lines_of(s5)) == 1, o["rounds"])
    o = first_send(asg, [bru], "k-in04")["order"]
    check("Check and send again adopts the line, never a second one",
          o["rounds"][-1]["state"] == "CREATED" and len(lines_of(s5)) == 1, [o["rounds"], lines_of(s5)])
    j = add(asg, [bru], "k-in04")
    check("the same key from Add to order adds nothing more", j["ok"] and len(lines_of(s5)) == 1)

    # ---- a refusal before anything was written: the items stay on the tablet ----
    s6 = sim.add_station_order("In 08 - Main Dining Room")
    asg = open_table("In 08")
    sim.fail["line"] = "refuse"
    o = first_send(asg, [bru], "k-in08")["order"]
    check("refused: nothing on the bill, the send can be repeated", o["rounds"][-1]["state"] == "FAILED" and not lines_of(s6))
    o = add(asg, [bru], "k-in08")["order"]
    check("sent again: it goes on, once", o["rounds"][-1]["state"] == "CREATED" and len(lines_of(s6)) == 1)

    # ---- Clover cannot be read: nothing is sent ----
    asg = open_table("In 02")
    n_orders = len(sim.orders)
    sim.fail["list"] = "error"
    o = first_send(asg, [bru], "k-in02")["order"]
    check("Clover unreadable: no bill is made blind", o["order_state"] == "FAILED" and o["order_message"] == "bills_unread"
          and len(sim.orders) == n_orders)
    o = first_send(asg, [bru], "k-in02")["order"]
    check("next try works", o["order_state"] == "CREATED" and len(sim.orders) == n_orders + 1)

    # ---- the station typed a second bill AFTER the tablet: the tablet warns (Kitchen Board tickets) ----
    own = o["clover_order_id"]
    with SessionFactory() as s:
        s.execute(text("CREATE TABLE kitchen_tickets (location_id INTEGER, order_id VARCHAR(128), created_at DATETIME, "
                       "released_at DATETIME, payload JSON)"))
        later = datetime.now(timezone.utc) + timedelta(seconds=5)
        for tid_, title in ((own, "Table In 02 · Mario R. · 3 guests"), ("bar:DUP02-add1", "In 02 - Main Dining Room"),
                            ("OTHER01", "In 01 - Main Dining Room")):
            s.execute(text("INSERT INTO kitchen_tickets VALUES (:l, :o, :c, NULL, :p)"),
                      {"l": loc_id, "o": tid_, "c": later, "p": json.dumps({"title": title})})
        s.commit()
    k = ca.get(f"/restaurant/pos/api/assignments/{asg}/kitchen").json["kitchen"]
    check("a second bill for the same table is flagged on the tablet",
          k["other_bills"] == [{"id": "DUP02", "title": "In 02 - Main Dining Room"}], k.get("other_bills"))
    page = ca.get(f"/restaurant/pos/table/{asg}").data.decode()
    check("the warning text is on the page", "also has a bill typed on the Clover station" in page)

    # ---- small helpers ----
    check("station title read", service_rules.station_table("In17 - Main Dining Room") == "In17"
          and service_rules.station_table("Table In 05 · Anna F. · 2 guests") is None
          and service_rules.station_table("BAR · Lonnie") is None)
    check("ticket ids map to their order", service_rules.ticket_order_id("bar:X1-add2") == "X1"
          and service_rules.ticket_order_id("X2-part1") == "X2")
    with SessionFactory() as s:
        late = datetime(2026, 12, 18, 5, 30, tzinfo=timezone.utc)     # 00:30 in Mount Dora
        check("after midnight the day still started at 4 AM the evening before",
              service._day_start(s, loc_id, late) == datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc))
    import pos_routes
    keys = ("bills_unread", "bills_choose", "bills_changed", "bill_pick", "attached_to", "other_bills")
    check("English and Italian texts for every new message",
          all(pos_routes.TEXT[lang].get(k) for lang in ("en", "it") for k in keys))
    check("no em dash in the new texts", not any("\u2014" in pos_routes.TEXT[lang][k] for lang in ("en", "it") for k in keys))

    print(f"{len(passed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    code = main()
    try:
        os.remove(_DB)
    except OSError:
        pass
    sys.exit(code)
