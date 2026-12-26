"""PO → signed Receiving → independent Inventory: real HTTP paths on disposable moto AWS.

No production, shared database, Bank, Kitchen or invoice data.
"""
import io
import uuid
import unittest
from decimal import Decimal
from PIL import Image
from purchase_orders import PORepository
from test_http import PurchasingHttpTest


class PoReceivingInventoryHTTP(unittest.TestCase):
    def setUp(self):
        self.f=PurchasingHttpTest("test_auth_csrf_supplier_acquire_review_receiving")
        self.f.setUp()
        self.client=self.f.client
        self.orders=PORepository(self.f.store)
        self.receiving=self.f.application.extensions["po_receiving_repo"]
        self.inventory=self.f.application.extensions["inventory_repo"]

    def tearDown(self):
        self.f.tearDown()

    def draft_po(self,lines=None):
        supplier,company,location=self.f.fixtures()
        lines=lines or [{"description":"Mozzarella Fior di Latte","sku":"MZ-442","quantity":"10","unit":"case","unit_price":"25.00"},
                        {"description":"Flour","sku":"FL-111","quantity":"2","unit":"bag","unit_price":"18.00"}]
        post={
            "supplier_id":supplier["id"],"company_id":company["id"],
            "location_id":location["id"],
            "line_description[]":[r["description"] for r in lines],
            "line_sku[]":[r.get("sku","") for r in lines],
            "line_quantity[]":[r["quantity"] for r in lines],
            "line_unit[]":[r["unit"] for r in lines],
            "line_unit_price[]":[r.get("unit_price","") for r in lines],
            "line_notes[]":["" for r in lines],
        }
        r=self.f.post("/purchase-orders",**post)
        self.assertEqual(r.status_code,200)
        draft=self.orders.all()[0]
        return draft,post,location

    def finalize(self,po,payload):
        result=self.f.post("/purchase-orders/"+po["id"],version=str(po["version"]),action="finalize",**payload)
        self.assertEqual(result.status_code,200)
        out=self.orders.get(po["id"])
        self.assertEqual(out["status"],"FINALIZED")
        return out

    def receiving_post(self,po,location,amounts,damage=None,notes=None,token=None,version=None,photos=None):
        token=token or str(uuid.uuid4())
        damage=damage or ["0"]*len(amounts)
        notes=notes or [""]*len(amounts)
        data={"delivery_token":token,
              "po_version":str(po["version"] if version is None else version),
              "location_id":location["id"],"notes":"Test Receiving on staged fake merchandise"}
        for i,val in enumerate(amounts):
            data[f"received_{i}"]=str(val)
            data[f"damaged_{i}"]=str(damage[i])
            data[f"note_{i}"]=notes[i]
        for i,p in (photos or {}).items():
            data[f"damage_photo_{i}"]=p
        response=self.f.post(f'/purchase-orders/{po["id"]}/receive',**data)
        return response,token

    def test_partial_then_second_delivery_completes_and_clears_alert(self):
        draft,payload,site=self.draft_po()
        # A draft cannot post Receiving/Inventory.
        guest=self.client.get(f'/purchase-orders/{draft["id"]}/receive')
        self.assertEqual(guest.status_code,409)
        self.assertEqual(self.inventory.postings(site["id"]),[])
        po=self.finalize(draft,payload)
        self.assertIn(b"Delivered NOW",self.client.get(f'/purchase-orders/{po["id"]}/receive').data)
        incomplete,_=self.receiving_post(po,site,["7","2"])
        self.assertEqual(incomplete.status_code,422)
        self.assertEqual(self.inventory.postings(site["id"]),[])
        self.assertEqual(self.receiving.deliveries(po["id"]),[])

        signed,token=self.receiving_post(po,site,["7","2"],notes=["Supplier missing 3 cases",""])
        self.assertEqual(signed.status_code,200)
        po=self.orders.get(po["id"])
        self.assertEqual(po["receiving_status"],"PARTIAL")
        self.assertTrue(po["alert_open"])
        self.assertEqual(len(self.receiving.deliveries(po["id"])),1)
        a=self.receiving.alert(po["id"])
        self.assertEqual(a["status"],"OPEN")
        self.assertEqual(a["assigned_role"],"PURCHASING_MANAGER")
        self.assertEqual(a["issues"][0]["type"],"MISSING")
        self.assertIn(b"Purchasing Manager",self.client.get("/receiving").data)
        balances=self.inventory.balances(site["id"])
        self.assertEqual({x["supplier_code"]:x["accepted_total"] for x in balances},{"MZ-442":"7","FL-111":"2"})
        self.assertEqual({x["supplier_code"]:x["unit"] for x in balances},{"MZ-442":"case","FL-111":"bag"})
        self.assertEqual(len(self.inventory.postings(site["id"])),1)

        # Retrying the same signed form cannot double-post stock.
        duplicate,_=self.receiving_post(po,site,["7","2"],notes=["Supplier missing 3 cases",""],
                                         token=token,version=int(po["version"])-1)
        self.assertEqual(duplicate.status_code,422)
        self.assertEqual(len(self.inventory.postings(site["id"])),1)

        second,_=self.receiving_post(po,site,["3","0"])
        self.assertEqual(second.status_code,200)
        po=self.orders.get(po["id"])
        self.assertEqual(po["receiving_status"],"COMPLETE")
        self.assertFalse(po["alert_open"])
        self.assertEqual(self.receiving.alert(po["id"])["status"],"RESOLVED")
        self.assertEqual(len(self.receiving.deliveries(po["id"])),2)
        after={x["supplier_code"]:x["accepted_total"] for x in self.inventory.balances(site["id"])}
        self.assertEqual(after,{"MZ-442":"10","FL-111":"2"})
        self.assertEqual(len(self.inventory.postings(site["id"])),2)
        blocked,_=self.receiving_post(po,site,["1","0"])
        self.assertEqual(blocked.status_code,422)
        self.assertEqual(len(self.inventory.postings(site["id"])),2)
        self.assertEqual(len(self.f.store.invoices()),0,"No supplier invoice is needed for physical stock")
        self.assertIn(b"Recorded inbound",self.client.get("/inventory").data)

    def test_damaged_goods_photo_required_and_only_good_stock_posted(self):
        draft,payload,site=self.draft_po([{"description":"Fresh salmon","sku":"SAL-2","quantity":"5","unit":"case","unit_price":"15.00"}])
        po=self.finalize(draft,payload)
        fail,_=self.receiving_post(po,site,["5"],damage=["1"],notes=["One case damaged"])
        self.assertEqual(fail.status_code,422)
        self.assertEqual(self.inventory.postings(site["id"]),[])
        stream=io.BytesIO();Image.new("RGB",(24,24),"white").save(stream,"PNG");stream.seek(0)
        ok,_=self.receiving_post(po,site,["5"],damage=["1"],notes=["One case damaged"],
                                 photos={0:(stream,"damaged.png")})
        self.assertEqual(ok.status_code,200)
        po=self.orders.get(po["id"])
        self.assertEqual(po["receiving_status"],"PARTIAL")
        entry=self.receiving.deliveries(po["id"])[0]["lines"][0]
        self.assertEqual(entry["received"],"5")
        self.assertEqual(entry["accepted"],"4")
        self.assertEqual(entry["damaged"],"1")
        self.assertIn("purchasing-receiving/private/po/",entry["damage_photo_key"])
        self.assertEqual(self.inventory.balances(site["id"])[0]["accepted_total"],"4")
        second,_=self.receiving_post(po,site,["1"])
        self.assertEqual(second.status_code,200)
        po=self.orders.get(po["id"])
        self.assertEqual(po["receiving_status"],"WITH_ISSUES")
        self.assertTrue(po["alert_open"])
        self.assertEqual(self.inventory.balances(site["id"])[0]["accepted_total"],"5")
        answer=self.f.post(f'/purchase-orders/{po["id"]}/resolve-issue',
                           resolution_reason="Supplier accepted replacement credit for damaged case")
        self.assertEqual(answer.status_code,200)
        po=self.orders.get(po["id"])
        self.assertEqual(po["receiving_status"],"CLOSED_ISSUE")
        self.assertFalse(po["alert_open"])
        self.assertEqual(self.inventory.balances(site["id"])[0]["accepted_total"],"5")

    def test_manager_can_close_shortage_without_fictitious_stock(self):
        draft,payload,site=self.draft_po([{"description":"Olive Oil","sku":"OO-1","quantity":"6","unit":"case","unit_price":"25.00"}])
        po=self.finalize(draft,payload)
        r,_=self.receiving_post(po,site,["4"],notes=["Vendor shipped only four"])
        self.assertEqual(r.status_code,200)
        po=self.orders.get(po["id"])
        no_note=self.f.post(f'/purchase-orders/{po["id"]}/resolve-issue',resolution_reason="none")
        self.assertEqual(no_note.status_code,422)
        ok=self.f.post(f'/purchase-orders/{po["id"]}/resolve-issue',
                       resolution_reason="Supplier cancelled remaining two cases")
        self.assertEqual(ok.status_code,200)
        po=self.orders.get(po["id"])
        self.assertEqual(po["receiving_status"],"CLOSED_SHORT")
        self.assertEqual(self.inventory.balances(site["id"])[0]["accepted_total"],"4")
        self.assertEqual(len(self.inventory.postings(site["id"])),1)
        self.assertEqual(self.receiving.alert(po["id"])["resolution_reason"],"Supplier cancelled remaining two cases")

    def test_inventory_is_location_scoped_not_invoice_inferred(self):
        draft,payload,site=self.draft_po([{"description":"Oil","sku":"OO-1","quantity":"2","unit":"case","unit_price":"5.00"}])
        po=self.finalize(draft,payload)
        r,_=self.receiving_post(po,site,["2"])
        self.assertEqual(r.status_code,200)
        self.f.post("/locations",name="Mount Dora",address="MD",company_id=po["company_id"])
        other=next(x for x in self.f.store.locations() if x["name"]=="Mount Dora")
        self.assertEqual(self.inventory.balances(other["id"]),[])
        self.assertEqual(self.inventory.balances(site["id"])[0]["accepted_total"],"2")
        self.assertEqual(self.f.store.invoices(),[])


if __name__=="__main__":
    unittest.main()
