"""Live HTTP smoke against isolated Purchasing staging only.

Never touches Bank/MyRF databases. Reads the *existing* staging credential
from Secrets Manager (not printed). Tests real login, protected routes,
supplier/company setup, and optional supplier invoice upload. Does NOT
automatically sign real-world invoices or physical receiving.
"""
from __future__ import annotations
import json
import os
import re
import sys
import time
from urllib.parse import urljoin, urlparse

import boto3
import requests

BASE = "https://mcyz6c2vdh.us-east-1.awsapprunner.com"
BUCKET = "rfone-staging-purchasing-v1-418674484214"
TEST_BBC_ID = "9bc1234e-bc89-4f45-b50f-98afeed01234"


def check(cond, message):
    if not cond:
        raise AssertionError(message)
    print("PASS:", message, flush=True)


def csrf(page):
    m = re.search(r'name="csrf" value="([^"]+)"', page.text)
    check(m is not None, "CSRF form token exists")
    return m.group(1)


def request_ok(session, path, label):
    res = session.get(BASE + path, timeout=12)
    check(res.status_code == 200, label+" status=200, got "+str(res.status_code))
    return res


def main():
    if os.environ.get("PURCHASING_STAGE_ALLOW_REAL_UPLOAD") not in ("0", "1"):
        raise RuntimeError("Explicitly set safe staging test mode.")
    uploads = os.environ["PURCHASING_STAGE_ALLOW_REAL_UPLOAD"] == "1"
    sm = boto3.client("secretsmanager", region_name="us-east-1")
    credentials = json.loads(sm.get_secret_value(SecretId="rfone/staging/uat-login")["SecretString"])
    session = requests.Session()
    session.headers.update({"User-Agent": "RFOne-PurchasingStandalone-Stage-Audit/1.0"})
    h = session.get(BASE+"/health", timeout=12)
    check(h.status_code == 200, "Standalone /health accessible")
    h = session.get(BASE+"/invoices", allow_redirects=False, timeout=12)
    check(h.status_code in (302,303), "Unauthenticated invoices are protected")
    h = session.get(BASE+"/login", timeout=12)
    check(h.status_code == 200, "Login page loads")
    token = csrf(h)
    data = {"username": credentials["username"],"password": credentials["password"],"csrf": token}
    h = session.post(BASE+"/login", data=data, allow_redirects=False, timeout=12)
    check(h.status_code in (302,303), "Staging owner login success")
    suppliers = request_ok(session,"/suppliers","Suppliers")
    invoices = request_ok(session,"/invoices","Invoice list")
    receiving = request_ok(session,"/receiving","Receiving list")
    purchase_orders = request_ok(session,"/purchase-orders","Purchase Orders tablet list")
    print("LIVE_INDEPENDENT_SERVICE_OK", flush=True)
    if not uploads:
        return

    supplier_name="BBC Wine Imports"
    company_name="RF Mount Dora LLC"
    if supplier_name not in suppliers.text:
        h=session.post(BASE+"/suppliers",data={"name":supplier_name,"csrf":csrf(suppliers)},timeout=12)
        check(h.status_code==200, "Canonical BBC Supplier created or visible")
    if company_name not in suppliers.text:
        suppliers=request_ok(session,"/suppliers","Supplier page refreshed")
        h=session.post(BASE+"/companies",data={"name":company_name,"csrf":csrf(suppliers)},timeout=12)
        check(h.status_code==200, "Legal purchaser RF Mount Dora created or visible")
    s3=boto3.client("s3",region_name="us-east-1")
    key=f"purchasing-inbox/private/{TEST_BBC_ID}/originals/01.pdf"
    raw=s3.get_object(Bucket=BUCKET,Key=key)["Body"].read()
    import hashlib
    check(hashlib.sha256(raw).hexdigest()=="bdda53d4b618a5a75a8d40641ad23a1994a9843998e04308d98fcdb6c0622e95",
          "BBC original source bytes verified")
    invoices=request_ok(session,"/invoices","Invoice list refreshed")
    h=session.post(BASE+"/invoices/upload",
        data={"channel":"SCANNER","csrf":csrf(invoices)},
        files={"files":("Invoice 7143.pdf",raw,"application/pdf")},
        timeout=30,allow_redirects=False)
    check(h.status_code in (302,303),"BBC original submitted to standalone acquisition")
    target=h.headers.get("Location","")
    check("/invoices/" in target,"Invoice redirected to source-specific review page")
    url=urljoin(BASE,target)
    inv_id=urlparse(url).path.rsplit("/",1)[-1]
    for attempt in range(25):
        page=session.get(url,timeout=12)
        check(page.status_code==200, "Acquired invoice review responds")
        if "BBC Wine Imports" in page.text and "Invoice Reading Review" in page.text:
            if "Source appears complete" in page.text or "Document status" in page.text:
                check("7143" in page.text, "BBC invoice number is visible in live review")
                check("BBC Wine Imports" in page.text, "BBC Supplier name is visible in live review")
                for kind,index,content_type in [("page",1,"image/jpeg"),("line",0,"image/jpeg"),("original",0,"application/pdf")]:
                    asset=session.get(url+f"/asset/{kind}/{index}",timeout=15)
                    check(asset.status_code==200, f"Authenticated {kind} source loads from private S3")
                    check(content_type in asset.headers.get("Content-Type",""),
                          f"Original {kind} has correct content type")
                    check(asset.content.startswith(b"%PDF-") if kind=="original"
                          else asset.content.startswith(bytes.fromhex("ffd8")),
                          f"Original {kind} bytes are intact")
                rawai=s3.get_object(Bucket=BUCKET,Key=f"purchasing-results/private/{inv_id}/result.json")
                parsed=json.loads(rawai["Body"].read())
                extraction=parsed["extraction"]
                check(parsed["status"]=="AI_READY" and parsed["page_count"]==2,
                      "Two-page BBC original has completed OpenAI reading")
                check(extraction["header"]["invoice_number"]=="7143" and
                      extraction["header"]["total"]=="1580.00" and
                      len(extraction["lines"])==12,
                      "BBC commercial identity, amount and 12 item rows match")
                check(sum(str(line.get("quantity"))=="0" for line in extraction["lines"])==4,
                      "BBC retains four zero-quantity rows")
                print("REAL_BBC_ORIGINAL_REVIEW_PAGE_READY",urlparse(url).path,flush=True)
                return
        time.sleep(4)
    raise AssertionError("OpenAI review did not reach READY on original BBC PDF within smoke test.")

if __name__=="__main__":
    main()
