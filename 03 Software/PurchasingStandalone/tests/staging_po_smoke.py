"""Live staging-only Purchase Order functional smoke via real authenticated HTTP.

Creates exactly one clearly labelled synthetic QA order. Never contacts a
Supplier, never posts Bank/financial data, never edits MyRF or real invoices.
"""
from __future__ import annotations
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urljoin,urlparse
import boto3
import requests

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from store import Store
from purchase_orders import PORepository

BASE="https://mcyz6c2vdh.us-east-1.awsapprunner.com"
STAGE_TABLE="rfone-purchasing-standalone-staging"
STAGE_BUCKET="rfone-staging-purchasing-v1-418674484214"


def assert_ok(value,message):
    if not value:
        raise AssertionError(message)
    print("PASS:",message,flush=True)


def csrf(html):
    match=re.search(r'name="csrf" value="([^"]+)"',html)
    assert_ok(match is not None,"CSRF token found in Purchasing form")
    return match.group(1)


def main():
    if os.environ.get("PURCHASING_PO_STAGING_TEST")!="1":
        raise RuntimeError("Explicit staging smoke opt-in missing")
    os.environ["PURCHASING_TABLE"]=STAGE_TABLE
    os.environ["PURCHASING_BUCKET"]=STAGE_BUCKET
    credentials=json.loads(boto3.client("secretsmanager",region_name="us-east-1")
                          .get_secret_value(SecretId="rfone/staging/uat-login")["SecretString"])
    store=Store()
    repo=PORepository(store)
    fake_vendor=next((s for s in store.suppliers()
                      if s["name"]=="TEST SUPPLIER FOR STANDALONE"),None)
    buyer=next((c for c in store.companies()
                if c["name"]=="Angeli e Demoni LLC"),None)
    loc=next((l for l in store.locations()
              if l["name"]=="Winter Park - QA synthetic receiving"),None)
    assert_ok(all((fake_vendor,buyer,loc)),"Synthetic test Supplier, buyer and delivery site exist")
    assert_ok(any(c["id"]==buyer["id"] for c in store.supplier_companies(fake_vendor["id"])),
              "Synthetic Supplier is linked to the legal company")
    assert_ok(loc["company_id"]==buyer["id"],"QA delivery site matches legal buyer")
    browser=requests.Session()
    browser.headers.update({"User-Agent":"RFOne-PurchasingStandalone-PO-QA/1.0"})
    health=browser.get(BASE+"/health",timeout=12)
    assert_ok(health.status_code==200,"Independent Purchasing health 200")
    anon=browser.get(BASE+"/purchase-orders",timeout=12,allow_redirects=False)
    assert_ok(anon.status_code in (302,303),"Anonymous Purchase Order access is protected")
    login=browser.get(BASE+"/login",timeout=12)
    signed=browser.post(BASE+"/login",data={"csrf":csrf(login.text),
        "username":credentials["username"],"password":credentials["password"]},
        allow_redirects=False,timeout=12)
    assert_ok(signed.status_code in (302,303),"Owner session authenticated")
    new=browser.get(BASE+"/purchase-orders/new",timeout=12)
    assert_ok(new.status_code==200 and 'id="po-lines"' in new.text
              and 'id="po-add-bottom"' in new.text
              and 'class="po-sticky-actions"' in new.text,
              "Tablet Purchase Order editor, touch rows and sticky actions render")
    css=browser.get(BASE+"/static/po-tablet.css",timeout=12)
    js=browser.get(BASE+"/static/po-tablet.js",timeout=12)
    assert_ok(css.status_code==200 and js.status_code==200
              and "@media(max-width:760px)" in css.text and "po-qty-controls" in css.text,
              "Tablet portrait breakpoint and touch controls are available")

    payload={
        "csrf":csrf(new.text),
        "supplier_id":fake_vendor["id"],
        "company_id":buyer["id"],
        "location_id":loc["id"],
        "expected_date":"2027-01-15",
        "buyer_reference":"QA-PO-TEST-ONLY",
        "supplier_note":"SYNTHETIC QA ORDER - DO NOT SEND",
        "internal_note":"QA private note must not be printed",
        "line_description[]":["QA Extra Virgin Olive Oil","QA Wine"],
        "line_sku[]":["TEST-OIL","TEST-WINE"],
        "line_quantity[]":["3","2"],
        "line_unit[]":["case","bottle"],
        "line_unit_price[]":["12.50",""],
        "line_notes[]":["Synthetic 1L","Synthetic 750ml"],
        "action":"save",
    }
    created=browser.post(BASE+"/purchase-orders",data=payload,
                        allow_redirects=False,timeout=20)
    assert_ok(created.status_code in (302,303),"Purchase Order created as a DRAFT")
    url=urljoin(BASE,created.headers["Location"])
    docid=urlparse(url).path.rsplit("/",1)[-1]
    assert_ok(bool(re.fullmatch(r"[0-9a-f-]{36}",docid)),"Canonical PO identifier is valid")
    draft=repo.get(docid)
    assert_ok(draft["status"]=="DRAFT" and int(draft["version"])==1
              and len(draft["lines"])==2,"Draft persisted with two products and first revision")
    assert_ok(int(draft["estimated_minor"])==3750
              and int(draft["unpriced_count"])==1,
              "Partial estimate USD 37.50 warns about one missing price")

    current=browser.get(url,timeout=12)
    assert_ok(current.status_code==200 and draft["number"] in current.text,
              "Stored PO opens in authenticated tablet editor")
    payload["line_quantity[]"]=["4","2"]
    payload["line_unit_price[]"]=["12.50","17.00"]
    payload["version"]="1"
    payload["csrf"]=csrf(current.text)
    payload["action"]="save"
    saved=browser.post(url,data=payload,allow_redirects=False,timeout=20)
    assert_ok(saved.status_code in (302,303),"Edited draft accepted and saved")
    modified=repo.get(docid)
    assert_ok(int(modified["version"])==2 and modified["status"]=="DRAFT"
              and int(modified["estimated_minor"])==8400,
              "Quantity and prices recomputed to USD 84.00 with exact cents")
    stale=browser.post(url,data=payload,allow_redirects=False,timeout=20)
    assert_ok(stale.status_code==422 and int(repo.get(docid)["version"])==2,
              "Stale tablet tab cannot overwrite more recent revision")

    printed=browser.get(url+"/print",timeout=12)
    assert_ok(printed.status_code==200 and "DRAFT" in printed.text
              and "USD 84.00" in printed.text,"Draft print preview shows estimated total and DRAFT watermark")
    assert_ok("QA private note must not be printed" not in printed.text,
              "Internal-only notes excluded from supplier print view")

    payload["version"]="2"
    payload["csrf"]=csrf(browser.get(url,timeout=12).text)
    payload["action"]="finalize"
    finalized=browser.post(url,data=payload,allow_redirects=False,timeout=20)
    assert_ok(finalized.status_code in (302,303),"Purchase Order finalized by operator action")
    final=repo.get(docid)
    assert_ok(final["status"]=="FINALIZED" and int(final["version"])==3
              and final["finalized_by"]==credentials["username"],
              "Final order stores signed operator and revision")
    print_page=browser.get(url+"/print",timeout=12)
    assert_ok(print_page.status_code==200 and "FINALIZED" in print_page.text
              and final["number"] in print_page.text and "USD 84.00" in print_page.text,
              "Final supplier Purchase Order is printable")
    attempted=browser.post(url,data=payload,allow_redirects=False,timeout=12)
    assert_ok(attempted.status_code==409 and int(repo.get(docid)["version"])==3,
              "Finalized PO cannot be silently modified")
    assert_ok(len(repo.events(docid))==3,
              "Creation, draft edit and finalization are recorded in audit history")
    assert_ok(not any(k in payload for k in ("send_email","auto_dispatch","stock_warning")),
              "No communication or stock forecasting is part of V1")
    print("PURCHASING_PO_LIVE_E2E_OK",docid,final["number"],flush=True)


if __name__=="__main__":
    main()
