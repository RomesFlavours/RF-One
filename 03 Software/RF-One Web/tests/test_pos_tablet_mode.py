#!/usr/bin/env python
"""HTTP checks for the server tablet with no RF-One sign-in (POS_SERVER_TABLET_001, Shelbi 15 Dec 2026): an
administrator sets a tablet up once; then servers choose the restaurant and tap their name, the Kitchen Call look.

Throwaway SQLite database, Flask test client, Clover SIMULATED (never contacted). `main()` returns an exit
code, like the other tests of this app."""
from __future__ import annotations

import json
import shutil
import subprocess
import os
import re
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
sys.path.insert(0, APP_DIR)
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_tablet_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-tablet-test-secret"
os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
os.environ.pop("RFONE_UI_LANGUAGE", None)
sys.path.insert(0, os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store")))

from sqlalchemy import create_engine as _ce  # noqa: E402
from rfone_data_store import models as _m, people_registry as _pr  # noqa: E402,F401
from rfone_data_store.pos import models as _pm  # noqa: E402,F401
import rfone_data_store.kitchen, rfone_data_store.kitchen_configuration  # noqa: E402,F401

import app as web_app  # noqa: E402
import auth  # noqa: E402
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
        adm = account_service.create_account(s, username="boss", display_name="Boss", password="BossPass1!", status="ACTIVE", is_admin=True)
        account_service.set_domain_access(s, account_id=adm.id, domain_code="POS", enabled=True, role_code=None)
        mgr = account_service.create_account(s, username="mgr", display_name="Manager", password="MgrPass1!", status="ACTIVE")
        account_service.set_domain_access(s, account_id=mgr.id, domain_code="POS", enabled=True, role_code=None)
        mer = m.Merchant(name="Rome's Flavours - MD", source_merchant_id=MD)
        s.add(mer)
        s.flush()
        loc = m.Location(merchant_id=mer.id, name="Rome's Flavours - MD", timezone="America/New_York")
        s.add(loc)
        s.flush()
        for label in ("In 01", "In 02"):
            s.add(m.PhysicalTable(location_id=loc.id, table_number=label, name=label, area="Main Dining Room", active=True))
        company = P.CompanyContext(name="MD")
        area = m.OperationalArea(name="Front of House")
        s.add_all([company, area])
        s.flush()
        server_role = m.RestaurantRole(name="Server")
        s.add(server_role)
        s.flush()
        e = m.Employee(location_id=loc.id, display_name="Anna Friend")
        s.add(e)
        s.flush()
        mm = P.CompanyMembership(employee_id=e.id, company_id=company.id)
        s.add(mm)
        s.flush()
        s.add(P.RoleProfileAssignment(membership_id=mm.id, role_id=server_role.id, area_id=area.id))
        s.add(m.EmployeeCloverLink(employee_id=e.id, location_id=loc.id, merchant_id=MD, external_employee_id="EMPANNA", state="PRESENT"))
        anna = e.id
        s.commit()

    # --- set up: administrators only ---
    manager = web_app.app.test_client()
    login(manager, "mgr", "MgrPass1!")
    check("a non-administrator cannot set up a tablet", manager.get("/restaurant/pos/tablet-setup").status_code == 403)

    tablet = web_app.app.test_client()
    login(tablet, "boss", "BossPass1!")
    page = tablet.get("/restaurant/pos").data.decode()
    check("a normal signed-in POS page is unchanged (no Kitchen Call look)", 'class="pos-top"' in page and "kc-look" not in page)
    r = tablet.get("/restaurant/pos/tablet-setup")
    setup = r.data.decode()
    check("an administrator sees Set up this tablet", r.status_code == 200 and "Make this a server tablet" in setup)
    check("Winter Park is shown as not on tablets yet", "Winter Park: not on tablets yet" in setup)
    r = tablet.post("/restaurant/pos/tablet-setup", data={"csrf_token": "bad"})
    check("setting up needs the CSRF token", r.status_code == 400)
    with SessionFactory() as s:
        check("nothing was created by the refused setup", account_service.get_account_by_username(s, "pos-tablet-md") is None)
    r = tablet.post("/restaurant/pos/tablet-setup", data={"csrf_token": csrf_of(setup.encode())})
    check("setup sends the tablet to the POS", r.status_code == 302 and r.headers["Location"].endswith("/restaurant/pos"), r.status_code)
    with SessionFactory() as s:
        ta = account_service.get_account_by_username(s, "pos-tablet-md")
        check("the tablet account exists, active and not an administrator", ta is not None and ta.status == "ACTIVE" and not ta.is_admin)
        access = s.scalars(select(m.RFOneAccountDomainAccess).where(m.RFOneAccountDomainAccess.account_id == ta.id)).all()
        check("the tablet account may use the POS only", [(a.domain_code, a.enabled) for a in access] == [("POS", True)], access)
        tablet_id = ta.id
    with tablet.session_transaction() as sess:
        check("the tablet is signed in as the tablet account, not the administrator", sess.get(auth.SESSION_ACCOUNT_KEY) == tablet_id and sess.get("pos_tablet"), dict(sess))
        check("the tablet's session lasts (permanent cookie)", sess.permanent)
    check("the session cookie lasts a year", web_app.app.permanent_session_lifetime.days == 365)

    # --- the tablet: Kitchen Call look, restaurant then name ---
    page = tablet.get("/restaurant/pos").data.decode()
    csrf = csrf_of(page.encode())
    check("the tablet shows the Kitchen Call look", 'class="kc-look"' in page and "Kitchen Call" in page)
    check("first the restaurant, then the name", 'id="kc-step-place"' in page and 'id="kc-step-name"' in page and 'id="kc-place-md"' in page)
    check("the servers are offered as big name cards", 'data-server="%d"' % anna in page and "Anna Friend" in page)
    check("no RF-One breadcrumb on the tablet", 'class="pos-crumbs"' not in page)
    # The only passcode on the Tables page is the manager's, in its own dialog for freeing a table (18 Dec 2026).
    check("no PIN asked yet (waiting on Pino)", "password" not in page.split('id="free-modal"')[0].lower())
    check("the tablet cannot set up tablets or change the rules", tablet.get("/restaurant/pos/tablet-setup").status_code == 403
          and tablet.get("/restaurant/pos/rules").status_code == 403)

    r = tablet.post("/restaurant/pos/api/server", data={"csrf_token": csrf, "employee_id": str(anna)})
    check("Anna taps her name", r.status_code == 200 and r.json["current"] == anna, r.data)
    page = tablet.get("/restaurant/pos").data.decode()
    check("then the floor plan under the Ready strip with her name", 'id="kc-ready"' in page and "Anna Friend" in page
          and '<span class="kc-state">Ready</span>' in page and 'id="tables-root"' in page and 'id="who-root"' not in page)
    check("Test beep, Change name and Off shift are there, in one row", all(x in page for x in ('id="kc-test"', 'id="not-you"', 'id="kc-off"', '>Test beep<', '>Off shift<')))
    check("the name and Ready share one centred line, no second logo", 'class="kc-line1"' in page and 'class="kc-ring"' not in page)
    check("the tables size to the screen", "function fitTiles" in page and "--tw" in page)
    check("the plan is centred and tiles keep off the edge", "const dx =" in page and "clamp(calc(var(--tw,96px) / 2 + 8px)" in page)
    check("the screen is kept on", "wakeLock" in page)
    with tablet.session_transaction() as sess:
        sess["pos_server_at"] = sess["pos_server_at"] - 3 * 60 * 60
    check("her name stays for the shift (3 hours idle)", 'id="kc-ready"' in tablet.get("/restaurant/pos").data.decode())
    with tablet.session_transaction() as sess:
        sess["pos_server_at"] = sess["pos_server_at"] - 15 * 60 * 60
    check("and is asked again the next day", 'id="who-root"' in tablet.get("/restaurant/pos").data.decode())

    tablet.post("/restaurant/pos/api/server", data={"csrf_token": csrf, "employee_id": str(anna)})
    a1 = tablet.post("/restaurant/pos/api/tables/%d/assign" % _table_id("In 01"), data={"csrf_token": csrf, "guests": "2"}).json["assignment_id"]
    lines = [{"item_id": "ITBRU", "modifier_ids": [], "note": "", "pivot": 1}]
    o = tablet.post(f"/restaurant/pos/api/assignments/{a1}/submit", data={"csrf_token": csrf, "payload": json.dumps(lines), "submission_key": "tab-1"}).json["order"]
    check("an order from the tablet goes into Clover under Anna", o["order_state"] == "CREATED" and o["employee_state"] == "SET", o)
    order_page = tablet.get(f"/restaurant/pos/table/{a1}").data.decode()
    check("after a good send the order page goes back to the tables", "function sentOk" in order_page and "backToTables()" in order_page)
    check("the order page keeps the screen on too", "wakeLock" in order_page)

    r = tablet.post("/restaurant/pos/api/server", data={"csrf_token": csrf, "employee_id": ""})
    check("Off shift forgets the name", r.status_code == 200 and r.json["current"] is None)

    # a second tablet reuses the same tablet account
    t2 = web_app.app.test_client()
    login(t2, "boss", "BossPass1!")
    s2 = t2.get("/restaurant/pos/tablet-setup").data
    t2.post("/restaurant/pos/tablet-setup", data={"csrf_token": csrf_of(s2)})
    with SessionFactory() as s:
        n = len(s.scalars(select(m.RFOneAccount).where(m.RFOneAccount.username == "pos-tablet-md")).all())
    check("a second tablet uses the same tablet account", n == 1)

    # --- manager passcode (Shelbi, 15 Dec): a signed-out tablet goes back in service without an administrator ---
    out = web_app.app.test_client()
    r = out.get("/restaurant/pos")
    check("a signed-out tablet is sent to sign in", r.status_code in (302, 303) and "/login" in r.headers["Location"], r.status_code)
    lp = out.get(r.headers["Location"]).data.decode()
    check("the sign-in page offers the manager passcode for a tablet", 'id="tablet-passcode-link"' in lp)
    check("an ordinary sign-in page does not", 'id="tablet-passcode-link"' not in out.get("/login").data.decode())
    pc = out.get("/restaurant/pos/tablet")
    check("the manager passcode screen opens without any sign-in", pc.status_code == 200 and "Manager passcode" in pc.data.decode())
    r = out.post("/restaurant/pos/tablet", data={"csrf_token": csrf_of(pc.data), "passcode": "123456"})
    check("before a passcode is set, the screen says so", r.status_code == 400 and "No tablet passcode has been set yet" in r.data.decode())
    r = login(out, "pos-tablet-md", "123456")
    check("the tablet account cannot be signed into with the normal sign-in before a passcode exists", r.status_code == 401)
    r = manager.post("/restaurant/pos/tablet-setup", data={"csrf_token": csrf_of(manager.get("/restaurant/pos").data), "action": "passcode", "passcode": "246810", "passcode_again": "246810"})
    check("a non-administrator cannot set the passcode", r.status_code in (400, 403))
    adm = web_app.app.test_client()
    login(adm, "boss", "BossPass1!")
    ap = adm.get("/restaurant/pos/tablet-setup").data
    check("the setup page says no passcode is set yet", "No passcode is set yet." in ap.decode())
    r = adm.post("/restaurant/pos/tablet-setup", data={"csrf_token": csrf_of(ap), "action": "passcode", "passcode": "12345", "passcode_again": "12345"})
    check("a passcode shorter than 6 is refused", r.status_code == 400 and "at least 6" in r.data.decode())
    r = adm.post("/restaurant/pos/tablet-setup", data={"csrf_token": csrf_of(ap), "action": "passcode", "passcode": "246810", "passcode_again": "246811"})
    check("two different passcodes are refused", r.status_code == 400 and "not the same" in r.data.decode())
    with SessionFactory() as s:
        ver_before = account_service.get_account_by_username(s, "pos-tablet-md").session_version
    r = adm.post("/restaurant/pos/tablet-setup", data={"csrf_token": csrf_of(ap), "action": "passcode", "passcode": "246810", "passcode_again": "246810"})
    body = r.data.decode()
    check("the administrator sets the passcode", r.status_code == 200 and "Saved." in body and "A passcode is set." in body)
    check("the administrator stays signed in as themselves", 'Make this a server tablet' in adm.get("/restaurant/pos/tablet-setup").data.decode())
    with SessionFactory() as s:
        ta = account_service.get_account_by_username(s, "pos-tablet-md")
        check("the passcode is stored only as a hash", "246810" not in ta.password_hash)
        check("setting the passcode does not sign out the tablets in service", ta.session_version == ver_before)
    check("a tablet already in service stays in", 'id="who-root"' in tablet.get("/restaurant/pos").data.decode())
    r = out.post("/restaurant/pos/tablet", data={"csrf_token": "bad", "passcode": "246810"})
    check("the passcode screen needs the CSRF token", r.status_code == 400)
    r = out.post("/restaurant/pos/tablet", data={"csrf_token": csrf_of(pc.data), "passcode": "999999"})
    check("a wrong passcode is refused", r.status_code == 401 and "not right" in r.data.decode())
    r = out.post("/restaurant/pos/tablet", data={"csrf_token": csrf_of(pc.data), "passcode": "246810"})
    check("the right passcode puts the tablet back in service", r.status_code == 302 and r.headers["Location"].endswith("/restaurant/pos"))
    with out.session_transaction() as sess:
        check("it is signed in as the tablet account, for a year", sess.get(auth.SESSION_ACCOUNT_KEY) == tablet_id and sess.get("pos_tablet") and sess.permanent)
    page = out.get("/restaurant/pos").data.decode()
    check("and shows the restaurant and name cards", 'id="kc-step-name"' in page and "Anna Friend" in page)
    check("the passcode never gives administrator pages", out.get("/restaurant/pos/tablet-setup").status_code == 403)
    lock = web_app.app.test_client()
    pl = lock.get("/restaurant/pos/tablet").data
    codes = [lock.post("/restaurant/pos/tablet", data={"csrf_token": csrf_of(pl), "passcode": "000000"}, environ_base={"REMOTE_ADDR": "10.9.9.9"}).status_code for _ in range(5)]
    r = lock.post("/restaurant/pos/tablet", data={"csrf_token": csrf_of(pl), "passcode": "246810"}, environ_base={"REMOTE_ADDR": "10.9.9.9"})
    check("after 5 wrong tries the device waits 15 minutes, even with the right passcode", codes == [401] * 5 and r.status_code == 429, (codes, r.status_code))

    # --- short address (Shelbi, 15 Dec) ---
    sa = web_app.app.test_client()
    for path in ("/tablet", "/Tablet", "/TABLET", "/tablet/", "/Restaurant/pos/tablet", "/restaurant/POS/Tablet/"):
        r = sa.get(path)
        check(f"{path} opens the passcode screen", r.status_code == 302 and r.headers["Location"].endswith("/restaurant/pos/tablet"), (path, r.status_code))
    check("the long address itself still opens directly", sa.get("/restaurant/pos/tablet").status_code == 200)
    check("other pages are not affected", sa.get("/tablets").status_code == 404)

    # --- home-screen icon (Shelbi, 15 Dec) ---
    ic = web_app.app.test_client()
    r = ic.get("/restaurant/pos/manifest.webmanifest")
    man = json.loads(r.data) if r.status_code == 200 else {}
    check("the tablet icon manifest opens without sign-in", r.status_code == 200 and "manifest" in r.headers.get("Content-Type", ""))
    check("the home-screen name is Kitchen Call", man.get("short_name") == "Kitchen Call")
    check("it opens the tables", man.get("start_url") == "/restaurant/pos")
    check("every icon in the manifest exists", all(ic.get(i["src"]).status_code == 200 for i in man.get("icons", [])) and len(man.get("icons", [])) == 3)
    pp = ic.get("/restaurant/pos/tablet").data.decode()
    check("the passcode screen points Android and iPad at the icon", 'rel="manifest"' in pp and 'apple-touch-icon' in pp)
    check("the tablet's tables page does too", 'rel="manifest"' in out.get("/restaurant/pos").data.decode())

    # --- the ring shows the table big (the label parser, run in Node) ---
    node = shutil.which("node")
    tpl = open(os.path.join(APP_DIR, "templates", "_pos_kitchen_call.html"), encoding="utf-8").read()
    fn = re.search(r"(function where\(label\) \{.*?\n  \})", tpl, re.S)
    check("the ring has a table reader", fn is not None)
    if node and fn:
        cases = {"Table In12 · Dunston L. · 2 guests": ["In12", False], "In 06 - Main Dining Room": ["In 06", False],
                 "DRINKS · Table In12 · Dunston L. · 2 guests": ["In12", True], "BAR · Lonnie": ["BAR", False], "": ["", False]}
        js = fn.group(1) + "\nconst c=" + json.dumps(cases) + ";const out={};for(const k in c){const w=where(k);out[k]=[w.table,w.isDrinks];}console.log(JSON.stringify(out));"
        fd, js_path = tempfile.mkstemp(suffix=".js")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(js)
        try:
            got = json.loads(subprocess.run([node, js_path], capture_output=True, encoding="utf-8", timeout=30).stdout)
        finally:
            os.remove(js_path)
        check("the ring shows the right table for every kind of ticket", got == cases, got)
    else:
        print("note: Node not found, the table reader was not run")

    print(f"{len(passed)} passed, {len(failed)} failed")
    return 1 if failed else 0


def _table_id(label):
    with SessionFactory() as s:
        return s.scalar(select(m.PhysicalTable.id).where(m.PhysicalTable.name == label))


if __name__ == "__main__":
    code = main()
    try:
        os.remove(_DB)
    except OSError:
        pass
    sys.exit(code)
