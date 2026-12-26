"""Integration-check RF-One production web Bank SSO launch on disposable cloned DB.

Do not connect to real production DB, do not mutate original Bank state.
"""
from __future__ import annotations
import html, os, re, sys
from pathlib import Path

os.environ.setdefault("RFONE_WEB_TEST_SECRET_KEY", "unit-test-rfone-secret-123456789123456789")
os.environ["RFONE_DATABASE_URL"] = "sqlite:///" + Path(sys.argv[1]).as_posix()
os.environ["BANK_PRODUCTION_URL"] = "https://g42u5bw5i8.us-east-1.awsapprunner.com"
os.environ["BANK_PRODUCTION_SSO_SECRET"] = "synthetic-only-for-production-bank-sso-integration-tests-123456789"

import app
import auth
from db import SessionFactory
from rfone_data_store import rfone_account_service as accounts
import production_bank_sso

with SessionFactory() as db:
    user = accounts.get_account_by_username(db,"bank-prod-bridge-test")
    if user is None:
        user = accounts.create_account(
            db, username="bank-prod-bridge-test",display_name="Bridge Test",
            password="SyntheticLongUnusedPassword2026!")
    user.status="ACTIVE"
    accounts.set_domain_access(
        db, account_id=user.id, domain_code="BANK",enabled=True,
        role_code=None,scope="ALL",item_codes=[])
    db.commit()
    account_id=user.id
    version=user.session_version
client=app.app.test_client()
with client.session_transaction(base_url="https://rfone.romesflavours.com") as sess:
    sess[auth.SESSION_ACCOUNT_KEY]=account_id
    sess[auth.SESSION_VERSION_KEY]=version
legacy=client.get("/bank",base_url="https://rfone.romesflavours.com",follow_redirects=False)
assert legacy.status_code==303,(legacy.status_code,legacy.data[:120])
assert legacy.headers["Location"].endswith("/bank/launch")
view=client.get("/bank/launch",base_url="https://rfone.romesflavours.com")
assert view.status_code==200,(view.status_code,view.data[:250])
payload=view.get_data(as_text=True)
match=re.search(r"name='ticket' value='([^']+)'",payload)
assert match,payload[:500]
identity=production_bank_sso.verify(os.environ["BANK_PRODUCTION_SSO_SECRET"],html.unescape(match.group(1)))
assert identity.username=="bank-prod-bridge-test"
assert identity.source_account_id==account_id
assert "g42u5bw5i8.us-east-1.awsapprunner.com/sso/launch" in payload
for route in ("/bank/review","/bank/movimenti/save","/bank/transactions/who-why/bulk"):
    response=client.post(route,base_url="https://rfone.romesflavours.com")
    assert response.status_code==410,(route,response.status_code)
print("RFONE_PRODUCTION_WEB_BANK_BRIDGE_E2E_PASS",{
    "old_bank_get":legacy.status_code,"bank_launch":view.status_code,
    "one_time_ticket_valid":True,"old_bank_post_disabled":True})
