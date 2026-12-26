"""Stage-only *synthetic* complete workflow: Supplier->Invoice->Review->Receiving.

Never signs an actual supplier invoice or represents real merchandise as delivered.
Uses the same standalone HTTP and asynchronous OpenAI worker as the operator.
"""
import io
import json
import os
import re
import time
import sys
from pathlib import Path
import uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from urllib.parse import urljoin, urlparse

import boto3
import requests


BASE="https://mcyz6c2vdh.us-east-1.awsapprunner.com"
BUCKET="rfone-staging-purchasing-v1-418674484214"
DDB="rfone-purchasing-standalone-staging"
PDF="purchasing-inbox/private/b0a3349f-70e1-4cb7-b556-6e25629b0d24/originals/01.pdf"
HEADER_NAMES=("supplier_name","invoice_number","invoice_date","due_date","bill_to","ship_to",
              "subtotal","tax","total","payment_terms","currency")


def check(expr,message):
    if not expr:raise AssertionError(message)
    print("PASS:",message,flush=True)


def csrf(html):
    match=re.search(r'name="csrf" value="([^"]+)"',html)
    check(match is not None,"CSRF is available on signed stage screen")
    return match.group(1)


def main():
    stage=boto3.resource("dynamodb",region_name="us-east-1").Table(DDB)
    s3=boto3.client("s3",region_name="us-east-1")
    sm=boto3.client("secretsmanager",region_name="us-east-1")
    login=json.loads(sm.get_secret_value(SecretId="rfone/staging/uat-login")["SecretString"])
    browser=requests.Session()
    page=browser.get(BASE+"/login",timeout=12)
    res=browser.post(BASE+"/login",data={
        "username":login["username"],"password":login["password"],
        "csrf":csrf(page.text)
    },allow_redirects=False,timeout=12)
    check(res.status_code in (302,303),"Real stage login")

    # Keep exact text from the synthetic PDF; no correspondence with real
    # commercial Suppliers or actual physical stock is claimed.
    name="TEST SUPPLIER FOR STANDALONE"
    buyer="Angeli e Demoni LLC"
    location="Winter Park - QA synthetic receiving"
    supplier_page=browser.get(BASE+"/suppliers",timeout=12)
    def post(path,**values):
        page=browser.get(BASE+"/suppliers",timeout=12)
        return browser.post(BASE+path,data={"csrf":csrf(page.text),**values},
                            timeout=15)
    if name not in supplier_page.text:
        post("/suppliers",name=name)
    if buyer not in supplier_page.text:
        post("/companies",name=buyer)
    from store import Store
    catalog=Store(table=DDB,bucket=BUCKET)
    supplier=next(x for x in catalog.suppliers() if x["name"]==name)
    company=next(x for x in catalog.companies() if x["name"]==buyer)
    if not any(x["id"]==company["id"] for x in catalog.supplier_companies(supplier["id"])):
        post(f'/suppliers/{supplier["id"]}/companies',company_id=company["id"])
    existing=[x for x in catalog.locations() if x["name"]==location and x["company_id"]==company["id"]]
    if not existing:
        post("/locations",name=location,address="QA TEST ONLY, Winter Park",company_id=company["id"])
    location_id=next(x["id"] for x in catalog.locations() if x["name"]==location)
    check(bool(supplier and company and location_id),"Independent canonical Supplier, buyer and QA site saved")

    original=s3.get_object(Bucket=BUCKET,Key=PDF)["Body"].read()
    check(original.startswith(b"%PDF-"),"Synthetic PDF bytes loaded")
    serial="QA"+uuid.uuid4().hex[:7].upper()
    check(len(serial)==9 and b"TEST-2412" in original,"PDF has known editable synthetic invoice number")
    altered=original.replace(b"TEST-2412",serial.encode(),1)
    invoices=browser.get(BASE+"/invoices",timeout=12)
    result=browser.post(BASE+"/invoices/upload",
        data={"channel":"SCANNER","csrf":csrf(invoices.text)},
        files={"files":("QA synthetic invoice.pdf",altered,"application/pdf")},
        allow_redirects=False,timeout=25)
    check(result.status_code in (302,303),"Synthetic PDF acquired through HTTP")
    url=urljoin(BASE,result.headers.get("Location",""))
    doc_id=urlparse(url).path.rsplit("/",1)[-1]
    check(re.fullmatch(r"[0-9a-f-]{36}",doc_id) is not None,"Unique invoice identity returned")

    for attempt in range(30):
        page=browser.get(url,timeout=15)
        if page.status_code==200 and serial in page.text and "Checked against original" in page.text:
            break
        time.sleep(3)
    else:raise AssertionError("Synthetic OpenAI invoice never became ready")
    result=s3.get_object(Bucket=BUCKET,Key=f"purchasing-results/private/{doc_id}/result.json")
    extraction=json.loads(result["Body"].read())["extraction"]
    check(extraction["header"]["invoice_number"]==serial,"OpenAI read unique synthetic invoice number")
    check(extraction["header"]["total"]=="27.00" and len(extraction["lines"])==2,
          "OpenAI read synthetic total, physical product and surcharge")
    check(extraction["lines"][0]["quantity"]=="2","Observed QA original explicitly bills two bottles")
    check(browser.get(url+"/asset/line/0",timeout=12).status_code==200,"Original product crop is visible")

    form={f"header_{key}":str(extraction["header"].get(key) or "") for key in HEADER_NAMES}
    form.update({f"check_{key}":"yes" for key in HEADER_NAMES})
    for i,line in enumerate(extraction["lines"]):
        form[f"check_line_{i}"]="yes"
        for k in ("description","quantity","unit","unit_price","amount"):
            form[f"line_{k}_{i}"]=str(line.get(k) or "")
    form.update(supplier_id=supplier["id"],company_id=company["id"],
                location_id=location_id,csrf=csrf(page.text))
    signed=browser.post(url+"/confirm",data=form,allow_redirects=False,timeout=20)
    check(signed.status_code in (302,303),"Synthetic invoice operator-form confirmation submitted")
    inv=catalog.invoice(doc_id)
    check(inv and inv["status"]=="VERIFIED","Synthetic invoice VERIFIED only after every check")

    receiving_page=browser.get(url,timeout=12)
    rec=browser.post(url+"/receive",
        data={"csrf":csrf(receiving_page.text),"received_0":"1",
              "damaged_0":"0","note_0":"QA TEST - one synthetic bottle missing",
              "notes":"AUTOMATED SYNTHETIC TEST, NO PHYSICAL GOODS"},
        timeout=18,allow_redirects=False)
    check(rec.status_code in (302,303),"Signed Receiving request accepted")
    receipt=catalog.receipt(doc_id)
    check(receipt and receipt["status"]=="WITH_DIFFERENCES",
          "Physical Receiving preserved the quantity discrepancy and signed status")
    check(catalog.invoice(doc_id)["receiving_status"]=="WITH_DIFFERENCES",
          "Invoice retains independent Receiving status")
    print("END_TO_END_STANDALONE_STAGING_VERIFIED:",doc_id,serial,flush=True)


if __name__=="__main__":
    main()
