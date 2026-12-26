"""Purchase Planning V1: fast Kitchen list -> unit demand -> supplier packages -> draft PO.

The Kitchen catalog is READ ONLY. Sales suggestions are displayed only when
a validated actual-sales × certified-recipe consumption feed is present. Never
fabricate demand from purchase history, Kitchen dish names or invoice quantities.

One planning action creates one supplier-specific DRAFT PO, with exact per-row
source decisions and learned supplier packaging in ONE DynamoDB transaction.
"""
from __future__ import annotations
import json
import math
import os
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain import quantity
from kitchen_items_connector import read_catalog, resolve_catalog_item
from purchase_orders import PORepository
from store import now

FEED_KEY="kitchen-reference/private/consumption-v1.json"
FEED_SCHEMA="rfone.kitchen.certified-consumption.v1"
ALLOWED_UNITS={"ea","g","kg","lb","oz","l","ml","bottle","portion"}
PACK_UNITS={"case","pack","box","bag","bottle","pail","tub","tray","ea","roll"}
MAX_LINES=70
MAX_SNAPSHOT_BYTES=2*1024*1024


def number(value,label,*,zero_ok=True):
    if value is None or str(value).strip()=="":
        raise ValueError(label+" is required")
    q=quantity(str(value))
    if q is None or (not zero_ok and q<=0) or q>Decimal("1000000"):
        raise ValueError(label+" must be a valid non-negative quantity")
    return q


def as_text(q):
    return format(q.normalize() if q else Decimal("0"),"f")


def package_count(desired_units,units_per_pack):
    need=number(desired_units,"Quantity to purchase")
    per=number(units_per_pack,"Units per supplier package",zero_ok=False)
    return int((need/per).to_integral_value(rounding=ROUND_CEILING))


def _valid_feed(store):
    """Return only evidence-backed statistics with explicit certified source flags."""
    try:
        obj=store.s3.get_object(Bucket=store.bucket,Key=FEED_KEY)
        if obj.get("ContentLength",0)>MAX_SNAPSHOT_BYTES:return {}
        payload=json.loads(obj["Body"].read(MAX_SNAPSHOT_BYTES+1))
    except ClientError as e:
        if e.response.get("Error",{}).get("Code") in ("NoSuchKey","404","NotFound"):return {}
        raise
    except (ValueError,TypeError):return {}
    if not isinstance(payload,dict) or payload.get("schema")!=FEED_SCHEMA:
        return {}
    if payload.get("certified") is not True or payload.get("sales_source")!="CLOVER_ACTUAL" or payload.get("recipes_source")!="KITCHEN_VALIDATED":
        return {}
    try:
        verified=datetime.fromisoformat(str(payload["generated_at"]).replace("Z","+00:00"))
        if verified.tzinfo is None: return {}
        age=(datetime.now(timezone.utc)-verified).total_seconds()
        if age<0 or age>45*86400: return {}
    except (ValueError,TypeError,KeyError):return {}
    valid={}
    for entry in payload.get("items",[])[:10000]:
        if not isinstance(entry,dict) or not entry.get("recipe_validated") or not entry.get("sales_verified"):
            continue
        try:
            kind=str(entry["kind"]);ident=str(int(entry["id"]))
            unit=str(entry["unit"]).lower()
            avg=number(entry["avg_daily_quantity"],"Average daily quantity")
            window=int(entry["sales_days"])
            if kind not in ("COMPONENT","DISH") or unit not in ALLOWED_UNITS or window<14 or window>365:continue
            valid[kind+":"+ident]={"daily":as_text(avg),"unit":unit,
                  "sales_days":window,"source":"CLOVER_ACTUAL × KITCHEN_VALIDATED"}
        except (ValueError,KeyError,TypeError):continue
    return valid


def proposal(stats,kind,identifier,unit,available,days):
    row=stats.get(kind+":"+str(identifier))
    if not row or row["unit"]!=unit or available in ("",None):return None
    horizon=int(days)
    if horizon<1 or horizon>30:return None
    stock=number(available,"Available quantity")
    daily=number(row["daily"],"Certified daily consumption")
    expected=daily*Decimal(horizon)
    return as_text(max(Decimal(0),expected-stock))


def parse_selected(row,catalog):
    if not isinstance(row,dict):raise ValueError("Invalid selected item")
    kind=str(row.get("kind") or "")
    ident=str(row.get("id") or "")
    item=resolve_catalog_item(catalog,kind,ident)
    if str(row.get("name") or "")!=item["name"]:
        raise ValueError("Kitchen Item name changed; select it again")
    unit=str(row.get("unit") or "").lower()
    pack_unit=str(row.get("pack_unit") or "").lower()
    if unit not in ALLOWED_UNITS or pack_unit not in PACK_UNITS:
        raise ValueError("Choose an explicit stock unit and supplier package unit for "+item["name"])
    stock=number(row.get("available"),"Counted on hand for "+item["name"])
    override=number(row.get("buy_units"),"Units to purchase for "+item["name"],zero_ok=False)
    per=number(row.get("units_per_pack"),"Units per package for "+item["name"],zero_ok=False)
    packs=package_count(override,per)
    if packs<=0 or packs>100000:raise ValueError("Unreasonable number of packages")
    code=str(row.get("sku") or "").strip()
    if len(code)>80:raise ValueError("Supplier code too long")
    note=str(row.get("notes") or "").strip()
    if len(note)>150:raise ValueError("Line notes too long")
    return {"kind":kind,"id":item["id"],"name":item["name"],
            "available":as_text(stock),"buy_units":as_text(override),
            "unit":unit,"units_per_pack":as_text(per),"pack_unit":pack_unit,
            "packs":packs,"rounded_units":as_text(Decimal(packs)*per),
            "sku":code,"notes":note}


class PlanningRepository:
    def __init__(self,store):
        self.store=store
        self.orders=PORepository(store)

    def packages(self,supplier_id):
        if not supplier_id:return {}
        records=[]
        kwargs={"KeyConditionExpression":Key("pk").eq("PACKAGING#"+supplier_id)&Key("sk").begins_with("ITEM#"),
                "ConsistentRead":True}
        response=self.store.table.query(**kwargs)
        records.extend(response.get("Items",[]))
        while response.get("LastEvaluatedKey"):
            response=self.store.table.query(**{**kwargs,"ExclusiveStartKey":response["LastEvaluatedKey"]})
            records.extend(response.get("Items",[]))
        return {r["kind"]+":"+str(r["kitchen_id"]):
             {"unit":r["unit"],"units_per_pack":r["units_per_pack"],
              "pack_unit":r["pack_unit"],"sku":r.get("sku","")}
             for r in records}

    def statistics(self):
        return _valid_feed(self.store)

    def create_draft(self,values,actor):
        if not isinstance(values,dict):raise ValueError("Invalid Purchase Planning submission")
        try:token=str(uuid.UUID(str(values.get("token") or "")))
        except (ValueError,TypeError,AttributeError):raise ValueError("Planning session expired; reload") from None
        tokenkey={"pk":"PLANREQUEST#"+token,"sk":"META"}
        prior=self.store.table.get_item(Key=tokenkey,ConsistentRead=True).get("Item")
        if prior:
            po=self.orders.get(prior.get("po_id",""))
            if po:return po
            raise ValueError("Planning submission incomplete; do not submit twice")
        catalog=read_catalog(self.store)
        if not catalog.get("available"):raise ValueError("Kitchen catalog unavailable; cannot create a Kitchen-based PO")
        supplier_id=str(values.get("supplier_id") or "")
        company_id=str(values.get("company_id") or "")
        location_id=str(values.get("location_id") or "")
        header={"supplier_id":supplier_id,"company_id":company_id,"location_id":location_id,
                "expected_date":str(values.get("expected_date") or ""),
                "buyer_reference":str(values.get("buyer_reference") or ""),
                "supplier_note":str(values.get("supplier_note") or ""),
                "internal_note":"Purchase Planning V1 · operator quantities; supplier communication manual."}
        self.orders.check_parties(header)
        try:days=int(values.get("days") or 7)
        except (ValueError,TypeError):raise ValueError("Planning horizon invalid") from None
        if days<1 or days>30:raise ValueError("Planning horizon must be 1–30 days")
        raw=values.get("selected")
        if not isinstance(raw,list) or not 1<=len(raw)<=MAX_LINES:
            raise ValueError("Select 1–70 items to prepare a supplier Purchase Order")
        selected=[parse_selected(row,catalog) for row in raw]
        keys=[(x["kind"],x["id"]) for x in selected]
        if len(keys)!=len(set(keys)):raise ValueError("An item is selected more than once")
        stats=self.statistics()
        po_lines=[]
        for item in selected:
            predicted=proposal(stats,item["kind"],item["id"],item["unit"],item["available"],days)
            item["statistical_proposal"]=predicted or ""
            item["statistical_evidence"]=stats.get(item["kind"]+":"+item["id"],{}).get("source","") if predicted is not None else ""
            item["operator_override"]=predicted is None or number(predicted,"proposal")!=number(item["buy_units"],"operator units")
            po_lines.append({"description":item["name"],"sku":item["sku"],
                             "quantity":str(item["packs"]),"unit":item["pack_unit"],
                             "unit_price":"",
                             "notes":(f'{item["units_per_pack"]} {item["unit"]}/pack · requested '
                                      f'{item["buy_units"]} {item["unit"]} · stock count '
                                      f'{item["available"]} {item["unit"]} · '+item["notes"])[:240],
                             "kitchen_kind":item["kind"],"kitchen_id":item["id"]})
        stamp=now()
        # Reserve a unique planning request token atomically with both new PO
        # records and the packaging memory. No double PO if browser resubmits.
        stamp_item={"pk":tokenkey["pk"],"sk":"META","po_id":"__PENDING__",
                    "requested_by":actor,"created_at":stamp}
        try:
            return self.orders.create(header,po_lines,actor,
                planning_snapshot={"source":"PURCHASE_PLANNING_V1","days":days,
                                   "selected":selected,"created_at":stamp},
                extra_writes=self._package_actions(supplier_id,selected,actor)+[stamp_item],
                planning_token=token)
        except ValueError:
            prior=self.store.table.get_item(Key=tokenkey,ConsistentRead=True).get("Item")
            if prior and prior.get("po_id"):
                po=self.orders.get(prior["po_id"])
                if po:return po
            raise

    def _package_actions(self,supplier_id,rows,actor):
        actions=[]
        for item in rows:
            record={
                "pk":"PACKAGING#"+supplier_id,
                "sk":"ITEM#"+item["kind"]+"#"+item["id"],
                "supplier_id":supplier_id,
                "kind":item["kind"],"kitchen_id":item["id"],
                "kitchen_name":item["name"],"unit":item["unit"],
                "units_per_pack":item["units_per_pack"],"pack_unit":item["pack_unit"],
                "sku":item["sku"],"updated_by":actor,"updated_at":now(),
            }
            actions.append(record)
        return actions
