"""Real AWS STAGING HTTP smoke: V2 quick list, one QA save and lazy Info.

No PO, Bank, Kitchen database or Inventory write. Test item chosen only if it
has no previous planning demand. Printed key enables conditional cleanup.
"""
import json
import os
import re
import boto3
import requests
from boto3.dynamodb.conditions import Key

BASE="https://mcyz6c2vdh.us-east-1.awsapprunner.com"
TABLE="rfone-purchasing-standalone-staging"
BUCKET="rfone-staging-purchasing-v1-418674484214"

def check(value,message):
    if not value:raise AssertionError(message)
    print("PASS",message,flush=True)

def csrf(source):
    m=re.search(r'name="csrf" value="([^"]+)"',source)
    check(m is not None,"Authenticated CSRF token present")
    return m.group(1)

def main():
    if os.environ.get("RFONE_QUICK_PLANNING_STAGE_QA")!="1":
        raise RuntimeError("Opt-in required for isolated stage QA")
    region="us-east-1"
    credentials=json.loads(boto3.client("secretsmanager",region_name=region)
       .get_secret_value(SecretId="rfone/staging/uat-login")["SecretString"])
    db=boto3.resource("dynamodb",region_name=region).Table(TABLE)
    catalog=json.loads(boto3.client("s3",region_name=region).get_object(
        Bucket=BUCKET,Key="kitchen-reference/private/catalog-v1.json")["Body"].read())
    check(len(catalog["components"])>=200,"Actual Kitchen catalog available")
    testitem=None
    for name in ("Almonds","Amaretti","Amaretto","Apple","Anchovy","Balsamic Glaze"):
        found=next((r for r in catalog["components"] if r["name"]==name and not r.get("archived")),None)
        if not found:continue
        k="PLANNING#COMPONENT:"+str(found["id"])
        existing=db.get_item(Key={"pk":k,"sk":"META"},ConsistentRead=True).get("Item")
        if not existing:
            testitem=found
            break
    check(testitem is not None,"Isolated QA Kitchen item with no saved quantity found")
    key="PLANNING#COMPONENT:"+str(testitem["id"])
    po_before=db.query(IndexName="by_kind",KeyConditionExpression=Key("gpk").eq("PO"),
                       Select="COUNT")["Count"]
    browser=requests.Session()
    health=browser.get(BASE+"/health",timeout=20)
    check(health.status_code==200,"Staging application HTTP health OK")
    login=browser.get(BASE+"/login",timeout=20)
    signed=browser.post(BASE+"/login",data={"username":credentials["username"],
      "password":credentials["password"],"csrf":csrf(login.text)},
      timeout=20,allow_redirects=False)
    check(signed.status_code in (302,303),"Staging owner authenticated")
    page=browser.get(BASE+"/purchase-planning",timeout=20)
    check(page.status_code==200,"Quick Planning V2 opens via HTTP")
    body=page.text
    check("id=\"qp-list\"" in body and "id=\"qp-letters\"" in body and
          "id=\"qp-wheel-list\"" in body,"Compact list, alphabet and vertical wheel render")
    seed_match=re.search(r'<script[^>]*id="qp-seed"[^>]*>(.*?)</script>',body,re.S)
    check(seed_match is not None,"Purchase Planning has embedded Kitchen catalog data")
    displayed=json.loads(seed_match.group(1))
    check("Arugula" in body and len(displayed)>190 and
          all(entry.get("kind")=="COMPONENT" for entry in displayed) and
          not any(entry.get("name")=="Cannoli" and entry.get("kind")=="DISH" for entry in displayed),
          "Only Kitchen COMPONENT identities render; Cannoli Shell ingredient remains distinct from Cannoli dish")
    check('id="planning-supplier"' not in body and 'type="checkbox"' not in body,
          "No supplier controls or item checkboxes")
    # Confirm the PO Kitchen picker also excludes the finished menu dish.
    po_editor=browser.get(BASE+"/purchase-orders/new",timeout=20)
    check(po_editor.status_code==200 and "Arugula" in po_editor.text,
          "Tablet Purchase Order Kitchen catalog still includes ingredients")
    check('data-kind="DISH"' not in po_editor.text and
          'data-id="563"' not in po_editor.text,
          "Tablet Purchase Order excludes DISH type and canonical Cannoli dish ID 563")
    dish_info=browser.get(BASE+"/purchase-planning/item/DISH/563/info",timeout=20)
    check(dish_info.status_code==404,
          "Crafted DISH Info URL cannot expose a purchasable product")
    forged=browser.post(BASE+"/purchase-planning/save",data={
       "csrf":csrf(body),"kind":"DISH","id":"563",
       "quantity":"2","version":"0"},timeout=20)
    check(forged.status_code==422,
          "Crafted DISH Save request rejected before storage")
    for asset in ("/static/purchase-planning.js","/static/purchase-planning.css"):
        r=browser.get(BASE+asset,timeout=20)
        check(r.status_code==200 and len(r.content)>1000,
              "Current tablet asset "+asset)
        if asset.endswith(".js"):
            check("n<=100" in r.text and "qp-wheel-number" in r.text,
                  "Shared vertical wheel covers 1–100")
        else:
            check("flex-wrap:wrap" in r.text,"Alphabet wraps by device width")
    info=browser.get(BASE+"/purchase-planning/item/COMPONENT/"+
                     str(testitem["id"])+"/info",timeout=20)
    check(info.status_code==200 and info.json()["item"]["id"]==str(testitem["id"]),
          "Info returns canonical Kitchen name and exact ID")
    signed_payload={"csrf":csrf(body),"kind":"COMPONENT",
                    "id":str(testitem["id"]),"quantity":"6","version":"0"}
    saved=browser.post(BASE+"/purchase-planning/save",data=signed_payload,timeout=20)
    check(saved.status_code==200 and saved.json()["saved"]["quantity"]==6,
          "Per-item Save creates unassigned demand, six packages")
    item=db.get_item(Key={"pk":key,"sk":"META"},ConsistentRead=True)["Item"]
    check(item["quantity"]==6 and item["quantity_unit"]=="supplier_packages" and
          item["supplier_id"] is None and item["po_id"] is None,
          "Demand persists without supplier or PO")
    stale=browser.post(BASE+"/purchase-planning/save",data={
         **signed_payload,"quantity":"8"},timeout=20)
    check(stale.status_code==409,"Concurrent stale Save blocked")
    update=browser.post(BASE+"/purchase-planning/save",data={
         **signed_payload,"quantity":"8","version":"1"},timeout=20)
    check(update.status_code==200 and update.json()["saved"]["version"]==2,
          "Quantity updated to eight packages with signed revision")
    po_after=db.query(IndexName="by_kind",KeyConditionExpression=Key("gpk").eq("PO"),
                     Select="COUNT")["Count"]
    check(po_after==po_before,"Save did not create a Purchase Order")
    print("QUICK_PLANNING_LIVE_E2E_OK",key,
          "version=2","quantity=8",
          "saved_at="+str(update.json()["saved"]["updated_at"]),flush=True)

if __name__=="__main__":
    main()
