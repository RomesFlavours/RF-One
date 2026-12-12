#!/usr/bin/env python
"""POS tablet <-> Kitchen Call: the tablet rings when the pass calls the server whose name is tapped.

Runs Kitchen Call on 127.0.0.1 next to the website: the real Kitchen Call app when RFONE_TEST_KITCHEN_CALL_APP
points at its app.py, else a small stand-in that answers the same two addresses the same way. Throwaway SQLite
database, Clover SIMULATED (never contacted)."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
sys.path.insert(0, APP_DIR)
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_kc_test_")
os.close(_FD)
os.remove(_DB)
POS_KEY, BOARD_KEY = secrets.token_urlsafe(40), secrets.token_urlsafe(40)
os.environ.update(RFONE_DATABASE_URL=f"sqlite:///{_DB.replace(os.sep, '/')}", RFONE_WEB_TEST_SECRET_KEY="pos-kc-test-secret",
                  RFONE_POS_CLOVER_MODE="simulated")
os.environ.pop("RFONE_UI_LANGUAGE", None)
sys.path.insert(0, os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store")))

# ---- Kitchen Call on 127.0.0.1 ----
from werkzeug.serving import make_server  # noqa: E402

KC_PATH = os.environ.get("RFONE_TEST_KITCHEN_CALL_APP", "")
if KC_PATH:
    os.environ.update(RFONE_TRAINER_ACCESS_CODE=secrets.token_urlsafe(16), RFONE_BOARD_LINK_TOKEN=BOARD_KEY,
                      RFONE_POS_LINK_TOKEN=POS_KEY, RFONE_KITCHEN_BUCKET="", RFONE_KITCHEN_HTTPS="0")
    spec = importlib.util.spec_from_file_location("kitchen_call_app", KC_PATH)
    kc_mod = importlib.util.module_from_spec(spec)
    sys.modules["kitchen_call_app"] = kc_mod
    spec.loader.exec_module(kc_mod)
    kc_app = kc_mod.app
else:   # stand-in: the same two addresses, the same key rule, one call at a time
    from flask import Flask, jsonify, request
    kc_app = Flask("kc_standin")
    _calls: dict = {}

    @kc_app.before_request
    def _key():
        tok = request.headers.get("X-POS-Token") or request.headers.get("X-Board-Token")
        if tok not in (POS_KEY, BOARD_KEY):
            return jsonify(error="key"), 401

    @kc_app.post("/api/server/poll")
    def _poll():
        d = request.get_json(); c = _calls.get(d["name"].lower())
        return jsonify(call=None if not c or c.get("answered_by") else {"id": c["id"], "since": 0, "label": c["label"]})

    @kc_app.post("/api/server/answer")
    def _answer():
        d = request.get_json(); c = _calls.get(d["name"].lower())
        if c and c["id"] == d["id"]:
            c["answered_by"] = d["name"]
        return jsonify(ok=True)

    @kc_app.post("/api/board/call")
    def _call():
        d = request.get_json(); cid = secrets.token_hex(4)
        for n in d["names"]:
            _calls[n.lower()] = {"id": cid, "ref": d["ref"], "label": d["label"]}
        return jsonify(ref=d["ref"], reached=d["names"], missing=[])

    @kc_app.post("/api/board/status")
    def _status():
        refs = request.get_json()["refs"]
        return jsonify(answered={c["ref"]: {"by": c["answered_by"]} for c in _calls.values() if c["ref"] in refs and c.get("answered_by")})

_srv = make_server("127.0.0.1", 0, kc_app, threaded=True)
KC_URL = f"http://127.0.0.1:{_srv.server_port}"
threading.Thread(target=_srv.serve_forever, daemon=True).start()
os.environ.update(KITCHEN_CALL_URL=KC_URL, KITCHEN_CALL_POS_TOKEN=POS_KEY)


def board(path, body):
    """What the Kitchen Board sends, with its own key."""
    req = urllib.request.Request(KC_URL + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Board-Token": BOARD_KEY})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


from sqlalchemy import create_engine as _ce  # noqa: E402
from rfone_data_store import models as _m, people_registry as _pr  # noqa: E402,F401
from rfone_data_store.pos import models as _pm  # noqa: E402,F401
import app as web_app  # noqa: E402
_eng = _ce(os.environ["RFONE_DATABASE_URL"])
_m.Base.metadata.create_all(_eng)
_eng.dispose()
from db import SessionFactory  # noqa: E402
from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import rfone_account_service as account_service  # noqa: E402
from rfone_data_store.pos import service  # noqa: E402
from rfone_data_store import access_profiles as P  # noqa: E402

MD = service.MOUNT_DORA_MERCHANT_ID
CSRF_RE = re.compile(r'id="csrf" value="([^"]+)"|name="csrf_token" value="([^"]+)"')


def csrf_of(html: bytes) -> str:
    mt = CSRF_RE.search(html.decode("utf-8"))
    return mt.group(1) or mt.group(2)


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
        s.add(m.PhysicalTable(location_id=loc.id, table_number="In 06", name="In 06", area="Main Dining Room", active=True))
        company, area, role = P.CompanyContext(name="MD"), m.OperationalArea(name="FOH"), m.RestaurantRole(name="Server")
        s.add_all([company, area, role])
        s.flush()
        emp = {}
        # Registry name vs the name Clover puts on orders: the board calls the Clover one.
        for name, clover_id, clover_name in (("Anna Friend", "EMPANNA", "Anna F"), ("Brandon Rose", "EMPBR", "Brandon")):
            e = m.Employee(location_id=loc.id, display_name=name)
            s.add(e)
            s.flush()
            mm = P.CompanyMembership(employee_id=e.id, company_id=company.id)
            s.add(mm)
            s.flush()
            s.add(P.RoleProfileAssignment(membership_id=mm.id, role_id=role.id, area_id=area.id))
            s.add(m.EmployeeCloverLink(employee_id=e.id, location_id=loc.id, merchant_id=MD, external_employee_id=clover_id,
                                       state="PRESENT", snapshot={"id": clover_id, "name": clover_name}))
            emp[name] = e.id
        s.commit()
        check("the Clover name of a server comes from their Clover login", service.clover_name(s, emp["Anna Friend"], MD) == "Anna F")

    tablet = web_app.app.test_client()
    csrf = csrf_of(tablet.get("/login").data)
    tablet.post("/login", data={"username": "mdtablet", "password": "TabletPass1!", "csrf_token": csrf})
    page = tablet.get("/restaurant/pos").data.decode()
    csrf = csrf_of(page.encode())
    check("the tables page carries the kitchen call alert", 'id="kc"' in page and "/restaurant/pos/api/kitchen-call" in page)

    r = tablet.get("/restaurant/pos/api/kitchen-call").get_json()
    check("no name tapped: the tablet does not ask Kitchen Call", r["on"] is False and r["call"] is None, r)

    tablet.post("/restaurant/pos/api/server", data={"csrf_token": csrf, "employee_id": str(emp["Anna Friend"])})
    r = tablet.get("/restaurant/pos/api/kitchen-call").get_json()
    check("name tapped: Kitchen Call is reached, nothing waiting", r["on"] and r["reached"] and r["call"] is None, r)

    out = board("/api/board/call", {"ref": "t1-1", "location_id": 2, "label": "In 06", "names": ["Anna F"]})
    check("the board's call reaches the tablet's server", "Anna F" in out.get("reached", []), out)
    r = tablet.get("/restaurant/pos/api/kitchen-call").get_json()
    call = r.get("call") or {}
    check("the tablet rings, with the table", call.get("label") == "In 06" and call.get("id"), r)

    other = board("/api/board/call", {"ref": "t2-1", "location_id": 2, "label": "In 02", "names": ["Brandon"]})
    r2 = tablet.get("/restaurant/pos/api/kitchen-call").get_json()
    check("a call for another server does not ring this tablet", (r2.get("call") or {}).get("label") == "In 06", (other, r2))

    a = tablet.post("/restaurant/pos/api/kitchen-call/answer", data={"csrf_token": "bad", "id": call.get("id", "")})
    check("Coming needs the page's form key", a.status_code in (400, 403), a.status_code)
    a = tablet.post("/restaurant/pos/api/kitchen-call/answer", data={"csrf_token": csrf, "id": call.get("id", "")})
    check("Coming is sent", a.status_code == 200 and a.get_json()["ok"], a.data)
    st = board("/api/board/status", {"refs": ["t1-1"]})
    check("the pass sees who is coming", (st.get("answered", {}).get("t1-1") or {}).get("by") == "Anna F", st)
    r = tablet.get("/restaurant/pos/api/kitchen-call").get_json()
    check("after Coming the tablet stops ringing", r["call"] is None, r)

    os.environ["KITCHEN_CALL_POS_TOKEN"] = "wrong-" + "x" * 40
    r = tablet.get("/restaurant/pos/api/kitchen-call").get_json()
    check("a wrong machine key is refused by Kitchen Call (the tablet just shows nothing)", r["on"] and r["reached"] is False and r["call"] is None, r)
    os.environ["KITCHEN_CALL_POS_TOKEN"] = ""
    r = tablet.get("/restaurant/pos/api/kitchen-call").get_json()
    check("Kitchen Call not set up: off, no error", r["on"] is False, r)
    os.environ["KITCHEN_CALL_POS_TOKEN"] = POS_KEY

    tablet.post("/restaurant/pos/api/server", data={"csrf_token": csrf, "employee_id": ""})
    r = tablet.get("/restaurant/pos/api/kitchen-call").get_json()
    check("after 'Not you? Change' the tablet stops asking for the old name", r["on"] is False, r)
    order = web_app.app.test_client()
    check("signed out: the address is closed", order.get("/restaurant/pos/api/kitchen-call").status_code in (302, 401, 403))

    print(f"{len(passed)} passed, {len(failed)} failed" + ("  (real Kitchen Call)" if KC_PATH else "  (Kitchen Call stand-in)"))
    _srv.shutdown()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
