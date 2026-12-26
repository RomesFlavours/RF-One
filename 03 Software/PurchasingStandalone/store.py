"""Private persistence for Purchasing: one DynamoDB table + one S3 bucket.

No shared database, no RF-One/Bank imports. All financial values are strings
and all state transitions are conditional. No automatic bookkeeping postings.
"""
from __future__ import annotations
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any
import boto3
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError
from domain import norm, source_hash, commercial_hash


def now(): return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, table=None, bucket=None, ddb=None, s3=None):
        self.name = table or os.environ["PURCHASING_TABLE"]
        self.bucket = bucket or os.environ["PURCHASING_BUCKET"]
        self.ddb = ddb or boto3.resource("dynamodb", region_name="us-east-1")
        self.table = self.ddb.Table(self.name)
        self.client = boto3.client("dynamodb", region_name="us-east-1")
        self.s3 = s3 or boto3.client("s3", region_name="us-east-1")
        self._serializer = TypeSerializer()

    def _item(self, item):
        return {k: self._serializer.serialize(v) for k, v in item.items()}

    def _transact(self, operations):
        try: self.client.transact_write_items(TransactItems=operations)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("TransactionCanceledException", "ConditionalCheckFailedException"):
                raise ValueError("Duplicate entry or conflicting concurrent change") from e
            raise

    def _put_unique(self, item):
        try: self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise ValueError("Already exists") from e
            raise

    def _list(self, kind, maximum=250):
        response = self.table.query(IndexName="by_kind", KeyConditionExpression=Key("gpk").eq(kind), Limit=maximum,
                                    ScanIndexForward=True)
        entries = response.get("Items", [])
        while response.get("LastEvaluatedKey") and len(entries) < maximum:
            response = self.table.query(IndexName="by_kind", KeyConditionExpression=Key("gpk").eq(kind),
                                        ExclusiveStartKey=response["LastEvaluatedKey"], Limit=min(100, maximum-len(entries)))
            entries.extend(response.get("Items", []))
        return entries

    def suppliers(self): return self._list("SUPPLIER", 500)
    def companies(self): return self._list("COMPANY", 200)
    def locations(self): return self._list("LOCATION", 200)
    def invoices(self): return list(reversed(self._list("INVOICE", 500)))

    def get(self, kind, identifier):
        return self.table.get_item(Key={"pk": f"{kind}#{identifier}", "sk": "META"}, ConsistentRead=True).get("Item")

    def _event(self, document_id, what, user, notes=""):
        return {"pk": f"INVOICE#{document_id}", "sk": f"EVENT#{now()}#{uuid.uuid4().hex[:8]}",
                "what": what, "actor": user, "notes": notes[:700], "created_at": now()}

    def events(self, identifier):
        return self.table.query(KeyConditionExpression=Key("pk").eq(f"INVOICE#{identifier}") & Key("sk").begins_with("EVENT#"),
                                ConsistentRead=True, ScanIndexForward=False).get("Items", [])

    def supplier(self, id): return self.get("SUPPLIER", id)
    def company(self, id): return self.get("COMPANY", id)
    def location(self, id): return self.get("LOCATION", id)
    def invoice(self, id): return self.get("INVOICE", id)

    def create_supplier(self, name, actor, notes=""):
        name = (name or "").strip(); key = norm(name)
        if len(name) < 3 or len(name) > 255 or not key: raise ValueError("Supplier name required (3–255 characters)")
        id = uuid.uuid4().hex
        item={"pk":f"SUPPLIER#{id}","sk":"META","id":id,"name":name,"norm":key,"gpk":"SUPPLIER","gsk":key,
              "status":"ACTIVE","aliases":[],"version":1,"created_at":now(),"created_by":actor,"notes":notes[:500]}
        claim={"pk":f"SUPPLIERNAME#{key}","sk":"META","supplier_id":id}
        self._transact([{"Put":{"TableName":self.name,"Item":self._item(i),"ConditionExpression":"attribute_not_exists(pk)"}} for i in (item,claim)])
        return item

    def set_supplier_delivery(self, supplier_id, delivery_days, delivery_hours, actor):
        """Operator-confirmed delivery schedule; no invented calendar slots."""
        supplier=self.supplier(supplier_id)
        if not supplier:raise ValueError("Supplier does not exist")
        days=str(delivery_days or "").strip()
        hours=str(delivery_hours or "").strip()
        if len(days)>120 or len(hours)>120:
            raise ValueError("Delivery days/hours exceed 120 characters")
        old_version=int(supplier.get("version",1))
        updated={**supplier,
                 "delivery_days":days,"delivery_hours":hours,
                 "version":old_version+1,"updated_at":now(),"updated_by":actor}
        self._transact([{"Put":{"TableName":self.name,
            "Item":self._item(updated),
            "ConditionExpression":"#v=:old",
            "ExpressionAttributeNames":{"#v":"version"},
            "ExpressionAttributeValues":{":old":self._serializer.serialize(old_version)}}}])
        return updated

    def create_company(self, name, actor):
        name=(name or "").strip(); key=norm(name)
        if len(name) < 3 or len(name) > 255: raise ValueError("Company legal name required")
        id=uuid.uuid4().hex
        item={"pk":f"COMPANY#{id}","sk":"META","id":id,"name":name,"norm":key,"gpk":"COMPANY","gsk":key,
              "created_at":now(),"created_by":actor}
        claim={"pk":f"COMPANYNAME#{key}","sk":"META","company_id":id}
        self._transact([{"Put":{"TableName":self.name,"Item":self._item(i),"ConditionExpression":"attribute_not_exists(pk)"}} for i in (item,claim)])
        return item

    def create_location(self, name, company_id, address, actor):
        if not self.company(company_id):raise ValueError("Choose an existing legal company")
        name=(name or "").strip()
        if not name: raise ValueError("Location name required")
        id=uuid.uuid4().hex
        item={"pk":f"LOCATION#{id}","sk":"META","id":id,"name":name,"company_id":company_id,
              "address":(address or "").strip()[:300],"gpk":"LOCATION","gsk":f"{company_id}#{name}",
              "created_at":now(),"created_by":actor}
        self._put_unique(item)
        return item

    def add_alias(self,supplier_id,alias,actor):
        supplier=self.supplier(supplier_id)
        if not supplier:raise ValueError("Supplier missing")
        name=(alias or "").strip(); key=norm(name)
        if len(name)<3 or not key or len(name)>255:raise ValueError("Alias name required")
        canonical=self.table.get_item(Key={"pk":f"SUPPLIERNAME#{key}","sk":"META"}, ConsistentRead=True).get("Item")
        if canonical: raise ValueError("Alias already used as canonical Supplier name")
        claim={"pk":f"SUPPLIERNAME#{key}","sk":"META","supplier_id":supplier_id,"is_alias":True}
        new={**supplier,"aliases":supplier.get("aliases",[])+[name],"version":supplier.get("version",1)+1}
        self._transact([
            {"Put":{"TableName":self.name,"Item":self._item(claim),"ConditionExpression":"attribute_not_exists(pk)"}},
            {"Put":{"TableName":self.name,"Item":self._item(new),"ConditionExpression":"#v = :old",
                    "ExpressionAttributeNames":{"#v":"version"},
                    "ExpressionAttributeValues":{":old":self._serializer.serialize(supplier.get("version",1))}}}
        ])
        return name

    def link_supplier_company(self,supplier_id,company_id,actor):
        if not self.supplier(supplier_id) or not self.company(company_id):raise ValueError("Supplier/company missing")
        item={"pk":f"SUPPLIER#{supplier_id}","sk":f"COMPANY#{company_id}","company_id":company_id,"created_by":actor,"created_at":now()}
        self._put_unique(item)
        return item

    def supplier_companies(self,id):
        rows=self.table.query(KeyConditionExpression=Key("pk").eq(f"SUPPLIER#{id}") & Key("sk").begins_with("COMPANY#"),ConsistentRead=True).get("Items",[])
        return [self.company(row["company_id"]) for row in rows if self.company(row["company_id"])]

    def create_invoice(self, files, actor, channel, *, filename_list=None):
        """Register invoice metadata atomically by byte digest; caller uploads originals separately."""
        if not files or len(files)>12:raise ValueError("One invoice needs 1–12 files")
        digest=source_hash([data for _,data in files])
        existing=self.table.get_item(Key={"pk":f"SOURCE#{digest}","sk":"META"},ConsistentRead=True).get("Item")
        if existing:return self.invoice(existing["invoice_id"]),False
        invoice_id=str(uuid.uuid4())
        created=now()
        entries=[]
        for n,(name,data) in enumerate(files,1):
            ext=os.path.splitext(name.lower())[1]
            key=f"purchasing-inbox/private/{invoice_id}/originals/{n:02d}{ext}"
            self.s3.put_object(Bucket=self.bucket,Key=key,Body=data,ServerSideEncryption="AES256",
                               ContentType={".pdf":"application/pdf",".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg"}.get(ext,"application/octet-stream"))
            entries.append({"key":key,"name":name[:160],"sha256":hashlib.sha256(data).hexdigest()})
        item={"pk":f"INVOICE#{invoice_id}","sk":"META","id":invoice_id,"gpk":"INVOICE","gsk":f"{created}#{invoice_id}",
              "status":"ACQUIRED","version":1,"channel":channel,"source_digest":digest,"files":entries,
              "created_by":actor,"created_at":created,"receiving_status":"NOT_VERIFIED"}
        claim={"pk":f"SOURCE#{digest}","sk":"META","invoice_id":invoice_id}
        try:
            self._transact([{"Put":{"TableName":self.name,"Item":self._item(i),"ConditionExpression":"attribute_not_exists(pk)"}} for i in (item,claim)])
        except ValueError:
            existing=self.table.get_item(Key={"pk":f"SOURCE#{digest}","sk":"META"},ConsistentRead=True).get("Item")
            if existing:return self.invoice(existing["invoice_id"]),False
            raise
        self.publish_manifest(item)
        self._put_unique(self._event(invoice_id,"ACQUIRED",actor,"Source channel "+channel))
        return item,True

    def publish_manifest(self,invoice):
        body=json.dumps({"id":invoice["id"],"files":invoice["files"],"channel":invoice["channel"],
                         "created_at":invoice["created_at"]}).encode()
        self.s3.put_object(Bucket=self.bucket,Key=f'purchasing-inbox/private/{invoice["id"]}/manifest.json',
                           Body=body,ContentType="application/json",ServerSideEncryption="AES256",CacheControl="no-store")

    def ai_result(self,id):
        try:
            o=self.s3.get_object(Bucket=self.bucket,Key=f"purchasing-results/private/{id}/result.json")
            payload=o["Body"].read(3*1024*1024+1)
            if len(payload)>3*1024*1024:raise ValueError("AI result exceeds size limit")
            return json.loads(payload)
        except ClientError as e:
            if e.response.get("Error",{}).get("Code") in ("NoSuchKey","404","NotFound"):return None
            raise

    def asset(self,key):
        # The full ORIGINAL PDF may be up to 12 MB; thumbnails and crops
        # remain limited to 5 MB. Never truncate a signed source document.
        limit = 12*1024*1024 if "/originals/" in key else 5*1024*1024
        result=self.s3.get_object(Bucket=self.bucket,Key=key)
        if result.get("ContentLength",0)>limit:
            raise ValueError("Source asset exceeds allowed size")
        b=result["Body"].read(limit+1)
        if len(b)>limit:raise ValueError("Source asset exceeds allowed size")
        return b

    def verify(self,id,state,confirmed,user):
        inv=self.invoice(id)
        if not inv:raise ValueError("Invoice missing")
        if inv.get("status") not in ("ACQUIRED",):raise ValueError("Invoice already reviewed; source is immutable")
        if not self.supplier(confirmed["supplier_id"]) or not self.company(confirmed["company_id"]):
            raise ValueError("Supplier/company no longer exists")
        if confirmed.get("location_id"):
            loc=self.location(confirmed["location_id"])
            if not loc or loc["company_id"] != confirmed["company_id"]:raise ValueError("Location must belong to the legal buyer")
        supplier_companies={r["company_id"] for r in self.table.query(KeyConditionExpression=Key("pk").eq(f'SUPPLIER#{confirmed["supplier_id"]}') & Key("sk").begins_with("COMPANY#"),ConsistentRead=True).get("Items",[])}
        if confirmed["company_id"] not in supplier_companies:
            raise ValueError("Link this supplier to the legal company before confirming the invoice")
        ident=commercial_hash(confirmed["supplier_id"],confirmed["company_id"],confirmed["header"])
        updated={**inv,"status":state,"confirmed":confirmed,"reviewed_by":user,"reviewed_at":now(),"version":inv["version"]+1}
        actions=[{"Put":{"TableName":self.name,"Item":self._item(updated),"ConditionExpression":"#v = :old",
                         "ExpressionAttributeNames":{"#v":"version"},"ExpressionAttributeValues":{":old":self._serializer.serialize(inv["version"])}}},
                 {"Put":{"TableName":self.name,"Item":self._item(self._event(id,"READING_"+state,user)),"ConditionExpression":"attribute_not_exists(pk)"}}]
        if state=="VERIFIED":
            actions.append({"Put":{"TableName":self.name,"Item":self._item({"pk":f"COMMERCIAL#{ident}","sk":"META","invoice_id":id}),
                                   "ConditionExpression":"attribute_not_exists(pk)"}})
        self._transact(actions)
        return updated

    def save_receiving(self,id,observed,status,actor,notes=""):
        inv=self.invoice(id)
        if not inv or inv.get("status")!="VERIFIED":raise ValueError("Only verified invoices may be physically received")
        if self.table.get_item(Key={"pk":f"INVOICE#{id}","sk":"RECEIPT"},ConsistentRead=True).get("Item"):
            raise ValueError("Receiving already signed")
        stamp=now()
        receipt={"pk":f"INVOICE#{id}","sk":"RECEIPT","invoice_id":id,"status":status,
                 "lines":observed,"actor":actor,"signed_at":stamp,"notes":notes[:500]}
        new={**inv,"receiving_status":status,"version":inv["version"]+1}
        actions=[
            {"Put":{"TableName":self.name,"Item":self._item(receipt),"ConditionExpression":"attribute_not_exists(pk)"}},
            {"Put":{"TableName":self.name,"Item":self._item(new),"ConditionExpression":"#v = :old",
                    "ExpressionAttributeNames":{"#v":"version"},"ExpressionAttributeValues":{":old":self._serializer.serialize(inv["version"])}}},
            {"Put":{"TableName":self.name,"Item":self._item(self._event(id,"RECEIVED_"+status,actor,notes)),"ConditionExpression":"attribute_not_exists(pk)"}}
        ]
        self._transact(actions)
        return receipt

    def receipt(self,id):
        return self.table.get_item(Key={"pk":f"INVOICE#{id}","sk":"RECEIPT"},ConsistentRead=True).get("Item")
