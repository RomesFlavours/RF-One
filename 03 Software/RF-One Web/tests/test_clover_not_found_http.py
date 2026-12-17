#!/usr/bin/env python
"""Registry -> Clover «Roles on Clover»: a linked Clover employee that Clover answers 404 for is a link to
verify ("Scheda Clover non trovata in questa sede"), in the preview and in «Apply to Clover»; that person is
skipped and the others go on. A rate limit, a network error and another HTTP error stay distinct failures.

Standalone script, throwaway SQLite database and the simulated Clover file only: never AWS, never Clover.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
_DATA_STORE_DIR = os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store"))
for path in (APP_DIR, _DATA_STORE_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

_TMP = tempfile.mkdtemp(prefix="rfoneweb_clover_404_test_")
_DB = os.path.join(_TMP, "db.sqlite").replace(os.sep, "/")
_SIM = os.path.join(_TMP, "clover.json")
os.environ.update(RFONE_DATABASE_URL=f"sqlite:///{_DB}", RFONE_WEB_TEST_SECRET_KEY="clover-404-test",
                  RFONE_CLOVER_EMPLOYEE_CREATE="simulated", RFONE_CLOVER_SIMULATOR_FILE=_SIM, RFONE_UI_LANGUAGE="it")

# The full Alembic chain of the live tree does not run on SQLite (pre-existing: k9g120261112 alters
# constraints), so the schema is created from the models, as in tests/test_pos_http.py.
from sqlalchemy import create_engine as _ce  # noqa: E402
from rfone_data_store import models as _m, people_registry as _pr  # noqa: E402,F401
import app as web_app  # noqa: E402  (imports every module that declares tables)
_eng = _ce(os.environ["RFONE_DATABASE_URL"])
_m.Base.metadata.create_all(_eng)
_eng.dispose()
from db import SessionFactory  # noqa: E402
from rfone_data_store import models as m, access_profiles as p, clover_role_sync as sync  # noqa: E402
from rfone_data_store.technical.connectors.clover import employee_writer as clover  # noqa: E402

MID = "MWPTEST000001"
NOT_FOUND_IT = "Scheda Clover non trovata in questa sede"
PEOPLE = {  # name: (Clover employee id, Clover roles)
    "Ann Same": ("E_ANN", ["R1"]),            # unchanged
    "Bob Moves": ("E_BOB", ["R2", "RA"]),     # Host -> Server, but native Admin is protected
    "Gaby Gone": ("E_GABY", None),            # not on Clover: 404
    "Rita Rate": ("E_RITA", ["R1"]),          # 429 after retries
    "Nina Net": ("E_NINA", ["R1"]),           # network error after retries
    "Uma Down": ("E_UMA", ["R1"]),            # 503 after retries
}


def setup():
    clover_file = {"merchants": {MID: {
        "roles": [{"id": "R1", "name": "Server"}, {"id": "R2", "name": "Host"}, {"id": "RA", "name": "Admin"}, {"id": "RT", "name": "Trainee"}],
        "employees": {eid: {"name": n, "roles": roles} for n, (eid, roles) in PEOPLE.items() if roles is not None},
        "read_faults": {"E_RITA": "rate_limited", "E_NINA": "network", "E_UMA": "unavailable"}}}, "faults": []}
    with open(_SIM, "w", encoding="utf-8") as f:
        json.dump(clover_file, f)
    with SessionFactory() as db:
        le = m.LegalEntity(legal_name="WP Test LLC", status="ACTIVE"); db.add(le); db.flush()
        restaurant = m.Restaurant(name="Rome's Flavours - WP test", legal_entity_id=le.id)
        merchant = m.Merchant(name="WP test", source_merchant_id=MID)
        db.add_all([restaurant, merchant]); db.flush()
        location = m.Location(merchant_id=merchant.id, name="WP test"); db.add(location); db.flush()
        db.add(m.RestaurantLocation(restaurant_id=restaurant.id, location_id=location.id, is_primary=True))
        company = p.CompanyContext(name="WP test", kind="COMPANY", legal_entity_id=le.id); db.add(company); db.flush()
        area = p.save_area(db, name="Front")
        role = p.save_role(db, name="Server", area_ids=[area.id])
        # Host really is a Registry-managed operational role, unlike Admin.
        p.save_role(db, name="Host", area_ids=[area.id])
        p.save_role(db, name="Trainee", area_ids=[area.id])
        for name, (eid, _) in PEOPLE.items():
            card = m.Employee(display_name=name); db.add(card); db.flush()
            member = p.membership(db, f"employee:{card.id}", company.id)
            p.assign_role(db, membership_id=member.id, role_id=role.id, area_id=area.id)
            db.add(m.EmployeeCloverLink(employee_id=card.id, location_id=location.id, merchant_id=MID,
                                        external_employee_id=eid, state="PRESENT"))
        admin = m.RFOneAccount(username="admin-404", display_name="Admin", password_hash="!", status="ACTIVE",
                               is_admin=True, is_owner=True, session_version=1)
        db.add(admin); db.commit()
        return restaurant.id, admin.id


def section(html, section_id):
    match = re.search(rf'<section class="profile-card" id="{section_id}">(.*?)</section>', html, re.S)
    return match.group(1) if match else ""


def moving_row(html, name):
    match = re.search(rf'<tr data-person="{re.escape(name)}">(.*?)</tr>', html, re.S)
    return match.group(1) if match else None


def check_page(html, *, applied):
    verify = section(html, "to-verify")
    assert "Gaby Gone" in verify and "E_GABY" in verify and NOT_FOUND_IT in verify, verify
    assert moving_row(html, "Gaby Gone") is None, "the 404 person must not be among the people that change or fail"
    assert "Clover non risponde</span>" not in (moving_row(html, "Gaby Gone") or "")
    rita, nina, uma = (moving_row(html, n) or "" for n in ("Rita Rate", "Nina Net", "Uma Down"))
    assert "Limite di richieste Clover raggiunto" in rita and NOT_FOUND_IT not in rita, rita
    assert "Clover non raggiungibile (errore di rete)" in nina and NOT_FOUND_IT not in nina, nina
    assert "Clover non risponde (HTTP 503)" in uma and NOT_FOUND_IT not in uma, uma
    bob = moving_row(html, "Bob Moves") or ""
    assert ("Aggiornato" if applied else "Cambierebbe") in bob, bob
    assert "Ruoli protetti conservati" in html and "<td>Admin</td>" in bob, bob
    assert "<strong>Host</strong>" in bob and "<td>Server</td>" in bob, bob
    return ["404 in Links to verify", "rate limit distinct", "network distinct", "HTTP 503 distinct",
            "other person " + ("updated" if applied else "would change")]


def main():
    site_id, admin_id = setup()
    client = web_app.app.test_client()
    with client.session_transaction() as s:
        s["rfone_account_id"], s["rfone_session_version"] = admin_id, 1
    checks = []

    before = open(_SIM, encoding="utf-8").read()
    resp = client.get(f"/admin/roles/clover-sync?site={site_id}")
    assert resp.status_code == 200, resp.status_code
    html = resp.get_data(as_text=True)
    checks += ["preview: " + c for c in check_page(html, applied=False)]
    assert open(_SIM, encoding="utf-8").read() == before, "the preview wrote to Clover"
    checks.append("preview: nothing written")

    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    resp = client.post("/admin/roles/clover-sync", data={"csrf_token": token, "site": site_id})
    assert resp.status_code == 200, resp.status_code
    checks += ["apply: " + c for c in check_page(resp.get_data(as_text=True), applied=True)]
    after = json.load(open(_SIM, encoding="utf-8"))["merchants"][MID]["employees"]
    assert sorted(after["E_BOB"]["roles"]) == ["R1", "RA"], after["E_BOB"]
    assert "E_GABY" not in after and len(after) == 5, sorted(after)
    assert all(after[e]["roles"] == ["R1"] for e in ("E_ANN", "E_RITA", "E_NINA", "E_UMA"))
    checks.append("apply: 404 person skipped, nothing created; failed reads not written; others updated")

    # English text on the shared (AWS) installations, and the HTTP connector classification
    os.environ.pop("RFONE_UI_LANGUAGE")
    assert sync._t(*sync.NOT_FOUND_AT_SITE) == "Clover employee not found at this site"

    class FakeResponse:
        def __init__(self, code): self.status_code, self.ok = code, code < 400
        def json(self): return {"message": "x"}

    class FakeSession:
        def __init__(self, code): self.code = code
        def get(self, *a, **k):
            if self.code == 0:
                import requests
                raise requests.ConnectionError("down")
            return FakeResponse(self.code)

    expected = {404: clover.READ_NOT_FOUND, 429: clover.READ_RATE_LIMITED, 0: clover.READ_NETWORK, 503: clover.READ_UNAVAILABLE}
    for code, problem in expected.items():
        w = clover.HttpCloverEmployeeWriter(merchant_id=MID, token="t", mode="production", session=FakeSession(code))
        w._sleep = lambda seconds: None
        read = w.read_employee("E1")
        assert read.view is None and read.problem == problem, (code, read)
        assert w.get_employee("E1") is None
    checks.append("HTTP connector: 404 / 429 / network / 503 classified distinctly; get_employee unchanged")
    print(json.dumps({"passed": len(checks), "checks": checks}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
