"""Live staging-only Kitchen Item picker smoke.

Uses production Kitchen names only via private read-only S3 reference snapshot.
Creates one explicitly synthetic DRAFT PO. Never places real supplier orders.
"""
import json
import os
import re
from urllib.parse import urljoin, urlparse
import boto3
from boto3.dynamodb.conditions import Key
import requests

BASE="https://mcyz6c2vdh.us-east-1.awsapprunner.com"
STAGE_TABLE="rfone-purchasing-standalone-staging"
BUCKET="rfone-staging-purchasing-v1-418674484214"
CATALOG_KEY="kitchen-reference/private/catalog-v1.json"


def check(condition, text):
    if not condition:raise AssertionError(text)
    print("PASS",text,flush=True)


def get_csrf(document):
    m=re.search(r'name="csrf" value="([^"]+)"',document)
    check(bool(m),"Stage CSRF token provided")
    return m.group(1)


def main():
    if os.environ.get("RFONE_KITCHEN_PO_STAGE_TEST")!="1":
        raise RuntimeError("Live stage QA opt-in not enabled")
    catalog=json.loads(boto3.client("s3",region_name="us-east-1").get_object(
        Bucket=BUCKET,Key=CATALOG_KEY)["Body"].read())
    components={x["name"]:x for x in catalog["components"] if not x.get("archived")}
    dishes={x["name"]:x for x in catalog["dishes"]}
    check(len(components)>50 and len(dishes)>50,"Nonempty actual Kitchen catalog synchronized")
    ingredient=components["Arugula"]
    other=components["Almonds"]
    dish=dishes["Cannoli"]
    creds=json.loads(boto3.client("secretsmanager",region_name="us-east-1")
                     .get_secret_value(SecretId="rfone/staging/uat-login")["SecretString"])
    table=boto3.resource("dynamodb",region_name="us-east-1").Table(STAGE_TABLE)
    def records(kind):
        r=table.query(IndexName="by_kind",KeyConditionExpression=
            Key("gpk").eq(kind),Limit=200)
        return r.get("Items",[])
    vendors=records("SUPPLIER");buyers=records("COMPANY");sites=records("LOCATION")
    vendor=next(x for x in vendors if x["name"]=="TEST SUPPLIER FOR STANDALONE")
    buyer=next(x for x in buyers if x["name"]=="Angeli e Demoni LLC")
    site=next(x for x in sites if x["name"]=="Winter Park - QA synthetic receiving")
    browser=requests.Session()
    page=browser.get(BASE+"/login",timeout=20)
    r=browser.post(BASE+"/login",data={"csrf":get_csrf(page.text),
          "username":creds["username"],"password":creds["password"]},
          allow_redirects=False,timeout=20)
    check(r.status_code in (302,303),"Standalone staging owner authentication succeeds")
    editor=browser.get(BASE+"/purchase-orders/new",timeout=20)
    check(editor.status_code==200,"Purchase Order tablet page is available")
    for name in ("Arugula","Almonds"):
        check(name in editor.text,"Actual Kitchen COMPONENT label rendered: "+name)
    check('data-kind="DISH"' not in editor.text and
          'data-id="'+str(dish["id"])+'"' not in editor.text,
          "Menu DISH is excluded from Kitchen purchasing picker")
    check('po-kitchen-modal' in editor.text and 'po-kitchen-choose' in editor.text,
          "Touch-first Kitchen Item chooser rendered")
    for asset in ("/static/po-kitchen-items.js","/static/po-kitchen-items.css"):
        resp=browser.get(BASE+asset,timeout=20)
        check(resp.status_code==200 and len(resp.content)>200,
              "Live tablet Kitchen picker asset: "+asset)
    form={
      "csrf":get_csrf(editor.text),
      "supplier_id":vendor["id"],
      "company_id":buyer["id"],
      "location_id":site["id"],
      "buyer_reference":"QA-KITCHEN-ITEMS-NO-SUPPLIER-SEND",
      "supplier_note":"SYNTHETIC STAGING TEST - DO NOT ORDER",
      "internal_note":"Read-only Kitchen names verified, no vendor product match",
      "line_description[]":["Arugula","Almonds"],
      "line_kitchen_kind[]":["COMPONENT","COMPONENT"],
      "line_kitchen_id[]":[str(ingredient["id"]),str(other["id"])],
      "line_sku[]":["",""],
      "line_quantity[]":["1","2"],
      "line_unit[]":["case","ea"],
      "line_unit_price[]":["",""],
      "line_notes[]":["QA only, vendor pack unverified","QA only, Kitchen component only"],
    }
    spoof={**form,
           "line_description[]":["Arugula","Cannoli"],
           "line_kitchen_kind[]":["COMPONENT","DISH"],
           "line_kitchen_id[]":[str(ingredient["id"]),str(dish["id"])]}
    rejected=browser.post(BASE+"/purchase-orders",data=spoof,
                          allow_redirects=False,timeout=20)
    check(rejected.status_code==422,
          "A crafted PO that tries to order a finished dish is rejected")
    r=browser.post(BASE+"/purchase-orders",data=form,allow_redirects=False,timeout=20)
    check(r.status_code in (302,303),"Kitchen-based synthetic PO DRAFT created")
    doc=urlparse(urljoin(BASE,r.headers.get("Location",""))).path.rsplit("/",1)[-1]
    check(bool(re.fullmatch(r"[0-9a-f-]{36}",doc)),"Order has canonical UUID")
    d=table.get_item(Key={"pk":"PO#"+doc,"sk":"META"},ConsistentRead=True)["Item"]
    check(d["status"]=="DRAFT","QA PO remains draft, never sent to supplier")
    lines=d["lines"]
    check([(x["kitchen_kind"],x["kitchen_id"],x["kitchen_name"]) for x in lines]==[
         ("COMPONENT",str(ingredient["id"]),"Arugula"),("COMPONENT",str(other["id"]),"Almonds")],
         "Exact Kitchen stable IDs/names persisted in PO")
    check(all(not x.get("sku") for x in lines),"No supplier SKU was invented by Kitchen selection")
    check(len(lines)==2 and lines[0]["quantity"]=="1" and lines[1]["quantity"]=="2",
          "PO quantities retained without vendor pack conversion")
    detail=browser.get(BASE+"/purchase-orders/"+doc,timeout=20)
    check(detail.status_code==200 and "Arugula" in detail.text and "Almonds" in detail.text,
          "Saved Kitchen selections survive page reload")
    print("KITCHEN_ITEMS_PO_LIVE_STAGE_OK",doc,len(components),len(dishes),flush=True)


if __name__=="__main__":
    main()
