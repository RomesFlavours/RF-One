"""PO-first physical Receiving + immutable Inventory postings.

One final Purchase Order -> zero or more signed deliveries. The invoice is
never read, required, or posted to Inventory. PO/Receiving/Inventory updates
commit atomically across their isolated DynamoDB tables. Each delivery is
idempotent by UUID. Purchasing manager sees persistent shortage/damage alerts.

Stage V1: the application owner acts as Purchasing Manager. Delivery of a
notice outside the Purchasing screen remains a later integration.
"""
from __future__ import annotations
import uuid
from collections import defaultdict
from decimal import Decimal
from boto3.dynamodb.conditions import Key
from domain import quantity
from inventory import InventoryRepository, decimal_text
from purchase_orders import PORepository
from store import now


def nonnegative(value, label):
    parsed=quantity(value)
    if parsed is None:
        raise ValueError(label+" must be a non-negative quantity, entered explicitly")
    if parsed>Decimal("1000000"):
        raise ValueError(label+" is too large")
    return parsed


class ReceivingRepository:
    def __init__(self, store, inventory):
        self.store=store
        self.inventory=inventory
        self.orders=PORepository(store)
        self.table=store.table

    def deliveries(self, po_id):
        records=[]
        query={"KeyConditionExpression":Key("pk").eq("PO#"+po_id)&
                       Key("sk").begins_with("RECEIPT#"),
               "ConsistentRead":True}
        result=self.table.query(**query)
        records.extend(result.get("Items",[]))
        while result.get("LastEvaluatedKey"):
            result=self.table.query(**{**query,"ExclusiveStartKey":result["LastEvaluatedKey"]})
            records.extend(result.get("Items",[]))
        return sorted(records,key=lambda row:row["signed_at"])

    def get_delivery(self, po_id, token):
        return self.table.get_item(Key={"pk":"PO#"+po_id,"sk":"RECEIPT#"+token},
                                   ConsistentRead=True).get("Item")

    def alert(self, po_id):
        return self.table.get_item(Key={"pk":"PO#"+po_id,"sk":"ALERT"},
                                   ConsistentRead=True).get("Item")

    def totals(self, po, history=None):
        history=self.deliveries(po["id"]) if history is None else history
        collected=defaultdict(lambda:Decimal("0"))
        damaged=defaultdict(lambda:Decimal("0"))
        for delivery in history:
            for line in delivery["lines"]:
                i=int(line["index"])
                collected[i]+=Decimal(str(line["accepted"]))
                damaged[i]+=Decimal(str(line["damaged"]))
        rows=[]
        for index,line in enumerate(po["lines"]):
            ordered=Decimal(str(line["quantity"]))
            received=collected[index]
            rows.append({
                "index":index,"description":line["description"],"sku":line.get("sku",""),
                "unit":line.get("unit") or "ea",
                "ordered":decimal_text(ordered),
                "accepted":decimal_text(received),
                "damaged":decimal_text(damaged[index]),
                "remaining":decimal_text(max(Decimal(0),ordered-received)),
                "over":decimal_text(max(Decimal(0),received-ordered)),
            })
        return rows

    def pending_orders(self):
        return [p for p in self.orders.all()
                if p.get("status")=="FINALIZED" and
                   p.get("receiving_status") not in ("COMPLETE","CLOSED_SHORT","CLOSED_ISSUE")]

    def alerts(self):
        results=[]
        for po in self.orders.all():
            if po.get("status")!="FINALIZED" or not po.get("alert_open"):
                continue
            alert=self.alert(po["id"])
            if alert and alert.get("status")=="OPEN":
                results.append({"order":po,"alert":alert})
        return results

    def _choose_location(self, po, location_id):
        ident=(po.get("receiving_location_id") or po.get("location_id") or location_id or "").strip()
        if not ident:raise ValueError("Select the actual delivery location before signing Receiving")
        loc=self.store.location(ident)
        if not loc or loc["company_id"]!=po["company_id"]:
            raise ValueError("Receiving location must belong to the purchasing company")
        if location_id and location_id!=ident:
            raise ValueError("The posted delivery location differs from the PO destination")
        if po.get("location_id") and ident!=po["location_id"]:
            raise ValueError("The physical delivery must match the PO destination")
        if po.get("receiving_location_id") and ident!=po["receiving_location_id"]:
            raise ValueError("Subsequent deliveries must use the same confirmed PO destination")
        return loc

    def _line_input(self, po, previous, raw_lines):
        if len(raw_lines)!=len(po["lines"]):
            raise ValueError("A receiving quantity must be explicitly entered on every PO line")
        observed=[]
        accepted_totals=[]
        damage_totals=[]
        for i,source in enumerate(po["lines"]):
            raw=raw_lines[i]
            if int(raw.get("index",-1)) != i:
                raise ValueError("Received items must match the original PO line order")
            received=nonnegative(raw.get("received"),"Received quantity for "+source["description"])
            damaged=nonnegative(raw.get("damaged","0"),"Damaged quantity for "+source["description"])
            if damaged>received:
                raise ValueError("Damaged quantity cannot exceed delivered quantity")
            if damaged>0 and not raw.get("damage_photo_key"):
                raise ValueError("Attach a damage photo for "+source["description"])
            accepted=received-damaged
            ordered=Decimal(str(source["quantity"]))
            previous_accepted=Decimal(previous[i]["accepted"])
            previous_damaged=Decimal(previous[i]["damaged"])
            updated=previous_accepted+accepted
            remainder=max(Decimal(0),ordered-updated)
            note=str(raw.get("note") or "").strip()[:350]
            # An incomplete/extra delivery must be explained while it is observed,
            # not later after a supplier invoice arrives.
            if (remainder>0 or updated>ordered or damaged>0) and not note:
                raise ValueError("Explain missing, extra or damaged merchandise: "+source["description"])
            observed.append({
                "index":i,"description":source["description"],
                "sku":source.get("sku") or "","unit":source.get("unit") or "ea",
                "ordered":decimal_text(ordered),
                "received":decimal_text(received),"damaged":decimal_text(damaged),
                "accepted":decimal_text(accepted),
                "accepted_cumulative":decimal_text(updated),
                "remaining":decimal_text(remainder),
                "note":note,"damage_photo_key":raw.get("damage_photo_key") or "",
            })
            accepted_totals.append(updated)
            damage_totals.append(previous_damaged+damaged)
        return observed,accepted_totals,damage_totals

    def record(self, po_id, *, token, version, location_id, raw_lines,
               actor, note=""):
        try:
            token=str(uuid.UUID(str(token)))
        except (ValueError,TypeError,AttributeError):
            raise ValueError("Receiving form token invalid; reload the form") from None
        original=self.orders.get(po_id)
        if not original or original.get("status")!="FINALIZED":
            raise ValueError("Only FINALIZED Purchase Orders can be received")
        if original.get("receiving_status") in ("COMPLETE","CLOSED_SHORT","CLOSED_ISSUE"):
            raise ValueError("This PO is already fully closed")
        if original.get("receiving_status")=="WITH_ISSUES":
            previous_totals=self.totals(original)
            if not any(Decimal(row["remaining"])>0 for row in previous_totals):
                raise ValueError("Resolve the existing delivery discrepancy before posting further goods")
        if self.get_delivery(po_id,token):
            raise ValueError("This delivery was already recorded; no double Inventory entry")
        try:
            expected_version=int(version)
        except (TypeError,ValueError):
            raise ValueError("Reload this Purchase Order before receiving") from None
        if expected_version!=int(original["version"]):
            raise ValueError("PO was updated in another tab. Reload before receiving")
        location=self._choose_location(original,location_id)
        history=self.deliveries(po_id)
        previous=self.totals(original,history)
        observed,accepted,damaged=self._line_input(original,previous,raw_lines)

        # Ensure identity before the atomic Receiving+Inventory posting.
        # Provisional supplier products are NOT silently matched to recipes.
        movements=[]
        for line in observed:
            if Decimal(line["accepted"]) <= 0:
                continue
            item=self.inventory.ensure_supplier_product(original["supplier_id"],line,actor)
            movements.append({
                "product_id":item["id"],"supplier_id":original["supplier_id"],
                "company_id":original["company_id"],"location_id":location["id"],
                "source_line_index":line["index"],
                "source_po_id":po_id,"source_supplier_code":line["sku"],
                "purchase_unit":line["unit"],"accepted":line["accepted"],
            })

        differences=[]
        for i,line in enumerate(original["lines"]):
            ordered=Decimal(str(line["quantity"]))
            remaining=max(Decimal(0),ordered-accepted[i])
            extra=max(Decimal(0),accepted[i]-ordered)
            if remaining>0:
                differences.append({"index":i,"description":line["description"],
                    "type":"MISSING","quantity":decimal_text(remaining),
                    "unit":line.get("unit") or "ea"})
            if extra>0:
                differences.append({"index":i,"description":line["description"],
                    "type":"EXTRA","quantity":decimal_text(extra),
                    "unit":line.get("unit") or "ea"})
            if damaged[i]>0:
                differences.append({"index":i,"description":line["description"],
                    "type":"DAMAGED","quantity":decimal_text(damaged[i]),
                    "unit":line.get("unit") or "ea"})
        missing=any(d["type"]=="MISSING" for d in differences)
        if missing:
            status="PARTIAL"
        elif differences:
            status="WITH_ISSUES"
        else:
            status="COMPLETE"

        stamp=now()
        receipt={"pk":"PO#"+po_id,"sk":"RECEIPT#"+token,
                 "id":token,"po_id":po_id,"po_number":original["number"],
                 "location_id":location["id"],"company_id":original["company_id"],
                 "supplier_id":original["supplier_id"],"signed_at":stamp,
                 "actor":actor,"note":str(note or "")[:500],
                 "status":status,"lines":observed,"source":"PURCHASE_ORDER_ONLY"}
        posting={"pk":"LOCATION#"+location["id"],
                 "sk":"STOCK#"+stamp+"#"+token,
                 "id":token,"location_id":location["id"],"po_id":po_id,
                 "company_id":original["company_id"],"source":"PO_RECEIVING",
                 "actor":actor,"posted_at":stamp,"entries":movements}
        updated={**original,"receiving_status":status,
                 "receiving_location_id":location["id"],
                 "received_summary":[{"index":i,"accepted":decimal_text(total)}
                                      for i,total in enumerate(accepted)],
                 "alert_open":bool(differences),
                 "version":int(original["version"])+1,
                 "last_received_at":stamp,
                 "updated_by":actor,"updated_at":stamp}
        alert={
            "pk":"PO#"+po_id,"sk":"ALERT",
            "status":"OPEN" if differences else "RESOLVED",
            "assigned_role":"PURCHASING_MANAGER",
            "po_id":po_id,"po_number":original["number"],
            "company_id":original["company_id"],"location_id":location["id"],
            "supplier_id":original["supplier_id"],
            "issues":differences,"updated_at":stamp,
            "created_at":(self.alert(po_id) or {}).get("created_at",stamp),
            "last_receipt_id":token,
        }
        event={"pk":"PO#"+po_id,"sk":"EVENT#"+stamp+"#"+uuid.uuid4().hex[:8],
               "action":"DELIVERY_RECORDED","actor":actor,"created_at":stamp,
               "delivery_id":token,"result":status,"receipt_source":"PO_ONLY",
               "revision":updated["version"]}
        actions=[
            {"Put":{"TableName":self.store.name,"Item":self.store._item(receipt),
                    "ConditionExpression":"attribute_not_exists(pk)"}},
            {"Put":{"TableName":self.inventory.name,"Item":self.store._item(posting),
                    "ConditionExpression":"attribute_not_exists(pk)"}},
            {"Put":{"TableName":self.store.name,"Item":self.store._item(updated),
                    "ConditionExpression":"#v=:v AND #s=:final",
                    "ExpressionAttributeNames":{"#v":"version","#s":"status"},
                    "ExpressionAttributeValues":{
                        ":v":self.store._serializer.serialize(original["version"]),
                        ":final":self.store._serializer.serialize("FINALIZED")}}},
            {"Put":{"TableName":self.store.name,"Item":self.store._item(alert)}},
            {"Put":{"TableName":self.store.name,"Item":self.store._item(event),
                    "ConditionExpression":"attribute_not_exists(pk)"}},
        ]
        self.store._transact(actions)
        return receipt

    def resolve_alert(self,po_id,*,actor,reason):
        reason=str(reason or "").strip()
        if len(reason)<6:raise ValueError("Explain the Purchasing Manager decision")
        po=self.orders.get(po_id)
        if not po or po.get("status")!="FINALIZED" or not po.get("alert_open"):
            raise ValueError("There is no active Purchasing issue to resolve")
        alert=self.alert(po_id)
        if not alert or alert.get("status")!="OPEN":
            raise ValueError("No open alert")
        totals=self.totals(po)
        missing=any(Decimal(x["remaining"])>0 for x in totals)
        stamp=now()
        closed={**po,"receiving_status":"CLOSED_SHORT" if missing else "CLOSED_ISSUE",
                "alert_open":False,"version":int(po["version"])+1,
                "updated_by":actor,"updated_at":stamp}
        resolved={**alert,"status":"RESOLVED","resolved_at":stamp,
                  "resolved_by":actor,"resolution_reason":reason}
        event={"pk":"PO#"+po_id,"sk":"EVENT#"+stamp+"#"+uuid.uuid4().hex[:8],
               "action":"PURCHASING_MANAGER_RESOLVED","actor":actor,
               "created_at":stamp,"note":reason,"revision":closed["version"]}
        self.store._transact([
            {"Put":{"TableName":self.store.name,"Item":self.store._item(closed),
                     "ConditionExpression":"#v=:v",
                     "ExpressionAttributeNames":{"#v":"version"},
                     "ExpressionAttributeValues":{":v":self.store._serializer.serialize(po["version"])}}},
            {"Put":{"TableName":self.store.name,"Item":self.store._item(resolved),
                     "ConditionExpression":"#s=:open",
                     "ExpressionAttributeNames":{"#s":"status"},
                     "ExpressionAttributeValues":{":open":self.store._serializer.serialize("OPEN")}}},
            {"Put":{"TableName":self.store.name,"Item":self.store._item(event),
                     "ConditionExpression":"attribute_not_exists(pk)"}},
        ])
        return closed
