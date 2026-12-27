"""Authenticated AWS STAGING-only Supplier Products -> Planner E2E.

Uses an unmistakable synthetic invoice with a unique QA vendor SKU.
All QA records are removed in a guarded finally block. No Kitchen, Bank,
production, Purchase Order, Receiving, or Inventory mutations.
"""
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import boto3
import requests
from boto3.dynamodb.conditions import Key
from store import Store,now
from supplier_invoice_catalog import SupplierInvoiceCatalog,identity,product_key
from quick_planning import QuickPlanningRepository
from domain import commercial_hash

URL="https://mcyz6c2vdh.us-east-1.awsapprunner.com"
STAGE="rfone-purchasing-standalone-staging"
BUCKET="rfone-staging-purchasing-v1-418674484214"


def check(flag,description):
    if not flag:raise AssertionError(description)
    print("PASS",description,flush=True)


def csrf(html):
    m=re.search(r'name="csrf" value="([^"]+)"',html)
    check(m is not None,"Form CSRF present")
    return m.group(1)


def main():
    if os.environ.get("RFONE_VERIFIED_INVOICE_CATALOG_QA")!="1":
        raise RuntimeError("Explicit stage-only synthetic test flag required")
    os.environ.update(PURCHASING_TABLE=STAGE,
                      PURCHASING_INVENTORY_TABLE="rfone-inventory-standalone-staging",
                      PURCHASING_BUCKET=BUCKET)
    repo=Store();catalog=SupplierInvoiceCatalog(repo)
    suffix=uuid.uuid4().hex[:11].upper()
    sku="QA-INV-"+suffix
    supplier=next(x for x in repo.suppliers() if x["name"]=="TEST SUPPLIER FOR STANDALONE")
    company=next(x for x in repo.companies() if x["name"]=="Angeli e Demoni LLC")
    site=next(x for x in repo.locations() if x["name"]=="Winter Park - QA synthetic receiving")
    kitchen=json.loads(repo.s3.get_object(Bucket=BUCKET,
      Key="kitchen-reference/private/catalog-v1.json")["Body"].read())
    ingredient=next(x for x in kitchen["components"] if x["name"]=="Arugula")
    second_ingredient=next(x for x in kitchen["components"] if x["name"]=="Almonds")
    itemid=str(ingredient["id"])
    uuids=[];invoice_ids=[];commercial_keys=[]
    client=requests.Session()
    creds=json.loads(boto3.client("secretsmanager",region_name="us-east-1")
        .get_secret_value(SecretId="rfone/staging/uat-login")["SecretString"])
    login=client.get(URL+"/login",timeout=20)
    accepted=client.post(URL+"/login",data={"csrf":csrf(login.text),
        "username":creds["username"],"password":creds["password"]},
        allow_redirects=False,timeout=20)
    check(accepted.status_code in (302,303),"Purchasing staging login")
    before=QuickPlanningRepository(repo).index()
    check(any(x["name"]=="Almonds" for x in before),
        "Never-purchased Kitchen ingredients remain visible in Planner")

    def add_invoice(invoice_date,number,price,pack):
        invoice_id=str(uuid.uuid4())
        invoice_ids.append(invoice_id)
        raw=now()
        doc={"pk":"INVOICE#"+invoice_id,"sk":"META","id":invoice_id,
             "gpk":"INVOICE","gsk":raw+"#"+invoice_id,
             "version":1,"status":"ACQUIRED",
             "channel":"SYNTHETIC_QA_NO_REAL_INVOICE",
             "created_at":raw,"created_by":"stage-owner",
             "files":[],"source_digest":"QA-"+suffix+"-"+number}
        repo._put_unique(doc)
        verified_line={"index":0,"description":"QA ONLY ARUGULA, NOT REAL GOODS",
            "kind":"PRODUCT","source_item_code":sku,"source_pack_size":pack,
            "unit":"case","quantity":"2","unit_price":price,
            "amount":str(float(price)*2)}
        confirmed={"supplier_id":supplier["id"],"company_id":company["id"],
          "location_id":site["id"],
          "header":{"invoice_number":number,"invoice_date":invoice_date,
                    "total":str(float(price)*2)},
          "lines":[verified_line]}
        commercial_keys.append("COMMERCIAL#"+commercial_hash(supplier["id"],
                                                   company["id"],confirmed["header"]))
        signed=repo.verify(invoice_id,"VERIFIED",confirmed,"stage-owner")
        projected=catalog.ingest_verified(signed)
        check(projected["indexed_products"]==1,
              "Signed synthetic invoice indexed as one product line")
        return invoice_id,verified_line

    def entries_for(pk):
        result=repo.table.query(KeyConditionExpression=Key("pk").eq(pk),ConsistentRead=True)
        records=list(result.get("Items",[]))
        while result.get("LastEvaluatedKey"):
            result=repo.table.query(KeyConditionExpression=Key("pk").eq(pk),
                        ExclusiveStartKey=result["LastEvaluatedKey"],ConsistentRead=True)
            records.extend(result.get("Items",[]))
        return records

    try:
        old_id,line=add_invoice("2026-12-24","QA-OLD-"+suffix,"12.00","5 kg / case")
        uid=identity(supplier["id"],line)
        check(uid is not None and len(uid)==32,"Unique commercial product identity")
        productpk=product_key(supplier["id"],uid)
        uuids.append(uid)
        unmatched=catalog.profile(supplier["id"],uid)
        check(unmatched and unmatched.get("gpk")=="UNMATCHED_INVOICE_PRODUCT",
              "Unmapped invoice item not auto-attached to Kitchen")
        first=client.get(URL+"/supplier-products",timeout=20)
        check(first.status_code==200,"Supplier Products review screen opens")
        check("QA ONLY ARUGULA" in first.text,
              "New verified vendor line appears in unmatched queue")
        # Explicit signed human mapping through actual HTTP route.
        post=client.post(URL+"/supplier-products/"+supplier["id"]+"/"+uid+"/match",
             data={"csrf":csrf(first.text),"kitchen_id":itemid,"reason":""},
             allow_redirects=False,timeout=20)
        check(post.status_code in (302,303),"Kitchen component match accepted through HTTP")
        check(catalog.profile(supplier["id"],uid).get("kitchen_id")==itemid,
              "Mapping persisted for verified supplier SKU")
        newer_id,_=add_invoice("2026-12-26","QA-NEW-"+suffix,"14.00","4 x 1.25 kg")
        profile=catalog.profile(supplier["id"],uid)
        check(profile["last_price"]=="14.00" and
              profile["last_pack_size"]=="4 x 1.25 kg",
              "More recent verified invoice updates price and pack")
        check(profile["kitchen_id"]==itemid,
              "Explicit Kitchen match survives subsequent invoice")
        check(len(catalog.line_history(supplier["id"],uid))==2,
              "Older signed invoice line history retained")
        response=client.get(URL+"/purchase-planning",timeout=20)
        check(response.status_code==200,"Kitchen-first Planner renders")
        match=re.search(r'<script[^>]*id="qp-seed"[^>]*>(.*?)</script>',response.text,re.S)
        check(match is not None,"Planner server supplies source-enriched Kitchen item list")
        data=json.loads(match.group(1))
        arugula=next(x for x in data if x["kind"]=="COMPONENT" and x["id"]==itemid)
        check(arugula["price"]=="14.00" and
              arugula["packaging"]["pack_size"]=="4 x 1.25 kg" and
              arugula["price_source"]=="VERIFIED_INVOICE",
              "Planner reads only most recent signed invoice commercial facts")
        other=next(x for x in data if x["kind"]=="COMPONENT"
                   and x["id"]==str(second_ingredient["id"]))
        check(other.get("price") is None,
              "Unpurchased ingredient still appears with empty price")
        info=client.get(URL+"/purchase-planning/item/COMPONENT/"+itemid+"/info",timeout=20)
        check(info.status_code==200 and info.json()["preferred"]["price_invoice_number"]=="QA-NEW-"+suffix,
              "Info retains source invoice number and date")
        check(len(catalog.history_summary(supplier["id"],uid))==2,
              "Original invoice rows can be recovered from product history")
        print("VERIFIED_INVOICE_TO_KITCHEN_TO_PLANNER_STAGE_PASS",
               sku,itemid,flush=True)
    finally:
        # Remove strictly QA-owned records, not a single operator record.
        all_keys=[]
        for uid in uuids:
            pk=product_key(supplier["id"],uid)
            for item in entries_for(pk):
                all_keys.append({"pk":item["pk"],"sk":item["sk"]})
        for invoiceid in invoice_ids:
            for item in entries_for("INVOICE#"+invoiceid):
                all_keys.append({"pk":item["pk"],"sk":item["sk"]})
        for commercial in commercial_keys:
            item=repo.table.get_item(Key={"pk":commercial,"sk":"META"},ConsistentRead=True).get("Item")
            if item and item.get("invoice_id") in invoice_ids:
                all_keys.append({"pk":commercial,"sk":"META"})
        for row in all_keys:
            # Unique invoice UUID and QA SKU isolate this cleanup from live business records.
            repo.table.delete_item(Key=row)
        print("STAGING_QA_RECORDS_CLEANED",len(all_keys),flush=True)

if __name__=="__main__":
    main()
