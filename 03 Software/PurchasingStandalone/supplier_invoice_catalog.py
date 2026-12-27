"""Commercial Supplier Product catalog learned EXCLUSIVELY from human-verified invoices.

Ground-truth ownership:
  Kitchen COMPONENT -> list of things we may buy (never from invoices).
  Verified invoice line -> vendor code, vendor description, unit, pack, price.
  Explicit human match -> Supplier Product ↔ Kitchen COMPONENT.
  PO is NEVER a price or pack source; Receiving alone affects Inventory.

Verified invoice line materialization is idempotent, ledger-backed and can
be retried independently of the original signed invoice review.
"""
from __future__ import annotations

import hashlib
import uuid
from decimal import Decimal, InvalidOperation
from boto3.dynamodb.conditions import Key
from kitchen_items_connector import read_catalog,resolve_catalog_item
from domain import norm
from store import now

UNMATCHED="UNMATCHED_INVOICE_PRODUCT"
MATCHED="MATCHED_INVOICE_PRODUCT"
MAX_PROFILES=10000
MAX_INVOICE_LINES=500

def identity(supplier_id,line):
    """Exact vendor SKU when present, otherwise exact description+unit.

    No fuzzy equivalence and no inferred matching across suppliers.
    """
    if str(line.get("kind") or "").upper()!="PRODUCT":
        return None
    code=norm(str(line.get("source_item_code") or ""))
    description=norm(str(line.get("description") or ""))
    unit=norm(str(line.get("unit") or ""))
    if not description:return None
    source="SKU:"+code if code else "DESC:"+description+"|UNIT:"+unit
    return hashlib.sha256((str(supplier_id)+"\0"+source).encode("utf-8")).hexdigest()[:32]

def money(value):
    """Store quoted invoice unit price as signed human-confirmed money string."""
    if value is None or str(value).strip()=="":return None
    try:
        amount=Decimal(str(value))
        if not amount.is_finite() or amount<0 or amount>Decimal("100000000"):
            return None
        return format(amount.quantize(Decimal(".01")),"f")
    except (ValueError,InvalidOperation):
        return None

def product_key(supplier_id,uid):
    if not supplier_id or len(uid)!=32 or any(c not in "0123456789abcdef" for c in uid):
        raise ValueError("Invalid supplier product identity")
    return "VENDORPRODUCT#"+supplier_id+"#"+uid

class SupplierInvoiceCatalog:
    def __init__(self,store):
        self.store=store
        self.table=store.table

    def profile(self,supplier_id,uid):
        pk=product_key(supplier_id,uid)
        return self.table.get_item(Key={"pk":pk,"sk":"META"},ConsistentRead=True).get("Item")

    def line_history(self,supplier_id,uid):
        pk=product_key(supplier_id,uid)
        records=[]
        q={"KeyConditionExpression":Key("pk").eq(pk)&Key("sk").begins_with("INVOICE#"),
           "ConsistentRead":True}
        result=self.table.query(**q)
        records.extend(result.get("Items",[]))
        while result.get("LastEvaluatedKey"):
            result=self.table.query(**{**q,"ExclusiveStartKey":result["LastEvaluatedKey"]})
            records.extend(result.get("Items",[]))
            if len(records)>MAX_PROFILES:raise RuntimeError("Invoice history needs pagination")
        return records

    def indexed(self,invoice_id):
        return self.table.get_item(Key={"pk":"INVOICE#"+invoice_id,"sk":"PRODUCTS_INDEX"},
                                   ConsistentRead=True).get("Item")

    def _all(self,gpk,maximum=MAX_PROFILES):
        records=[]
        q={"IndexName":"by_kind","KeyConditionExpression":Key("gpk").eq(gpk),
           "Limit":min(maximum,100)}
        response=self.table.query(**q)
        records.extend(response.get("Items",[]))
        while response.get("LastEvaluatedKey"):
            if len(records)>=maximum:raise RuntimeError("Supplier products overflow; no partial catalog")
            response=self.table.query(**{**q,"ExclusiveStartKey":response["LastEvaluatedKey"],
                "Limit":min(100,maximum-len(records))})
            records.extend(response.get("Items",[]))
        return records

    def unmatched(self):
        return self._all(UNMATCHED)

    def matched(self):
        return self._all(MATCHED)

    def ingest_verified(self,invoice):
        """Project a VERIFIED invoice with immutable per-line provenance.

        Projection failures must not revoke an already signed commercial
        invoice. POST /supplier-products/sync can safely retry after failure.
        """
        if not invoice or invoice.get("status")!="VERIFIED":
            raise ValueError("Only commercially VERIFIED invoices update supplier prices")
        confirmed=invoice.get("confirmed") or {}
        supplier_id=confirmed.get("supplier_id")
        if not supplier_id or not self.store.supplier(supplier_id):
            raise ValueError("Verified invoice lacks a canonical supplier")
        header=confirmed.get("header") or {}
        date=str(header.get("invoice_date") or "")
        if len(date)!=10:raise ValueError("Verified invoice date missing")
        invoice_id=invoice["id"]
        indexed=0
        for i,line in enumerate(confirmed.get("lines") or []):
            uid=identity(supplier_id,line)
            if not uid:continue
            pk=product_key(supplier_id,uid)
            sk=f"INVOICE#{date}#{invoice_id}#{i:04d}"
            proof={"pk":pk,"sk":sk,"invoice_id":invoice_id,
                   "invoice_number":str(header.get("invoice_number") or ""),
                   "invoice_date":date,"verified_at":str(invoice.get("reviewed_at") or ""),
                   "line_index":i,"supplier_id":supplier_id,
                   "vendor_code":str(line.get("source_item_code") or "").strip()[:100],
                   "vendor_description":str(line.get("description") or "")[:255],
                   "invoice_unit":str(line.get("unit") or "")[:48],
                   "invoice_pack_size":str(line.get("source_pack_size") or "")[:150],
                   "invoice_unit_price":money(line.get("unit_price")),
                   "invoice_quantity":str(line.get("quantity") or "")[:50],
                   "invoice_line_amount":str(line.get("amount") or "")[:60],
                   "verified_source":"VERIFIED_INVOICE","created_at":now()}
            # Strongly-consistent idempotent replay after partial failure.
            existing=self.table.get_item(Key={"pk":pk,"sk":sk},ConsistentRead=True).get("Item")
            if existing:
                indexed+=1;continue
            for attempt in range(5):
                current=self.profile(supplier_id,uid)
                stamp=now()
                latest_key=sk
                fresh=current is None or latest_key>=str(current.get("latest_sort_key") or "")
                profile={
                    **(current or {}),
                    "pk":pk,"sk":"META","uid":uid,"supplier_id":supplier_id,
                    "gpk":(current or {}).get("gpk",UNMATCHED),
                    "gsk":(current or {}).get("gsk",supplier_id+"#"+uid),
                    "version":int((current or {}).get("version",0))+1,
                    "updated_at":stamp,
                    "created_at":(current or {}).get("created_at",stamp),
                }
                if fresh:
                    profile.update({
                        "latest_sort_key":latest_key,"latest_invoice_id":invoice_id,
                        "latest_invoice_date":date,"latest_invoice_number":str(header.get("invoice_number") or ""),
                        "latest_line_index":i,
                        "vendor_code":proof["vendor_code"],
                        "vendor_description":proof["vendor_description"],
                        "invoice_unit":proof["invoice_unit"],
                        "invoice_pack_size":proof["invoice_pack_size"],
                    })
                if proof["invoice_unit_price"] is not None and (
                     not current or sk>=str(current.get("last_price_sort_key") or "")):
                    profile.update({"last_price":proof["invoice_unit_price"],
                                    "last_price_invoice_id":invoice_id,
                                    "last_price_invoice_number":proof["invoice_number"],
                                    "last_price_invoice_date":date,
                                    "last_price_sort_key":sk,
                                    "last_price_unit":proof["invoice_unit"],
                                    "last_price_line_index":i})
                if proof["invoice_pack_size"] and (
                     not current or sk>=str(current.get("last_pack_sort_key") or "")):
                    profile.update({"last_pack_size":proof["invoice_pack_size"],
                                    "last_pack_invoice_id":invoice_id,
                                    "last_pack_invoice_date":date,
                                    "last_pack_sort_key":sk,
                                    "last_pack_unit":proof["invoice_unit"]})
                if proof["invoice_unit"] and (
                     not current or sk>=str(current.get("last_unit_sort_key") or "")):
                    profile.update({"last_unit":proof["invoice_unit"],
                                    "last_unit_invoice_id":invoice_id,
                                    "last_unit_invoice_date":date,
                                    "last_unit_sort_key":sk})
                condition=(
                    {"ConditionExpression":"#v=:old",
                     "ExpressionAttributeNames":{"#v":"version"},
                     "ExpressionAttributeValues":{":old":self.store._serializer.serialize(current["version"])}}
                    if current else {"ConditionExpression":"attribute_not_exists(pk)"})
                try:
                    self.store._transact([
                        {"Put":{"TableName":self.store.name,"Item":self.store._item(proof),
                                "ConditionExpression":"attribute_not_exists(pk)"}},
                        {"Put":{"TableName":self.store.name,"Item":self.store._item(profile),
                                **condition}},
                    ])
                    indexed+=1;break
                except ValueError:
                    if self.table.get_item(Key={"pk":pk,"sk":sk},ConsistentRead=True).get("Item"):
                        indexed+=1;break
                    if attempt==4:raise
        result={"pk":"INVOICE#"+invoice_id,"sk":"PRODUCTS_INDEX",
                "invoice_id":invoice_id,"indexed_products":indexed,
                "source":"VERIFIED_INVOICE_ONLY","indexed_at":now()}
        self.table.put_item(Item=result)
        return result

    def sync_unindexed(self,limit=100):
        invoices=self.store.invoices()
        if len(invoices)>=500:
            raise RuntimeError("Invoice archive exceeds bounded staging sync; pagination required")
        count=0
        for inv in invoices:
            if inv.get("status")=="VERIFIED" and not self.indexed(inv["id"]):
                self.ingest_verified(inv);count+=1
                if count>=limit:break
        return count

    def match(self,supplier_id,uid,kitchen_id,actor,reason=""):
        catalog=read_catalog(self.store)
        item=resolve_catalog_item(catalog,"COMPONENT",str(kitchen_id))
        old=self.profile(supplier_id,uid)
        if not old or not old.get("latest_invoice_id"):
            raise ValueError("A supplier product must originate from a verified invoice")
        if old.get("kitchen_id")==item["id"]:
            return old
        if old.get("kitchen_id") and len(str(reason).strip())<8:
            raise ValueError("Changing a Kitchen association requires a written reason")
        ts=now()
        updated={**old,"gpk":MATCHED,
                 "gsk":item["id"].zfill(10)+"#"+supplier_id+"#"+uid,
                 "kitchen_kind":"COMPONENT","kitchen_id":item["id"],
                 "kitchen_name":item["name"],"matched_by":actor,
                 "matched_at":ts,"mapping_reason":str(reason or "")[:300],
                 "version":int(old.get("version",0))+1,"updated_at":ts}
        audit={"pk":old["pk"],"sk":"MATCH#"+ts+"#"+uuid.uuid4().hex[:8],
               "action":"KITCHEN_COMPONENT_LINKED","from_id":old.get("kitchen_id") or None,
               "to_id":item["id"],"to_name":item["name"],
               "by":actor,"reason":str(reason or "")[:300],"created_at":ts}
        self.store._transact([
            {"Put":{"TableName":self.store.name,"Item":self.store._item(updated),
                    "ConditionExpression":"#v=:v",
                    "ExpressionAttributeNames":{"#v":"version"},
                    "ExpressionAttributeValues":{":v":self.store._serializer.serialize(old["version"])}}},
            {"Put":{"TableName":self.store.name,"Item":self.store._item(audit),
                    "ConditionExpression":"attribute_not_exists(pk)"}},
        ])
        return updated

    def history_summary(self,supplier_id,uid):
        proof=self.line_history(supplier_id,uid)
        return sorted(proof,key=lambda x:x["sk"],reverse=True)
