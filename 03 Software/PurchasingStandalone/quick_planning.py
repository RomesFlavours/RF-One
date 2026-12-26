"""Quick Purchase Planning: one compact row per real Kitchen Item.

No supplier, company, site, PO or Inventory involvement at planning time.
Operator saves 1..100 supplier PACKAGES for the Kitchen item. These are
planning requests (unassigned to supplier/location), not purchase orders.

Reference labels are grounded exclusively in previous supplier packaging
and FINALIZED supplier POs. Never invent a price, delivery timetable,
supplier-product mapping or certified sales suggestion.
"""
from __future__ import annotations
from datetime import datetime, timezone
from decimal import Decimal
import uuid
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from kitchen_items_connector import resolve_catalog_item, read_catalog
from store import now

KEY_PREFIX="PLANNING#"
GSI_KIND="QUICK_DEMAND"
MAX_REFERENCES=4000


def item_key(kind,identifier):
    if kind != "COMPONENT":
        raise ValueError("Purchase Planning accepts Kitchen COMPONENT products only, not finished dishes")
    try:
        numeric=int(str(identifier))
    except (TypeError,ValueError):
        raise ValueError("Kitchen Item ID is invalid") from None
    if numeric<1 or numeric>999999999:
        raise ValueError("Kitchen Item ID is invalid")
    return kind+":"+str(numeric)


def money_string(value):
    if value in (None,""):return None
    try:
        minor=Decimal(str(value))
        if minor<0: return None
        return format(minor/100,".2f")
    except Exception:
        return None


class QuickPlanningRepository:
    def __init__(self,store):
        self.store=store
        self.table=store.table

    def saved(self):
        """Globally unassigned planning quantities, not yet allocated to a site."""
        results={}
        kwargs={"IndexName":"by_kind","KeyConditionExpression":Key("gpk").eq(GSI_KIND)}
        response=self.table.query(**kwargs)
        while True:
            for row in response.get("Items",[]):
                if row.get("sk")=="META":
                    results[row.get("kitchen_kind","")+":"+str(row.get("kitchen_id",""))]={
                        "quantity":int(row["quantity"]),"version":int(row["version"]),
                        "updated_at":row.get("updated_at",""),"updated_by":row.get("updated_by",""),
                    }
            if not response.get("LastEvaluatedKey"):break
            response=self.table.query(**{**kwargs,"ExclusiveStartKey":response["LastEvaluatedKey"]})
        return results

    def get(self,kind,identifier):
        key=item_key(kind,identifier)
        return self.table.get_item(Key={"pk":KEY_PREFIX+key,"sk":"META"},
                                  ConsistentRead=True).get("Item")

    def save(self,kind,identifier,qty,expected_version,actor):
        """Strongly-conditional signed update of one line; quantity is packages."""
        catalog=read_catalog(self.store)
        item=resolve_catalog_item(catalog,kind,str(identifier))
        try:
            q=int(str(qty))
        except (ValueError,TypeError):
            raise ValueError("Select a quantity from 1 to 100") from None
        if q<1 or q>100 or str(q)!=str(qty).strip():
            raise ValueError("Quantity must be a whole package count from 1 to 100")
        try: version=int(str(expected_version))
        except (ValueError,TypeError):
            raise ValueError("Reload this item before saving") from None
        if version<0:raise ValueError("Invalid planning version")
        key=item_key(kind,identifier)
        old=self.get(kind,identifier)
        previous=int(old.get("version",0)) if old else 0
        if previous!=version:
            raise ValueError("Another operator updated this item. Reload before saving.")
        when=now()
        record={
            "pk":KEY_PREFIX+key,"sk":"META",
            "gpk":GSI_KIND,"gsk":key,
            "kitchen_kind":kind,"kitchen_id":item["id"],"name":item["name"],
            "quantity":q,"quantity_unit":"supplier_packages",
            "version":version+1,"updated_at":when,"updated_by":actor,
            "supplier_id":None,"location_id":None,"po_id":None,
            "status":"SAVED_UNASSIGNED",
        }
        event={"pk":KEY_PREFIX+key,
               "sk":"EVENT#"+when+"#"+uuid.uuid4().hex[:8],
               "kitchen_kind":kind,"kitchen_id":item["id"],
               "quantity":q,"previous_quantity":old.get("quantity") if old else None,
               "actor":actor,"saved_at":when,"version":version+1,
               "action":"PLANNING_QUANTITY_SAVED"}
        condition=({"ConditionExpression":"#v = :old",
                    "ExpressionAttributeNames":{"#v":"version"},
                    "ExpressionAttributeValues":{":old":self.store._serializer.serialize(version)}}
                   if old else {"ConditionExpression":"attribute_not_exists(pk)"})
        self.store._transact([
            {"Put":{"TableName":self.store.name,"Item":self.store._item(record),**condition}},
            {"Put":{"TableName":self.store.name,"Item":self.store._item(event),
                    "ConditionExpression":"attribute_not_exists(pk)"}},
        ])
        return {"quantity":q,"version":version+1,"updated_at":when,"updated_by":actor}

    def _supplier_products(self):
        """Previously recorded supplier packages by exact Kitchen ID.

        All supplier records are from Purchasing. No fuzzy Kitchen/vendor
        matching, no claim of equivalents without a recorded exact ID.
        """
        rows=[]
        for supplier in self.store.suppliers():
            supplier_id=supplier["id"]
            query={"KeyConditionExpression":Key("pk").eq("PACKAGING#"+supplier_id)
                   &Key("sk").begins_with("ITEM#"),
                   "ConsistentRead":True}
            response=self.table.query(**query)
            while True:
                for r in response.get("Items",[]):
                    try: key=item_key(r.get("kind"),r.get("kitchen_id"))
                    except ValueError:continue
                    rows.append({"key":key,"supplier_id":supplier_id,
                                 "supplier":supplier,
                                 "sku":r.get("sku") or "",
                                 "unit":r.get("unit") or "",
                                 "pack_unit":r.get("pack_unit") or "",
                                 "units_per_pack":r.get("units_per_pack") or "",
                                 "last_pack_at":r.get("updated_at") or "",
                                 "last_price":None,"last_price_date":None,
                                 "price_source":None,"po_number":None})
                    if len(rows)>MAX_REFERENCES:
                        raise RuntimeError("Supplier reference count exceeds V1 limit")
                if not response.get("LastEvaluatedKey"):break
                response=self.table.query(**{**query,"ExclusiveStartKey":response["LastEvaluatedKey"]})
        return rows

    def references(self):
        """Latest recorded packaging and FINALIZED PO price, grouped by Kitchen ID.

        DRAFT prices are NOT treated as actual last recorded costs.
        PO unit_price is a quoted/ordered amount, NOT a verified invoice price.
        """
        suppliers={s["id"]:s for s in self.store.suppliers()}
        products={(r["key"],r["supplier_id"]):r for r in self._supplier_products()}
        # Exact Kitchen IDs from finalized orders can supply reference price
        # even if no packaging record has been created yet.
        for po in self.store._list("PO",500):
            if po.get("status")!="FINALIZED":continue
            supplier_id=po.get("supplier_id")
            supplier=suppliers.get(supplier_id)
            if not supplier:continue
            stamp=po.get("finalized_at") or po.get("created_at") or ""
            for line in po.get("lines",[]):
                if not line.get("kitchen_kind") or not line.get("kitchen_id"):
                    continue
                try:key=item_key(line["kitchen_kind"],line["kitchen_id"])
                except ValueError:continue
                ref_key=(key,supplier_id)
                record=products.get(ref_key)
                if not record:
                    record={"key":key,"supplier_id":supplier_id,"supplier":supplier,
                            "sku":line.get("sku") or "",
                            "unit":"","pack_unit":line.get("unit") or "",
                            "units_per_pack":"",
                            "last_pack_at":"",
                            "last_price":None,"last_price_date":None,
                            "price_source":None,"po_number":None}
                    products[ref_key]=record
                price=money_string(line.get("unit_price") and
                                    (Decimal(str(line["unit_price"]))*100))
                if price is not None and (not record["last_price_date"] or
                                          stamp>record["last_price_date"]):
                    record["last_price"]=price
                    record["last_price_date"]=stamp
                    record["price_source"]="FINALIZED_PO"
                    record["po_number"]=po.get("number") or ""
                    if not record.get("sku"):
                        record["sku"]=line.get("sku") or ""
        grouped={}
        for row in products.values():
            grouped.setdefault(row["key"],[]).append(row)
        for group in grouped.values():
            group.sort(key=lambda x:(max(x.get("last_price_date") or "",
                                         x.get("last_pack_at") or ""),x["supplier_id"]),reverse=True)
        return grouped

    def _display_ref(self,row):
        supplier=row["supplier"]
        return {"supplier_id":row["supplier_id"],
                "supplier":supplier["name"],
                "sku":row.get("sku") or None,
                "units_per_pack":row.get("units_per_pack") or None,
                "stock_unit":row.get("unit") or None,
                "package_unit":row.get("pack_unit") or None,
                "last_price":row.get("last_price"),
                "price_source":row.get("price_source"),
                "last_price_date":row.get("last_price_date"),
                "po_number":row.get("po_number"),
                "last_pack_at":row.get("last_pack_at"),
                "delivery_days":supplier.get("delivery_days") or None,
                "delivery_hours":supplier.get("delivery_hours") or None,
                "notes":supplier.get("notes") or None}

    def index(self):
        catalog=read_catalog(self.store)
        saved=self.saved()
        refs=self.references()
        rows=[]
        for item in catalog["items"]:
            # A DISH is a sold recipe, not a commercial product to purchase.
            if item["kind"] != "COMPONENT":
                continue
            k=item_key(item["kind"],item["id"])
            source=refs.get(k,[])
            primary=self._display_ref(source[0]) if source else None
            rows.append({"kind":item["kind"],"id":item["id"],
                         "name":item["name"],"code":item.get("code") or "",
                         "saved":saved.get(k),
                         "packaging":primary,
                         "price":primary["last_price"] if primary else None,
                         "price_source":primary["price_source"] if primary else None,
                         "alternatives_count":max(0,len(source)-1)})
        rows.sort(key=lambda x:(x["name"].casefold(),x["kind"],int(x["id"])))
        return rows

    def detail(self,kind,identifier):
        item_key(kind,identifier)  # Reject DISH even on a crafted Info URL.
        item=resolve_catalog_item(read_catalog(self.store),kind,str(identifier))
        refs=self.references().get(item_key(kind,identifier),[])
        return {"item":item,"preferred":self._display_ref(refs[0]) if refs else None,
                "alternatives":[self._display_ref(r) for r in refs[1:]],
                "selection_basis":"Most recently recorded supplier package or finalized PO (not automatically preferred)",
                "price_note":"Last FINALIZED PO unit price, not a verified invoiced cost",
                "saved":self.get(kind,identifier) and
                         {"quantity":self.get(kind,identifier)["quantity"],
                          "updated_at":self.get(kind,identifier)["updated_at"],
                          "updated_by":self.get(kind,identifier)["updated_by"]}}
