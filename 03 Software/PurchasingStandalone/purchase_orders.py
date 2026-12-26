"""Purchase Orders V1 — one local Purchasing workflow, no external integrations.

Owns draft -> finalized lifecycle and its tablet-friendly product lines.
No Bank/MyRF/Registry, no automatic supplier dispatch, no stock predictions.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from boto3.dynamodb.conditions import Key
from domain import cents, quantity
from store import now
from kitchen_items_connector import read_catalog, resolve_catalog_item


MAX_LINES = 70
MAX_AMOUNT_MINOR = 999_999_999_99


def bounded(value, length, label, required=False):
    value = str(value or "").strip()
    if required and not value:
        raise ValueError(label+" is required")
    if len(value) > length:
        raise ValueError(label+" is too long")
    return value


def date_value(raw, label):
    value=bounded(raw,10,label)
    if value:
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError(label+" must use YYYY-MM-DD") from None
    return value


def order_header(values):
    """Header from a dict/Flask form. Buyer and Ship-To never inferred."""
    return {
        "supplier_id":bounded(values.get("supplier_id"),64,"Supplier",True),
        "company_id":bounded(values.get("company_id"),64,"Legal buyer",True),
        "location_id":bounded(values.get("location_id"),64,"Delivery location"),
        "expected_date":date_value(values.get("expected_date"),"Expected delivery date"),
        "buyer_reference":bounded(values.get("buyer_reference"),80,"Reference"),
        "supplier_note":bounded(values.get("supplier_note"),500,"Supplier note"),
        "internal_note":bounded(values.get("internal_note"),500,"Internal note"),
        "currency":"USD",
    }


def order_lines(rows, *, required=False, kitchen_catalog=None):
    if len(rows)>MAX_LINES:
        raise ValueError("Purchase Orders are limited to 70 product lines")
    cleaned=[]
    total_minor=0
    unpriced=0
    for position, source in enumerate(rows,1):
        description=bounded(source.get("description"),200,"Product description")
        sku=bounded(source.get("sku"),80,"Supplier item code")
        raw_qty=str(source.get("quantity") or "").strip()
        raw_price=str(source.get("unit_price") or "").strip()
        unit=bounded(source.get("unit"),24,"Unit")
        notes=bounded(source.get("notes"),240,"Line note")
        # Ignore the truly blank, initial tablet editor row only.
        if not any((description,sku,raw_qty,raw_price,notes)):
            continue
        kitchen_kind=bounded(source.get("kitchen_kind"),16,"Kitchen Item type")
        kitchen_id=bounded(source.get("kitchen_id"),16,"Kitchen Item ID")
        kitchen_item=None
        if kitchen_kind or kitchen_id:
            if kitchen_kind != "COMPONENT":
                raise ValueError("Select a Kitchen COMPONENT/ingredient, not a finished menu dish")
            kitchen_item=resolve_catalog_item(kitchen_catalog or {},kitchen_kind,kitchen_id)
            if description and description!=kitchen_item["name"]:
                raise ValueError("Kitchen Item name changed. Select it again from the catalog.")
            description=kitchen_item["name"]
        if not description:
            raise ValueError("Product %s needs a description"%position)
        qty=quantity(raw_qty)
        if qty is None or qty<=0:
            raise ValueError("Product %s needs a positive quantity"%position)
        if qty>100000:
            raise ValueError("Product %s quantity is too large"%position)
        if raw_price and not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?",raw_price):
            raise ValueError("Invalid unit price on product %s"%position)
        price=cents(raw_price) if raw_price else None
        if raw_price and price is None:
            raise ValueError("Invalid unit price on product %s"%position)
        if price is not None and (price<0 or price>MAX_AMOUNT_MINOR):
            raise ValueError("Invalid unit price on product %s"%position)
        extended=None
        if price is None:
            unpriced+=1
        else:
            extended=int((qty*Decimal(price)).quantize(Decimal("1"),rounding=ROUND_HALF_UP))
            total_minor+=extended
            if total_minor>MAX_AMOUNT_MINOR:
                raise ValueError("Order amount exceeds supported range")
        cleaned.append({
            "index":len(cleaned),
            "sku":sku,
            "description":description,
            "kitchen_kind":kitchen_item["kind"] if kitchen_item else "",
            "kitchen_id":kitchen_item["id"] if kitchen_item else "",
            "kitchen_name":kitchen_item["name"] if kitchen_item else "",
            "quantity":format(qty,"f"),
            "unit":unit or "ea",
            "unit_price":(format(Decimal(price)/100,".2f") if price is not None else ""),
            "estimated_line_minor":extended,
            "notes":notes,
        })
    if required and not cleaned:
        raise ValueError("Add at least one product before finalizing")
    return {"lines":cleaned,"estimated_minor":total_minor,"unpriced_count":unpriced}


class PORepository:
    def __init__(self, store):
        self.store=store
        self.table=store.table

    def all(self):
        return list(reversed(self.store._list("PO",500)))

    def get(self, identifier):
        return self.store.get("PO",identifier)

    def events(self,identifier):
        return self.table.query(
            KeyConditionExpression=Key("pk").eq("PO#"+identifier)&Key("sk").begins_with("EVENT#"),
            ConsistentRead=True,ScanIndexForward=False,
        ).get("Items",[])

    def check_parties(self, header):
        supplier=self.store.supplier(header["supplier_id"])
        company=self.store.company(header["company_id"])
        if not supplier or supplier.get("status")!="ACTIVE":
            raise ValueError("Choose an active Supplier")
        if not company:
            raise ValueError("Choose an existing legal buyer")
        associations={r["id"] for r in self.store.supplier_companies(header["supplier_id"])}
        if header["company_id"] not in associations:
            raise ValueError("This supplier is not associated with the chosen company. Link it in Suppliers first.")
        location=None
        if header["location_id"]:
            location=self.store.location(header["location_id"])
            if not location or location.get("company_id")!=header["company_id"]:
                raise ValueError("The delivery location must belong to the chosen legal buyer")
        return supplier,company,location

    def _event(self, po, action, actor):
        return {"pk":"PO#"+po["id"],"sk":"EVENT#"+now()+"#"+uuid.uuid4().hex[:8],
                "actor":actor,"action":action,"revision":po["version"],
                "created_at":now(),"status":po["status"],"snapshot":{
                    "supplier_id":po["supplier_id"],"company_id":po["company_id"],
                    "location_id":po.get("location_id",""),"lines":po["lines"],
                    "estimated_minor":po["estimated_minor"],
                }}

    def create(self, header_values, line_rows, actor, *, planning_snapshot=None, extra_writes=None, planning_token=None):
        header=order_header(header_values)
        self.check_parties(header)
        computed=order_lines(line_rows,
            kitchen_catalog=read_catalog(self.store) if any(x.get("kitchen_id") or x.get("kitchen_kind") for x in line_rows) else None)
        ident=str(uuid.uuid4())
        timestamp=now()
        number="PO-"+datetime.now(timezone.utc).strftime("%Y%m%d")+"-"+ident[:8].upper()
        item={
            "pk":"PO#"+ident,"sk":"META","id":ident,"number":number,
            "gpk":"PO","gsk":timestamp+"#"+ident,
            **header,**computed,
            "status":"DRAFT","version":1,"created_at":timestamp,
            "created_by":actor,"updated_at":timestamp,"updated_by":actor,
            "finalized_at":"","finalized_by":"",
        }
        if planning_snapshot:
            item["planning_snapshot"]=planning_snapshot
        operations=[
            {"Put":{"TableName":self.store.name,"Item":self.store._item(item),
                    "ConditionExpression":"attribute_not_exists(pk)"}},
            {"Put":{"TableName":self.store.name,"Item":self.store._item(self._event(item,"CREATED",actor)),
                    "ConditionExpression":"attribute_not_exists(pk)"}},
        ]
        for record in (extra_writes or []):
            extra=dict(record)
            # Bind request token to this exact PO in the SAME transaction.
            is_token=extra.get("pk","").startswith("PLANREQUEST#")
            if is_token:
                if extra["pk"] != "PLANREQUEST#"+str(planning_token):
                    raise ValueError("Planning token mismatch")
                extra["po_id"]=ident
            operations.append({"Put":{"TableName":self.store.name,
                            "Item":self.store._item(extra),
                            **({"ConditionExpression":"attribute_not_exists(pk)"} if is_token else {})}})
        if len(operations)>100:
            raise ValueError("Too many PO lines for one atomic planning transaction")
        self.store._transact(operations)
        return item

    def save(self,identifier,header_values,line_rows,actor,*,expected_version,finalize=False):
        original=self.get(identifier)
        if not original:
            raise ValueError("Purchase Order does not exist")
        if original.get("status")!="DRAFT":
            raise ValueError("This Purchase Order is finalized and cannot be silently edited")
        try:
            posted_version=int(expected_version)
        except (TypeError,ValueError):
            raise ValueError("This order is out of date. Reload and try again") from None
        version=int(original.get("version",0))
        if version!=posted_version:
            raise ValueError("This order was changed in another tab. Reload before saving")
        header=order_header(header_values)
        self.check_parties(header)
        computed=order_lines(line_rows,required=finalize,
            kitchen_catalog=read_catalog(self.store) if any(x.get("kitchen_id") or x.get("kitchen_kind") for x in line_rows) else None)
        latest={
            **original,**header,**computed,
            "status":"FINALIZED" if finalize else "DRAFT",
            "version":version+1,"updated_at":now(),"updated_by":actor,
        }
        if finalize:
            latest["finalized_at"]=now()
            latest["finalized_by"]=actor
        event=self._event(latest,"FINALIZED" if finalize else "SAVED",actor)
        self.store._transact([
            {"Put":{"TableName":self.store.name,"Item":self.store._item(latest),
                "ConditionExpression":"#v = :version AND #s = :draft",
                "ExpressionAttributeNames":{"#v":"version","#s":"status"},
                "ExpressionAttributeValues":{
                    ":version":self.store._serializer.serialize(original["version"]),
                    ":draft":self.store._serializer.serialize("DRAFT"),
                }}},
            {"Put":{"TableName":self.store.name,"Item":self.store._item(event),
                "ConditionExpression":"attribute_not_exists(pk)"}},
        ])
        return latest
