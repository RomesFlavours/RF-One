#!/usr/bin/env python
"""HTTP checks for POS tap-your-name: one tablet signed in once, each server taps their name (no PIN).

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
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_name_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-name-test-secret"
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
from rfone_data_store import access_profiles as P  # noqa: E402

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
        tab = account_service.create_account(s, username="mdtablet", display_name="MD Tablet", password="TabletPass1!", status="ACTIVE")
        account_service.set_domain_access(s, account_id=tab.id, domain_code="POS", enabled=True, role_code=None)
        mer = m.Merchant(name="Rome's Flavours - MD", source_merchant_id=MD)
        s.add(mer)
        s.flush()
        loc = m.Location(merchant_id=mer.id, name="Rome's Flavours - MD", timezone="America/New_York")
        s.add(loc)
        s.flush()
        for label in ("In 01", "In 02", "In 03"):
            s.add(m.PhysicalTable(location_id=loc.id, table_number=label, name=label, area="Main Dining Room", active=True))
        company = P.CompanyContext(name="MD")
        area = m.OperationalArea(name="Front of House")
        s.add_all([company, area])
        s.flush()
        roles = {n: m.RestaurantRole(name=n) for n in ("Server", "Bartender", "Cook")}
        s.add_all(roles.values())
        s.flush()
        emp = {}
        for name, role, clover_id in (("Anna Friend", "Server", "EMPANNA"), ("Lonnie Dunston", "Bartender", "EMPLON"),
                                      ("Carl Cook", "Cook", "EMPCOOK"), ("Nora NoClover", "Server", None)):
            e = m.Employee(location_id=loc.id, display_name=name)
            s.add(e)
            s.flush()
            mm = P.CompanyMembership(employee_id=e.id, company_id=company.id)
            s.add(mm)
            s.flush()
            s.add(P.RoleProfileAssignment(membership_id=mm.id, role_id=roles[role].id, area_id=area.id))
            if clover_id:
                s.add(m.EmployeeCloverLink(employee_id=e.id, location_id=loc.id, merchant_id=MD,
                                           external_employee_id=clover_id, state="PRESENT"))
            emp[name] = e.id
        s.commit()
        tid = {t.name: t.id for t in s.scalars(select(m.PhysicalTable))}
        listed = service.pos_servers(s, MD)

    check("only servers/bartenders with a Mount Dora Clover login are listed",
          [x["name"] for x in listed] == ["Anna Friend", "Lonnie Dunston"], listed)

    tablet = web_app.app.test_client()
    login(tablet, "mdtablet", "TabletPass1!")
    page = tablet.get("/restaurant/pos").data.decode()
    csrf = csrf_of(page.encode())
    check("signed-in tablet asks who is taking the order", "Who&#39;s taking the order?" in page or "Who's taking the order?" in page)
    # The only passcode on the Tables page is the manager's, in its own dialog for freeing a table (18 Dec 2026).
    check("the names are buttons, no PIN field", 'data-server="%d"' % emp["Anna Friend"] in page
          and "password" not in page.split('id="free-modal"')[0].lower())
    check("a cook is not offered", "Carl Cook" not in page)

    def tap(employee_id):
        return tablet.post("/restaurant/pos/api/server", data={"csrf_token": csrf, "employee_id": str(employee_id)})

    def assign(label, guests=2):
        return tablet.post(f"/restaurant/pos/api/tables/{tid[label]}/assign", data={"csrf_token": csrf, "guests": str(guests)})

    def send(asg, key):
        lines = [{"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}]
        return tablet.post(f"/restaurant/pos/api/assignments/{asg}/submit",
                           data={"csrf_token": csrf, "payload": json.dumps(lines), "submission_key": key})

    sim = clover_pos.client_for(MD, database_url=os.environ["RFONE_DATABASE_URL"])

    r = assign("In 01")
    check("no name tapped: a table cannot be opened", r.status_code == 409 and r.json["error"] == "no_server", r.data)
    r = tap(emp["Carl Cook"])
    check("a name not on the list is refused", r.status_code == 400)
    r = tablet.post("/restaurant/pos/api/server", data={"csrf_token": "bad", "employee_id": str(emp["Anna Friend"])})
    check("tapping a name needs the CSRF token", r.status_code == 400)

    r = tap(emp["Anna Friend"])
    check("Anna taps her name", r.status_code == 200 and r.json["current"] == emp["Anna Friend"], r.data)
    page = tablet.get("/restaurant/pos").data.decode()
    check("Anna's name is shown with Not you? Change", "Anna Friend" in page and 'id="not-you"' in page and 'id="who-root"' not in page)
    r = assign("In 01")
    a1 = r.json.get("assignment_id")
    check("Anna opens In 01", r.status_code == 200 and a1, r.data)
    o = send(a1, "anna-1").json["order"]
    co = sim.orders.get(o.get("clover_order_id"), {})
    check("Anna's order goes into Clover under Anna", o["order_state"] == "CREATED" and o["employee_state"] == "SET"
          and co.get("employee") == {"id": "EMPANNA"}, o)
    check("the Clover ticket title names Anna", "Anna F." in (co.get("title") or ""), co.get("title"))
    with SessionFactory() as s:
        a = s.get(PosTableAssignment, a1)
        check("the table service records Anna as its server", service.assignment_server(s, a) == emp["Anna Friend"])

    r = tap(emp["Lonnie Dunston"])
    check("Lonnie takes the tablet", r.status_code == 200)
    tables = {t["label"]: t for t in tablet.get("/restaurant/pos/api/tables").json["tables"]}
    check("for Lonnie, In 01 shows as Anna's", tables["In 01"]["state"] == "other" and tables["In 01"]["holder"] == "Anna F.", tables["In 01"])
    r = assign("In 01")
    check("Lonnie cannot take Anna's table", r.status_code == 409 and r.json["holder"] == "Anna F.")
    r = tablet.get(f"/restaurant/pos/api/assignments/{a1}/order")
    check("Lonnie cannot open Anna's order", r.status_code == 403)
    a2 = assign("In 02").json["assignment_id"]
    o = send(a2, "lon-1").json["order"]
    check("Lonnie's order goes into Clover under Lonnie", sim.orders[o["clover_order_id"]].get("employee") == {"id": "EMPLON"})

    r = tablet.post("/restaurant/pos/api/server", data={"csrf_token": csrf, "employee_id": ""})
    check("Not you? clears the name", r.status_code == 200 and r.json["current"] is None)
    r = tablet.get(f"/restaurant/pos/table/{a1}")
    check("with no name, a table page sends back to the name list", r.status_code == 302 and r.headers["Location"].endswith("/restaurant/pos"))
    r = tablet.post(f"/restaurant/pos/api/assignments/{a1}/close", data={"csrf_token": csrf})
    check("with no name, actions on a server's table ask for the name", r.status_code == 409 and r.json["error"] == "no_server", r.data)

    tap(emp["Anna Friend"])
    check("Anna is back on her table", tablet.get(f"/restaurant/pos/table/{a1}").status_code == 200)
    with tablet.session_transaction() as sess:
        sess["pos_server_at"] = sess["pos_server_at"] - 31 * 60
    page = tablet.get("/restaurant/pos").data.decode()
    check("after 30 minutes without use the name is asked again", 'id="who-root"' in page and 'id="not-you"' not in page)

    # The printer chosen for the tablets (Mount Dora, 16 Dec 2026), with Clover's default as the fallback.
    from rfone_data_store.pos import clover_pos as cp
    sent = []

    class Http(cp.HttpCloverPos):
        refuse = False

        def _request(self, method, path, body=None):
            sent.append(body)
            return cp.CallResult(not (self.refuse and "deviceRef" in body), 200, {"id": "E"})

    h = Http("md1", "t")
    h.print_order("O")
    check("no device chosen: Clover's default printer", sent == [{"orderRef": {"id": "O"}}])
    os.environ["RFONE_POS_PRINT_DEVICE_MD1"] = "D"
    sent.clear()
    h.print_order("O")
    check("device chosen: the print names it", sent == [{"orderRef": {"id": "O"}, "deviceRef": {"id": "D"}}])
    h.refuse = True
    sent.clear()
    check("device refused: it prints on the default", h.print_order("O").ok and sent[-1] == {"orderRef": {"id": "O"}} and len(sent) == 2)
    os.environ.pop("RFONE_POS_PRINT_DEVICE_MD1")

    print(f"{len(passed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    code = main()
    try:
        os.remove(_DB)
    except OSError:
        pass
    sys.exit(code)
