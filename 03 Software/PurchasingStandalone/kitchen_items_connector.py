"""Read-only Kitchen -> Purchasing PO reference catalog.

Kitchen is authoritative for COMPONENT names and DISH recipe names. A compact
private S3 snapshot is exported from Kitchen using a READ ONLY transaction.
Purchasing never reads the Kitchen database or modifies Kitchen recipes.

This snapshot enables human-friendly PO selection, NOT supplier-product matching,
recipe explosion, unit conversions, or an Inventory stock movement.
"""
from __future__ import annotations
import json
from datetime import datetime, timezone
from botocore.exceptions import ClientError

CATALOG_KEY="kitchen-reference/private/catalog-v1.json"
SCHEMA="rfone.kitchen.items.v1"
KINDS=("COMPONENT","DISH")
MAX_ITEMS=10000
MAX_BYTES=3*1024*1024


class KitchenCatalogError(ValueError):pass


def _normalize(entry,kind):
    if not isinstance(entry,dict):raise KitchenCatalogError("Invalid Kitchen reference")
    try: identifier=int(entry.get("id"))
    except (ValueError,TypeError):raise KitchenCatalogError("Kitchen ID missing") from None
    name=str(entry.get("name") or "").strip()
    if identifier<1 or not name or len(name)>255:raise KitchenCatalogError("Kitchen item identity invalid")
    return {"id":str(identifier),"kind":kind,"name":name,"code":str(entry.get("code") or "")[:64]}


def parse_catalog(payload):
    if not isinstance(payload,dict) or payload.get("schema")!=SCHEMA:
        raise KitchenCatalogError("Kitchen item snapshot schema mismatch")
    generated=str(payload.get("generated_at") or "")
    try:
        dt=datetime.fromisoformat(generated.replace("Z","+00:00"))
        if dt.tzinfo is None:raise ValueError()
    except ValueError:
        raise KitchenCatalogError("Kitchen catalog lacks a verified timestamp") from None
    seen=set();items=[]
    for kind,field in (("COMPONENT","components"),("DISH","dishes")):
        raw=payload.get(field,[])
        if not isinstance(raw,list) or len(raw)>MAX_ITEMS:
            raise KitchenCatalogError("Kitchen catalog list invalid")
        for entry in raw:
            if entry.get("archived") is True:continue
            item=_normalize(entry,kind)
            key=(kind,item["id"])
            if key in seen:raise KitchenCatalogError("Duplicate Kitchen Item ID")
            seen.add(key)
            items.append(item)
    if len(items)>MAX_ITEMS:raise KitchenCatalogError("Kitchen catalog exceeds V1 size limit")
    items.sort(key=lambda x:(x["kind"]!="COMPONENT",x["name"].casefold(),int(x["id"])))
    return {"available":True,"generated_at":generated,
            "items":items,"by_key":{(x["kind"],x["id"]):x for x in items},
            "source":"KITCHEN_READONLY_SNAPSHOT"}


def read_catalog(store):
    """Fail visibly if data unavailable. Never invent Kitchen components."""
    try:
        response=store.s3.get_object(Bucket=store.bucket,Key=CATALOG_KEY)
        if response.get("ContentLength",0)>MAX_BYTES:raise KitchenCatalogError("Kitchen catalog is too large")
        raw=response["Body"].read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:raise KitchenCatalogError("Kitchen catalog is too large")
        return parse_catalog(json.loads(raw))
    except ClientError as e:
        if e.response.get("Error",{}).get("Code") in ("NoSuchKey","404","NotFound"):
            return {"available":False,"generated_at":None,"items":[],"by_key":{},
                    "source":"NOT_YET_SYNCED"}
        raise
    except (ValueError,TypeError,KeyError,json.JSONDecodeError) as e:
        raise KitchenCatalogError("Kitchen Item snapshot is invalid") from e


def resolve_catalog_item(catalog,kind,identifier):
    if not kind and not identifier:return None
    if kind not in KINDS or not identifier:
        raise KitchenCatalogError("Choose a valid Kitchen Item, or leave Kitchen selection empty")
    if not catalog.get("available"):
        raise KitchenCatalogError("Kitchen item catalog is not yet synchronized")
    try: key=str(int(identifier))
    except (TypeError,ValueError):raise KitchenCatalogError("Kitchen Item ID invalid") from None
    item=catalog.get("by_key",{}).get((kind,key))
    if not item:
        raise KitchenCatalogError("Selected Kitchen Item no longer exists in the current catalog")
    return item
