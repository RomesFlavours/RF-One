"""RF-One production web: Bank same-origin session and route isolation E2E.

Uses cloned Bank database as a disposable RF-One auth fixture and a mocked
Bank upstream. No production credentials and no Bank service writes.
"""
from __future__ import annotations

import os
import sys
from email.message import Message
from pathlib import Path

os.environ["RFONE_DATABASE_URL"]="sqlite:///"+Path(sys.argv[1]).as_posix()
os.environ["BANK_PRODUCTION_URL"]="https://g42u5bw5i8.us-east-1.awsapprunner.com"
os.environ["BANK_PRODUCTION_SSO_SECRET"]="synthetic-sso-key-only-for-test-123456789-abcdefghijklmnopqrstuvwxyz"
os.environ.setdefault("RFONE_WEB_TEST_SECRET_KEY","test-web-session-secret-1234567890")

import app
import auth
import bank_origin_proxy as proxy
from db import SessionFactory
from rfone_data_store import rfone_account_service as accounts

def headers(**kw):
    h=Message()
    for k,v in kw.items():
        h[k.replace("_","-")]=v
    return h

with SessionFactory() as db:
    user=accounts.get_account_by_username(db,"bank-unified-ui-proxy-test")
    if user is None:
        user=accounts.create_account(db,username="bank-unified-ui-proxy-test",
                                     display_name="Bank Proxy Test",
                                     password="TestOnlyUnusedPassword2026!")
    user.status="ACTIVE"
    accounts.set_domain_access(db,account_id=user.id,domain_code="BANK",enabled=True,
                               role_code=None,scope="ALL",item_codes=[])
    db.commit()
    account_id=user.id
    version=user.session_version

received=[]
original=proxy.upstream_request
def mocked(origin,path,**opts):
    received.append({"path":path,"method":opts["method"],"cookie":opts.get("cookie")})
    if path=="/sso/launch":
        assert b"ticket=" in opts["body"] and opts["method"]=="POST"
        return proxy.UpstreamResult(303,b"",headers(
            Location="/bank/movimenti",
            Set_Cookie="rfone_production_bank=signed-test-session; Path=/; Secure; HttpOnly"))
    if path in ("/bank/movimenti", "/bank/review"):
        assert opts.get("cookie")=="rfone_production_bank=signed-test-session"
        return proxy.UpstreamResult(200,
            b'<html><link href="/static/css/rf-one.css"><a href="https://rfone.romesflavours.com/">RF-One</a></html>',
            headers(Content_Type="text/html; charset=utf-8"))
    if path=="/static/css/rf-one.css":
        assert opts.get("cookie")=="rfone_production_bank=signed-test-session"
        return proxy.UpstreamResult(200,b"body{color:green}",headers(Content_Type="text/css"))
    if path=="/bank/movimenti/save":
        assert opts["method"]=="POST"
        assert opts.get("cookie")=="rfone_production_bank=signed-test-session"
        return proxy.UpstreamResult(200,b'{"saved":1}',headers(Content_Type="application/json"))
    raise AssertionError("Unexpected backend path "+path)

proxy.upstream_request=mocked
try:
    client=app.app.test_client()
    public="https://rfone.romesflavours.com"
    with client.session_transaction(base_url=public) as sess:
        sess[auth.SESSION_ACCOUNT_KEY]=account_id
        sess[auth.SESSION_VERSION_KEY]=version
    first=client.get("/bank",base_url=public)
    assert first.status_code==303,(first.status_code,first.location)
    assert first.location=="/bank/launch"
    login=client.get("/bank/launch",base_url=public)
    assert login.status_code==303,(login.status_code,login.data[:150])
    assert login.location=="/bank/movimenti"
    assert "Path=/bank" in login.headers["Set-Cookie"]
    page=client.get("/bank/movimenti",base_url=public)
    assert page.status_code==200,(page.status_code,page.data[:250])
    html=page.get_data(as_text=True)
    assert 'href="/bank/_assets/static/css/rf-one.css"' in html
    assert 'href="https://rfone.romesflavours.com/"' in html
    css=client.get("/bank/_assets/static/css/rf-one.css",base_url=public)
    assert css.status_code==200 and css.mimetype=="text/css"
    review=client.get("/bank/review",base_url=public)
    assert review.status_code==200
    changed=client.post("/bank/movimenti/save",data={"some":"test"},base_url=public)
    assert changed.status_code==200,changed.status_code
    assert changed.get_json()=={"saved":1}
    assert all("rfone_session" not in (x["cookie"] or "") for x in received)
    assert [x["path"] for x in received]==[
        "/sso/launch","/bank/movimenti","/static/css/rf-one.css",
        "/bank/review","/bank/movimenti/save"
    ],received
    print("RFONE_BANK_SAME_ORIGIN_PROD_E2E_PASS",{
        "bank_url":"/bank/movimenti","sso_status":login.status_code,
        "html_status":page.status_code,"css":css.status_code,
        "legacy_bank_read":review.status_code,
        "bank_post_forwarded":changed.status_code,
        "rfone_auth_cookie_not_forwarded":True
    })
finally:
    proxy.upstream_request=original
