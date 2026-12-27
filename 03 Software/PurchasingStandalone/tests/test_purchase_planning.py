"""Quick Planning V2 HTTP: one compact Kitchen list, Save/Info, no supplier selection.

Temporary moto DynamoDB + S3 only; no AWS account, Kitchen writes, invoices,
bank payments, physical receipts or automatically generated PO.
"""
import json
import unittest
from boto3.dynamodb.conditions import Key
from test_http import PurchasingHttpTest
from kitchen_items_connector import SCHEMA,CATALOG_KEY
from quick_planning import QuickPlanningRepository
from purchase_orders import PORepository


class QuickPlanningTests(unittest.TestCase):
    def setUp(self):
        self.f=PurchasingHttpTest("test_auth_csrf_supplier_acquire_review_receiving")
        self.f.setUp()
        self.store=self.f.store
        self.client=self.f.client
        self.quick=QuickPlanningRepository(self.store)
        self.orders=PORepository(self.store)
        self.snapshot={"schema":SCHEMA,"source":"KITCHEN_CANONICAL_READONLY",
            "generated_at":"2026-12-26T16:00:00+00:00",
            "components":[{"id":105,"name":"Mozzarella Fior di Latte","archived":False},
                          {"id":109,"name":"Arugula","archived":False}],
            "dishes":[{"id":88,"name":"Cannoli","code":"D-88"}]}
        self.store.s3.put_object(Bucket=self.store.bucket,Key=CATALOG_KEY,
                                 Body=json.dumps(self.snapshot).encode())
        self.supplier,self.company,self.site=self.f.fixtures()

    def tearDown(self):
        self.f.tearDown()

    def post(self,kind="COMPONENT",identifier="105",qty="6",version="0"):
        return self.f.post("/purchase-planning/save",
            kind=kind,id=identifier,quantity=qty,version=version)

    def test_compact_list_no_supplier_form_no_checkbox_and_alphabet(self):
        page=self.client.get("/purchase-planning")
        self.assertEqual(page.status_code,200)
        self.assertIn(b"Purchase Planning",page.data)
        self.assertIn(b"Mozzarella Fior di Latte",page.data)
        self.assertIn(b"Arugula",page.data)
        self.assertNotIn(b"Cannoli",page.data)
        self.assertEqual(len(self.quick.index()),2)
        self.assertIn(b'id="qp-letters"',page.data)
        self.assertIn(b'data-letter="Z"',page.data)
        self.assertIn(b'id="qp-wheel-list"',page.data)
        self.assertNotIn(b'id="planning-supplier"',page.data)
        self.assertNotIn(b'type="checkbox"',page.data)
        self.assertNotIn(b'Generate PO',page.data)
        css=self.client.get("/static/purchase-planning.css")
        self.assertEqual(css.status_code,200)
        self.assertIn(b"flex-wrap:wrap",css.data)
        js=self.client.get("/static/purchase-planning.js")
        self.assertEqual(js.status_code,200)
        self.assertIn(b"n<=100",js.data)

    def test_save_quantity_per_kitchen_item_without_PO_or_inventory(self):
        prior=self.f.application.extensions["inventory_repo"].postings(self.site["id"])
        self.assertEqual(prior,[])
        r=self.post()
        self.assertEqual(r.status_code,200,r.data)
        self.assertTrue(r.json["ok"])
        self.assertEqual(r.json["saved"]["quantity"],6)
        self.assertEqual(r.json["saved"]["version"],1)
        saved=self.quick.get("COMPONENT","105")
        self.assertEqual(saved["quantity"],6)
        self.assertEqual(saved["quantity_unit"],"supplier_packages")
        self.assertIsNone(saved["supplier_id"])
        self.assertIsNone(saved["location_id"])
        self.assertEqual(saved["status"],"SAVED_UNASSIGNED")
        self.assertEqual(len(self.orders.all()),0)
        self.assertEqual(self.store.invoices(),[])
        self.assertEqual(self.f.application.extensions["inventory_repo"].postings(self.site["id"]),prior)
        r=self.post(qty="8",version="1")
        self.assertEqual(r.status_code,200)
        self.assertEqual(self.quick.get("COMPONENT","105")["quantity"],8)
        self.assertEqual(self.quick.get("COMPONENT","105")["version"],2)
        page=self.client.get("/purchase-planning")
        self.assertIn(b'"quantity": 8',page.data)
        history=self.store.table.query(KeyConditionExpression=Key("pk").eq("PLANNING#COMPONENT:105")
                   & Key("sk").begins_with("EVENT#"))
        self.assertEqual(len(history.get("Items",[])),2)

    def test_no_silent_overwrite_or_double_save(self):
        self.assertEqual(self.post().status_code,200)
        conflict=self.post(qty="11",version="0")
        self.assertEqual(conflict.status_code,409)
        self.assertIn(b"Another operator",conflict.data)
        self.assertEqual(self.quick.get("COMPONENT","105")["quantity"],6)
        self.assertEqual(self.post(qty="11",version="1").status_code,200)

    def test_range_1_to_100_and_valid_kitchen_identity(self):
        for qty in ("0","101","2.5","-1","","1e2"):
            with self.subTest(qty=qty):
                r=self.post(qty=qty)
                self.assertEqual(r.status_code,422)
        self.assertEqual(self.post(qty="100").status_code,200)
        self.assertEqual(self.quick.get("COMPONENT","105")["quantity"],100)
        self.assertEqual(self.post(identifier="9999").status_code,422)

    def test_info_blank_when_no_real_supplier_product_reference(self):
        r=self.client.get("/purchase-planning/item/COMPONENT/105/info")
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json["item"]["name"],"Mozzarella Fior di Latte")
        self.assertIsNone(r.json["preferred"])
        self.assertEqual(r.json["alternatives"],[])

    def test_info_uses_signed_invoice_not_PO_quote(self):
        from supplier_invoice_catalog import SupplierInvoiceCatalog
        import uuid
        # Finalized PO price must NOT enter Planner, even if packaging was saved.
        self.store.table.put_item(Item={
            "pk":"PACKAGING#"+self.supplier["id"],"sk":"ITEM#COMPONENT#105",
            "kind":"COMPONENT","kitchen_id":"105","kitchen_name":"Mozzarella Fior di Latte",
            "unit":"kg","units_per_pack":"10","pack_unit":"case",
            "sku":"MZ-442","updated_at":"2026-12-25T11:20:00Z"})
        rows=[{"description":"Mozzarella Fior di Latte","kitchen_kind":"COMPONENT",
               "kitchen_id":"105","sku":"MZ-442","quantity":"2","unit":"case",
               "unit_price":"19.99"}]
        hdr={"supplier_id":self.supplier["id"],"company_id":self.company["id"],
             "location_id":self.location["id"]}
        order=self.orders.create(hdr,rows,"stage-owner")
        self.orders.save(order["id"],hdr,rows,"stage-owner",expected_version=1,finalize=True)
        self.assertIsNone(self.quick.index()[0]["price"])
        # Invoice becomes authoritative only after operator-signed verification.
        invoice,_=self.store.create_invoice(
            [("inv.pdf",b"%PDF-1.4\\nSigned fixture")],"stage-owner","SCANNER")
        confirmed={"supplier_id":self.supplier["id"],"company_id":self.company["id"],
          "location_id":self.location["id"],
          "header":{"invoice_number":"TEST-MZ-1","invoice_date":"2026-12-20","total":"128.00"},
          "lines":[{"index":0,"description":"MOZZ FDL 4x2.5 KG",
                    "source_item_code":"MZ-442","source_pack_size":"10 kg",
                    "quantity":"2","unit":"case","unit_price":"64.00",
                    "amount":"128.00","kind":"PRODUCT"}]}
        signed=self.store.verify(invoice["id"],"VERIFIED",confirmed,"stage-owner")
        catalog=SupplierInvoiceCatalog(self.store)
        catalog.ingest_verified(signed)
        ref=catalog.unmatched()[0]
        catalog.match(self.supplier["id"],ref["uid"],105,"stage-owner")
        self.f.post("/suppliers/"+self.supplier["id"]+"/delivery",
                    delivery_days="Tuesday and Friday",delivery_hours="08:00–11:00")
        r=self.client.get("/purchase-planning/item/COMPONENT/105/info")
        self.assertEqual(r.status_code,200)
        item=r.json["preferred"]
        self.assertEqual(item["supplier"],"Cheney Brothers")
        self.assertEqual(item["pack_size"],"10 kg")
        self.assertEqual(item["stock_unit"],"case")
        self.assertEqual(item["last_price"],"64.00")
        self.assertEqual(item["price_source"],"VERIFIED_INVOICE")
        self.assertEqual(item["last_price_date"],"2026-12-20")
        self.assertEqual(item["delivery_days"],"Tuesday and Friday")
        self.assertEqual(item["delivery_hours"],"08:00–11:00")
        self.assertIn("VERIFIED invoice",r.json["price_note"])

    def test_menu_dish_cannot_be_saved_as_product_or_opened_in_info(self):
        # Cannoli is a finished dish, not a purchasable Kitchen COMPONENT.
        resp=self.post(kind="DISH",identifier="88",qty="2",version="0")
        self.assertEqual(resp.status_code,422)
        self.assertIn(b"COMPONENT products only",resp.data)
        details=self.client.get("/purchase-planning/item/DISH/88/info")
        self.assertEqual(details.status_code,404)
        self.assertEqual(self.orders.all(),[])
        self.assertIsNone(self.store.table.get_item(
            Key={"pk":"PLANNING#DISH:88","sk":"META"},ConsistentRead=True).get("Item"))

    def test_retired_supplier_picker_endpoint_no_po(self):
        payload={"selected_json":"[]","supplier_id":self.supplier["id"]}
        r=self.f.post("/purchase-planning/generate",**payload)
        self.assertEqual(r.status_code,410)
        self.assertEqual(self.orders.all(),[])


if __name__=="__main__":
    unittest.main()
