"""Read-only Kitchen reference catalog and tablet PO selection on isolated moto AWS.

The Kitchen catalog is a copy of IDs and familiar names, never a matching
or Inventory conversion. No Kitchen database / Bank connection in test runtime.
"""
import json
import unittest
from test_http import PurchasingHttpTest
from purchase_orders import PORepository
from kitchen_items_connector import CATALOG_KEY, SCHEMA, read_catalog


class KitchenItemsPOHttpTests(unittest.TestCase):
    def setUp(self):
        self.f=PurchasingHttpTest("test_auth_csrf_supplier_acquire_review_receiving")
        self.f.setUp()
        self.store=self.f.store
        self.client=self.f.client
        self.orders=PORepository(self.store)
        self.catalog={
            "schema":SCHEMA,"generated_at":"2026-12-26T16:30:00+00:00",
            "components":[{"id":105,"name":"Mozzarella Fior di Latte","archived":False},
                          {"id":109,"name":"Extra Virgin Olive Oil","archived":False},
                          {"id":333,"name":"Archived ingredient","archived":True}],
            "dishes":[{"id":88,"name":"Amatriciana","code":"D-88","archived":False}],
        }
        self.snapshot(self.catalog)

    def snapshot(self,catalog):
        self.store.s3.put_object(Bucket=self.store.bucket,Key=CATALOG_KEY,
            Body=json.dumps(catalog).encode(),ContentType="application/json")

    def tearDown(self):
        self.f.tearDown()

    def payload(self,supplier,company,site):
        return {
            "supplier_id":supplier["id"],"company_id":company["id"],
            "location_id":site["id"],
            "line_description[]":["Mozzarella Fior di Latte","Extra Virgin Olive Oil"],
            "line_sku[]":["MZ-442",""],
            "line_quantity[]":["2","1"],
            "line_unit[]":["case","ea"],
            "line_unit_price[]":["12.50",""],
            "line_notes[]":["Supplier package not yet matched","Requires later vendor mapping"],
            "line_kitchen_kind[]":["COMPONENT","COMPONENT"],
            "line_kitchen_id[]":["105","109"],
        }

    def test_po_tablet_renders_real_names_with_stable_ids(self):
        supplier,company,site=self.f.fixtures()
        page=self.client.get("/purchase-orders/new")
        self.assertEqual(page.status_code,200)
        self.assertIn(b"Mozzarella Fior di Latte",page.data)
        self.assertNotIn(b"Amatriciana",page.data)
        self.assertIn(b'data-id="105"',page.data)
        self.assertNotIn(b'data-id="88"',page.data)
        self.assertNotIn(b"Archived ingredient",page.data)
        self.assertIn(b"po-kitchen-items.js",page.data)
        self.assertIn(b"po-kitchen-modal",page.data)
        self.assertEqual(len(read_catalog(self.store)["items"]),3)
        saved=self.f.post("/purchase-orders",**self.payload(supplier,company,site))
        self.assertEqual(saved.status_code,200)
        po=self.orders.all()[0]
        self.assertEqual(po["lines"][0]["kitchen_kind"],"COMPONENT")
        self.assertEqual(po["lines"][0]["kitchen_id"],"105")
        self.assertEqual(po["lines"][0]["kitchen_name"],"Mozzarella Fior di Latte")
        self.assertEqual(po["lines"][0]["sku"],"MZ-442")
        self.assertEqual(po["lines"][1]["kitchen_kind"],"COMPONENT")
        self.assertEqual(po["lines"][1]["kitchen_name"],"Extra Virgin Olive Oil")
        self.assertEqual(po["lines"][1]["sku"],"")
        self.assertEqual(po["lines"][0]["unit"],"case")
        self.assertEqual(po["lines"][1]["unit"],"ea")
        self.assertEqual(po["lines"][0]["quantity"],"2")

    def test_finished_dish_cannot_be_ordered_as_kitchen_product(self):
        supplier,company,site=self.f.fixtures()
        payload=self.payload(supplier,company,site)
        payload["line_description[]"][1]="Amatriciana"
        payload["line_kitchen_kind[]"][1]="DISH"
        payload["line_kitchen_id[]"][1]="88"
        result=self.f.post("/purchase-orders",**payload)
        self.assertEqual(result.status_code,422)
        self.assertIn(b"not a finished menu dish",result.data)
        self.assertEqual(self.orders.all(),[])

    def test_forged_kitchen_name_rejected(self):
        supplier,company,site=self.f.fixtures()
        payload=self.payload(supplier,company,site)
        payload["line_description[]"][0]="Unrelated cheaper item"
        response=self.f.post("/purchase-orders",**payload)
        self.assertEqual(response.status_code,422)
        self.assertEqual(self.orders.all(),[])

    def test_unknown_or_archived_id_rejected(self):
        supplier,company,site=self.f.fixtures()
        payload=self.payload(supplier,company,site)
        payload["line_kitchen_id[]"][0]="333"
        payload["line_description[]"][0]="Archived ingredient"
        response=self.f.post("/purchase-orders",**payload)
        self.assertEqual(response.status_code,422)
        self.assertEqual(self.orders.all(),[])

    def test_manual_entry_still_works_without_kitchen_snapshot(self):
        supplier,company,site=self.f.fixtures()
        self.store.s3.delete_object(Bucket=self.store.bucket,Key=CATALOG_KEY)
        page=self.client.get("/purchase-orders/new")
        self.assertEqual(page.status_code,200)
        self.assertIn(b"not synchronized",page.data)
        payload=self.payload(supplier,company,site)
        payload["line_description[]"]=["Vendor-only product"]
        payload["line_sku[]"]=["XX-1"]
        payload["line_quantity[]"]=["3"]
        payload["line_unit[]"]=["case"]
        payload["line_unit_price[]"]=["12"]
        payload["line_notes[]"]=[""]
        payload["line_kitchen_kind[]"]=[""]
        payload["line_kitchen_id[]"]=[""]
        res=self.f.post("/purchase-orders",**payload)
        self.assertEqual(res.status_code,200)
        self.assertEqual(self.orders.all()[0]["lines"][0]["description"],"Vendor-only product")
        self.assertEqual(self.orders.all()[0]["lines"][0]["kitchen_id"],"")

    def test_invalid_catalog_rejected_without_invented_kitchen_items(self):
        self.f.auth()
        self.snapshot({"schema":"wrong","generated_at":"2026-12-26T16:30:00Z","components":[{"id":1,"name":"Fake"}]})
        page=self.client.get("/purchase-orders/new")
        self.assertEqual(page.status_code,200)
        self.assertNotIn(b'data-id="1"',page.data)
        self.assertIn(b"snapshot is invalid",page.data)


if __name__=="__main__":
    unittest.main()
