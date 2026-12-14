#!/usr/bin/env python
"""CLOVER_WAIT_BANNER_001 (Shelbi, 14 Dec 2026): while a person added in Clover waits in Registry (RF-One
could not tell who they are), a red banner shows on every page to everyone who can link them, until someone
does. Throwaway SQLite created before app.py is imported; never AWS."""
from __future__ import annotations

import os
import re
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
DATA_STORE_DIR = os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store"))
for path in (APP_DIR, DATA_STORE_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)
fd, DB_PATH = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_clover_wait_banner_")
os.close(fd)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{DB_PATH.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "clover-wait-banner-test"

from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import kitchen  # noqa: E402,F401  (tables)
from rfone_data_store.database import create_configured_engine  # noqa: E402
_engine = create_configured_engine(os.environ["RFONE_DATABASE_URL"])

import app as web_app  # noqa: E402,F401
from db import SessionFactory  # noqa: E402
m.Base.metadata.create_all(_engine)
from rfone_data_store import rfone_account_service as accounts  # noqa: E402
from rfone_data_store import employee_directory as directory  # noqa: E402

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
BANNER = "clover-waiting-banner"


def login(client, username, password):
    csrf = CSRF_RE.search(client.get("/login").get_data(as_text=True)).group(1)
    return client.post("/login", data={"username": username, "password": password, "csrf_token": csrf})


def main() -> int:
    failed = []

    def check(text, ok):
        print(("ok    " if ok else "FAILED ") + text)
        if not ok:
            failed.append(text)

    with SessionFactory() as db:
        source = m.SourceSystem(code="CLOVER", name="Clover"); db.add(source); db.flush()
        merchant = m.Merchant(name="MD", source_system_id=source.id, source_merchant_id="MD"); db.add(merchant); db.flush()
        loc = m.Location(name="Rome's Flavours - MD", merchant_id=merchant.id, source_system_id=source.id,
                         source_location_id="MD", timezone="America/New_York"); db.add(loc); db.flush()
        fixer = accounts.create_account(db, username="giovanna", display_name="Giovanna", password="FixerPass123!")
        accounts.set_domain_access(db, account_id=fixer.id, domain_code="EMPLOYEES", enabled=True, role_code="admin")
        viewer = accounts.create_account(db, username="viewer", display_name="Viewer", password="ViewerPass123!")
        accounts.set_domain_access(db, account_id=viewer.id, domain_code="EMPLOYEES", enabled=True, role_code="user")
        plain = accounts.create_account(db, username="plain", display_name="Plain", password="PlainPass123!")
        card = directory.create_person(db, display_name="Sam Lee")
        link = m.EmployeeCloverLink(location_id=loc.id, merchant_id="MD", external_employee_id="S2", state="PRESENT",
                                    snapshot={"id": "S2", "name": "Sam Lee"})
        db.add(link); db.commit()
        link_id, card_id = link.id, card.id

    fixer_client = web_app.app.test_client()
    login(fixer_client, "giovanna", "FixerPass123!")
    for path in ("/", "/administration/employees"):
        page = fixer_client.get(path).get_data(as_text=True)
        check(f"banner on {path} for someone who can link", BANNER in page and "Sam Lee" in page and "Rome&#39;s Flavours - MD" in page)
    page = fixer_client.get("/").get_data(as_text=True)
    check("the whole banner is one link to the section where it is fixed",
          re.search(r'<a class="clover-waiting-banner"[^>]*href="/administration/employees#clover-waiting"', page) is not None)
    check("the place exists on the employees page", 'id="clover-waiting"' in fixer_client.get("/administration/employees").get_data(as_text=True))

    for name, pw in (("viewer", "ViewerPass123!"), ("plain", "PlainPass123!")):
        other = web_app.app.test_client(); login(other, name, pw)
        check(f"no banner for {name} (cannot link)", BANNER not in other.get("/").get_data(as_text=True))
    check("no banner on the login page", BANNER not in web_app.app.test_client().get("/login").get_data(as_text=True))

    with SessionFactory() as db:
        directory.attach_link(db, link_id=link_id, employee_id=card_id, create_new=False,
                              account_id=accounts.get_account_by_username(db, "giovanna").id
                              if hasattr(accounts, "get_account_by_username") else 1)
        db.commit()
    check("banner gone once linked", BANNER not in fixer_client.get("/").get_data(as_text=True))

    print(f"{'ALL CHECKS PASSED' if not failed else str(len(failed)) + ' FAILED'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
