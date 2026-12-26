"""Standalone Inventory V1.

Authoritative physical inbound evidence = signed PO Receiving, NEVER invoice/OCR.
Products are provisional commercial identities keyed by Supplier+SKU+purchase unit,
or Supplier+normalized description+purchase unit when SKU is absent. No fuzzy
merging, recipe binding, inferred pack conversions, or Bank dependencies.

A strongly-consistent LOCATION ledger derives receipts-to-date balances.
These are *recorded inbound quantities*, not certified on-hand inventory
until opening balances, stock counts and outflows are introduced later.
"""
from __future__ import annotations
import hashlib
import os
import uuid
from collections import defaultdict
from decimal import Decimal
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain import norm
from store import now


def decimal_text(q):
    return format(Decimal(str(q)), "f")


class InventoryRepository:
    def __init__(self, store, *, table_name=None, allow_shared_test_table=False):
        self.store=store
        name=table_name or os.environ.get("PURCHASING_INVENTORY_TABLE")
        if not name and allow_shared_test_table:
            name=store.name
        if not name:
            raise RuntimeError("PURCHASING_INVENTORY_TABLE is required: never write Inventory to Purchasing by default")
        self.name=name
        self.table=store.ddb.Table(name)
        self.client=store.client

    def _item(self, row):
        return self.store._item(row)

    def _transact(self, actions):
        return self.store._transact(actions)

    def product(self, product_id):
        return self.table.get_item(Key={"pk":"PRODUCT#"+product_id,"sk":"META"},ConsistentRead=True).get("Item")

    def products(self, maximum=1000):
        records=[]
        response=self.table.query(IndexName="by_kind",
           KeyConditionExpression=Key("gpk").eq("PRODUCT"),Limit=min(maximum,100))
        records.extend(response.get("Items",[]))
        while response.get("LastEvaluatedKey") and len(records)<maximum:
            response=self.table.query(IndexName="by_kind",KeyConditionExpression=Key("gpk").eq("PRODUCT"),
                ExclusiveStartKey=response["LastEvaluatedKey"],Limit=min(100,maximum-len(records)))
            records.extend(response.get("Items",[]))
        return records

    @staticmethod
    def source_key(supplier_id, line):
        sku=norm(line.get("sku"))
        name=norm(line.get("description"))
        unit=norm(line.get("unit") or "ea")
        if not name or not unit:
            raise ValueError("A product needs an identifiable name and purchase unit")
        basis=("SKU:"+sku if sku else "DESCRIPTION:"+name)
        return hashlib.sha256((supplier_id+"\0"+basis+"\0"+unit).encode()).hexdigest()

    def ensure_supplier_product(self, supplier_id, line, actor):
        """Returns provisional Inventory product, creates only an exact supplier identity.

        An unmatched supplier product is not assumed to equal a Kitchen ingredient.
        """
        if not self.store.supplier(supplier_id):
            raise ValueError("Supplier identity no longer exists")
        key=self.source_key(supplier_id,line)
        claim_key={"pk":"SOURCEKEY#"+key,"sk":"META"}
        claim=self.table.get_item(Key=claim_key,ConsistentRead=True).get("Item")
        if claim:
            product=self.product(claim["product_id"])
            if not product: raise RuntimeError("Dangling Inventory supplier product identity")
            return product
        uid=uuid.uuid4().hex
        product={
            "pk":"PRODUCT#"+uid,"sk":"META","id":uid,
            "gpk":"PRODUCT","gsk":norm(line["description"])+"#"+uid,
            "name":line["description"],"purchase_unit":line.get("unit") or "ea",
            "supplier_id":supplier_id,"supplier_code":line.get("sku") or "",
            "identity_key":key,"identity_status":"UNMAPPED_TO_KITCHEN",
            "created_at":now(),"created_by":actor,
        }
        unique={**claim_key,"product_id":uid,"supplier_id":supplier_id}
        try:
            self._transact([
                {"Put":{"TableName":self.name,"Item":self._item(product),
                        "ConditionExpression":"attribute_not_exists(pk)"}},
                {"Put":{"TableName":self.name,"Item":self._item(unique),
                        "ConditionExpression":"attribute_not_exists(pk)"}},
            ])
            return product
        except ValueError:
            # A second operator may have created the identical Supplier+SKU+unit.
            claim=self.table.get_item(Key=claim_key,ConsistentRead=True).get("Item")
            if claim:
                product=self.product(claim["product_id"])
                if product: return product
            raise

    def postings(self, location_id, limit=3000):
        """Strongly consistent query on ledger primary key, not eventual GSI."""
        records=[]
        response=self.table.query(
            KeyConditionExpression=Key("pk").eq("LOCATION#"+location_id)
              & Key("sk").begins_with("STOCK#"),
            ConsistentRead=True,ScanIndexForward=True,Limit=min(limit,100))
        records.extend(response.get("Items",[]))
        while response.get("LastEvaluatedKey") and len(records)<limit:
            response=self.table.query(
                KeyConditionExpression=Key("pk").eq("LOCATION#"+location_id)
                  & Key("sk").begins_with("STOCK#"),
                ConsistentRead=True,ScanIndexForward=True,
                ExclusiveStartKey=response["LastEvaluatedKey"],
                Limit=min(100,limit-len(records)))
            records.extend(response.get("Items",[]))
        if response.get("LastEvaluatedKey"):
            raise RuntimeError("Inventory ledger exceeds V1 page limit; cannot calculate a partial balance")
        return records

    def balances(self, location_id):
        total=defaultdict(lambda: Decimal("0"))
        for movement in self.postings(location_id):
            for line in movement.get("entries",[]):
                product_id=line["product_id"]
                qty=Decimal(str(line["accepted"]))
                if qty<0:raise RuntimeError("Negative inbound Inventory posting")
                total[product_id]+=qty
        rows=[]
        for pid,qty in total.items():
            product=self.product(pid)
            if not product:
                raise RuntimeError("Inventory movement references missing product")
            rows.append({"product_id":pid,"name":product["name"],
                         "unit":product["purchase_unit"],"supplier_id":product["supplier_id"],
                         "supplier_code":product.get("supplier_code",""),
                         "accepted_total":decimal_text(qty)})
        return sorted(rows,key=lambda x:(x["name"].casefold(),x["product_id"]))

    def summary(self):
        output=[]
        for loc in self.store.locations():
            records=self.postings(loc["id"])
            output.append({"location":loc,"movements":len(records),
                           "lines":self.balances(loc["id"])})
        return output
