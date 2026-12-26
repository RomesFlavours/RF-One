"""Staging-only live Purchasing PO->Receiving->Inventory smoke using synthetic QA goods.

Never uses real PO, real delivery, invoices, Kitchen, Bank, or production data.
"""
from __future__ import annotations
import json
import os
import re
import sys
import uuid
from pathlib import Path
from urllib.parse import urljoin,urlparse
import boto3
import requests

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from store import Store
from purchase_orders import PORepository
from inventory import InventoryRepository
from po_receiving import ReceivingRepository

BASE="https://mcyz6c2vdh.us-east-1.awsapprunner.com"
PURCHASE_TABLE="rfone-purchasing-standalone-staging"
INVENTORY_TABLE="rfone-inventory-standalone-staging"
BUCKET="rfone-staging-purchasing-v1-418674484214"


def require(value,desc):
    if not value:raise AssertionError(desc)
    print("PASS",desc,flush=True)


def csrf(html):
    m=re.search(r'name="csrf" value="([^"]+)"',html)
    require(m is not None,"CSRF token appears")
    return m.group(1)


def main():
    if os.environ.get("RFONE_PO_INVENTORY_STAGING_SMOKE")!="1":
        raise RuntimeError("Dedicated staging QA opt-in is mandatory")
    os.environ.update(PURCHASING_TABLE=PURCHASE_TABLE,
                      PURCHASING_INVENTORY_TABLE=INVENTORY_TABLE,
                      PURCHASING_BUCKET=BUCKET)
    credentials=json.loads(boto3.client("secretsmanager",region_name="us-east-1")
                          .get_secret_value(SecretId="rfone/staging/uat-login")["SecretString"])
    store=Store()
    repo=PORepository(store)
    inventory=InventoryRepository(store)
    receiving=ReceivingRepository(store,inventory)
    supplier=next((s for s in store.suppliers() if s["name"]=="TEST SUPPLIER FOR STANDALONE"),None)
    company=next((c for c in store.companies() if c["name"]=="Angeli e Demoni LLC"),None)
    site=next((l for l in store.locations() if l["name"]=="Winter Park - QA synthetic receiving"),None)
    require(supplier and company and site and site["company_id"]==company["id"],
            "Previously established isolated QA supplier/legal buyer/site present")
    browser=requests.Session()
    require(browser.get(BASE+"/health",timeout=15).status_code==200,"Standalone Purchasing AWS health")
    login=browser.get(BASE+"/login",timeout=15)
    response=browser.post(BASE+"/login",data={
        "csrf":csrf(login.text),"username":credentials["username"],
        "password":credentials["password"]},allow_redirects=False,timeout=15)
    require(response.status_code in (302,303),"Stage QA login authenticated")
    inventory_page=browser.get(BASE+"/inventory",timeout=15)
    require(inventory_page.status_code==200 and "Recorded inbound" in inventory_page.text,
            "Inventory page live and identifies receipts-to-date, not current on hand")
    screen=browser.get(BASE+"/purchase-orders/new",timeout=15)
    require(screen.status_code==200 and "po-add-bottom" in screen.text,
            "Tablet PO editor live")
    fake="QA-INVENTORY-"+uuid.uuid4().hex[:7].upper()
    data={
        "csrf":csrf(screen.text),"supplier_id":supplier["id"],
        "company_id":company["id"],"location_id":site["id"],
        "expected_date":"2027-01-10","buyer_reference":fake,
        "supplier_note":"SYNTHETIC QA: NO EXTERNAL SUPPLIER DELIVERY",
        "internal_note":"QA TEST ONLY - NO REAL PHYSICAL DELIVERY",
        "line_description[]":["QA Mozzarella test stock","QA Flour test stock"],
        "line_sku[]":[fake+"-MZ",fake+"-FL"],
        "line_quantity[]":["10","2"],
        "line_unit[]":["case","bag"],
        "line_unit_price[]":["12.50","20.00"],
        "line_notes[]":["SYNTHETIC","SYNTHETIC"],
        "action":"save",
    }
    created=browser.post(BASE+"/purchase-orders",data=data,allow_redirects=False,timeout=20)
    require(created.status_code in (302,303),"Synthetic QA PO draft created")
    url=urljoin(BASE,created.headers["Location"])
    po_id=urlparse(url).path.rsplit("/",1)[-1]
    require(bool(re.fullmatch("[0-9a-f-]{36}",po_id)),"Real PO UUID returned")
    po=repo.get(po_id)
    require(po and po["status"]=="DRAFT" and len(po["lines"])==2,"Draft persisted with two ordered goods")
    data.update(version=str(po["version"]),action="finalize",
                csrf=csrf(browser.get(url,timeout=15).text))
    fin=browser.post(url,data=data,allow_redirects=False,timeout=20)
    require(fin.status_code in (302,303),"PO finalized before physical receiving")
    po=repo.get(po_id)
    require(po["status"]=="FINALIZED","Finalized PO is immutable")
    form=browser.get(url+"/receive",timeout=15)
    require(form.status_code==200 and "Delivered NOW" in form.text and
           "Inventory" in form.text and "Received NOW" not in form.text,
           "PO-only tablet Receiving form with blank delivered quantities")
    token=re.search(r'name="delivery_token" value="([^"]+)"',form.text)
    require(token is not None,"Unique delivery token available")
    first={
        "csrf":csrf(form.text),"delivery_token":token.group(1),
        "po_version":str(po["version"]),"location_id":site["id"],
        "received_0":"7","damaged_0":"0","note_0":"QA TEST: 3 cases missing",
        "received_1":"2","damaged_1":"0","note_1":"",
        "notes":"SYNTHETIC QA RECEIPT; NO REAL DELIVERY",
    }
    response=browser.post(url+"/receive",data=first,allow_redirects=False,timeout=20)
    require(response.status_code in (302,303),"First partial delivery signed")
    po=repo.get(po_id)
    require(po["receiving_status"]=="PARTIAL" and po["alert_open"],
            "Receiving partial and Purchasing Manager shortage alert opened")
    outstanding=receiving.alert(po_id)
    require(outstanding and outstanding["assigned_role"]=="PURCHASING_MANAGER"
            and outstanding["issues"][0]["type"]=="MISSING",
            "Persistent shortage alert addresses Purchasing Manager")
    before={x["supplier_code"]:x["accepted_total"] for x in inventory.balances(site["id"])}
    require(before.get(fake+"-MZ")=="7" and before.get(fake+"-FL")=="2",
            "Inventory ledger only has seven and two accepted units")
    n=len(inventory.postings(site["id"]))
    duplicate=browser.post(url+"/receive",data=first,allow_redirects=False,timeout=15)
    require(duplicate.status_code==422 and len(inventory.postings(site["id"]))==n,
            "Replayed signed delivery cannot double-post Inventory")
    second_form=browser.get(url+"/receive",timeout=15)
    token2=re.search(r'name="delivery_token" value="([^"]+)"',second_form.text)
    require(token2 is not None,"Second delivery gets independent token")
    second={
        "csrf":csrf(second_form.text),"delivery_token":token2.group(1),
        "po_version":str(po["version"]),"location_id":site["id"],
        "received_0":"3","damaged_0":"0","note_0":"",
        "received_1":"0","damaged_1":"0","note_1":"",
        "notes":"SYNTHETIC QA SECOND DELIVERY",
    }
    final=browser.post(url+"/receive",data=second,allow_redirects=False,timeout=20)
    require(final.status_code in (302,303),"Second partial-delivery completion signed")
    po=repo.get(po_id)
    require(po["receiving_status"]=="COMPLETE" and not po["alert_open"],
            "PO fully received and Purchasing shortage alert resolved")
    after={x["supplier_code"]:x["accepted_total"] for x in inventory.balances(site["id"])}
    require(after.get(fake+"-MZ")=="10" and after.get(fake+"-FL")=="2",
            "Inventory accepted totals are ten and two, not the original invoice")
    require(receiving.alert(po_id)["status"]=="RESOLVED","Alert resolved after actual goods")
    require(len(receiving.deliveries(po_id))==2,"Both signed delivery records preserved")
    require(all(row["source"]=="PURCHASE_ORDER_ONLY" for row in receiving.deliveries(po_id)),
            "No invoice or Bank fact was used for stock")
    require(len(inventory.postings(site["id"]))==n+1,"Only two corresponding Inventory postings")
    print("LIVE_PO_FIRST_RECEIVING_INVENTORY_E2E_OK",po_id,fake,flush=True)


if __name__=="__main__":
    main()
