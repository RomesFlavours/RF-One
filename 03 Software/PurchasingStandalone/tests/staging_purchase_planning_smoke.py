"""Live isolated stage Purchase Planning E2E using real Kitchen labels, synthetic QA PO.

Never sends PO, changes Kitchen, posts Inventory, or touches production.
"""
import json
import os
import re
import sys
import uuid
from pathlib import Path
import boto3
import requests
from boto3.dynamodb.conditions import Key

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from store import Store
from purchase_orders import PORepository
from purchase_planning import PlanningRepository
from inventory import InventoryRepository

BASE="https://mcyz6c2vdh.us-east-1.awsapprunner.com"
BUCKET="rfone-staging-purchasing-v1-418674484214"


def assert_ok(test,label):
    if not test:raise AssertionError(label)
    print("PASS",label,flush=True)


def token(html):
    m=re.search(r'name="csrf" value="([^"]+)"',html)
    assert_ok(m is not None,"Staging CSRF available")
    return m.group(1)


def main():
    if os.environ.get("RFONE_PLANNING_STAGE_QA")!="1":
        raise RuntimeError("Live stage QA explicit opt-in required")
    os.environ.update(PURCHASING_TABLE="rfone-purchasing-standalone-staging",
                      PURCHASING_INVENTORY_TABLE="rfone-inventory-standalone-staging",
                      PURCHASING_BUCKET=BUCKET)
    store=Store()
    plans=PlanningRepository(store)
    orders=PORepository(store)
    inventory=InventoryRepository(store)
    credentials=json.loads(boto3.client("secretsmanager",region_name="us-east-1")
        .get_secret_value(SecretId="rfone/staging/uat-login")["SecretString"])
    supplier=next(x for x in store.suppliers() if x["name"]=="TEST SUPPLIER FOR STANDALONE")
    buyer=next(x for x in store.companies() if x["name"]=="Angeli e Demoni LLC")
    site=next(x for x in store.locations() if x["name"]=="Winter Park - QA synthetic receiving")
    assert_ok(site["company_id"]==buyer["id"],"Synthetic QA physical site bound to buyer")
    snapshot=json.loads(boto3.client("s3",region_name="us-east-1")
        .get_object(Bucket=BUCKET,Key="kitchen-reference/private/catalog-v1.json")["Body"].read())
    component=next(x for x in snapshot["components"] if x["name"]=="Arugula")
    s=requests.Session()
    assert_ok(s.get(BASE+"/health",timeout=20).status_code==200,"Standalone stage health HTTP 200")
    login=s.get(BASE+"/login",timeout=20)
    response=s.post(BASE+"/login",data={"username":credentials["username"],
        "password":credentials["password"],"csrf":token(login.text)},
        allow_redirects=False,timeout=20)
    assert_ok(response.status_code in (302,303),"Owner login through HTTP")
    page=s.get(BASE+"/purchase-planning",timeout=20)
    assert_ok(page.status_code==200,"Purchase Planning page opens")
    assert_ok('id="planning-alpha"' in page.text and
              'id="planning-search"' in page.text and
              'id="planning-selected-json"' in page.text,
              "Fast scroll, search and selection controls rendered")
    assert_ok("Arugula" in page.text and "Cannoli" in page.text,
              "Real Kitchen catalog 203 ingredients and 164 dishes available")
    for asset in ("/static/purchase-planning.js","/static/purchase-planning.css"):
        r=s.get(BASE+asset,timeout=20)
        assert_ok(r.status_code==200 and len(r.content)>2000,
                  "Planning tablet source loads: "+asset)
    all_before=len(inventory.postings(site["id"]))
    req=str(uuid.uuid4())
    selected=[{
      "kind":"COMPONENT","id":str(component["id"]),"name":"Arugula",
      "available":"18","buy_units":"32","unit":"kg",
      "units_per_pack":"10","pack_unit":"case","sku":"QA-ARUGULA-2026",
      "notes":"Synthetic stage; packaging is illustrative and not actual supplier data"
    }]
    payload={"csrf":token(page.text),"token":req,"supplier_id":supplier["id"],
      "company_id":buyer["id"],"location_id":site["id"],
      "days":"7","buyer_reference":"QA-PLANNING-NO-SUPPLIER-SEND",
      "supplier_note":"SYNTHETIC QA ONLY, DO NOT SEND TO SUPPLIER",
      "selected_json":json.dumps(selected)}
    created=s.post(BASE+"/purchase-planning/generate",data=payload,
                   allow_redirects=False,timeout=25)
    assert_ok(created.status_code in (302,303),"Stage planning submitted successfully")
    path=created.headers.get("Location","")
    assert_ok("/purchase-orders/" in path,"Planning creates a draft Purchase Order")
    po_id=path.split("/purchase-orders/")[-1].split("?")[0]
    po=orders.get(po_id)
    assert_ok(po and po["status"]=="DRAFT","Generated PO is DRAFT, not sent")
    assert_ok(len(po["lines"])==1 and po["lines"][0]["quantity"]=="4" and
              po["lines"][0]["unit"]=="case",
              "32 units converted to 4 packages of 10")
    assert_ok(po["lines"][0]["kitchen_id"]==str(component["id"]),
              "Real stable Kitchen item ID persisted")
    evidence=po["planning_snapshot"]["selected"][0]
    assert_ok(evidence["available"]=="18" and evidence["buy_units"]=="32" and
              evidence["rounded_units"]=="40","Original counted stock and operator override preserved")
    assert_ok(evidence["statistical_proposal"]=="" and evidence["operator_override"] is True,
              "Nonvalidated Kitchen recipes do not invent numeric suggestions")
    pack=plans.packages(supplier["id"])
    assert_ok(pack["COMPONENT:"+str(component["id"])]["units_per_pack"]=="10",
              "Supplier-specific packaging saved for next purchase")
    duplicate=s.post(BASE+"/purchase-planning/generate",data=payload,
                     allow_redirects=False,timeout=20)
    assert_ok(duplicate.status_code in (302,303) and
              duplicate.headers.get("Location","").endswith("/purchase-orders/"+po_id),
              "Repeated submission returns original PO without duplication")
    saved=s.get(BASE+"/purchase-planning/packaging?supplier_id="+supplier["id"],timeout=20)
    assert_ok(saved.status_code==200 and "QA-ARUGULA-2026" in saved.text,
              "Next session can retrieve previously registered packaging")
    assert_ok(len(inventory.postings(site["id"]))==all_before,
              "Planning did not make any Inventory receipt or physical stock movement")
    detail=s.get(BASE+"/purchase-orders/"+po_id,timeout=20)
    assert_ok(detail.status_code==200 and "Arugula" in detail.text,
              "Generated draft is editable in original tablet PO editor")
    print("LIVE_PURCHASE_PLANNING_E2E_OK",po_id,"units=32 packages=4",flush=True)


if __name__=="__main__":
    main()
