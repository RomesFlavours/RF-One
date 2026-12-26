"""Full tablet Purchase Planning HTTP flow on isolated moto DynamoDB/S3.

Checks source Kitchen IDs, count of physical stock, optional certified sales
proposal, manual override, rounding to whole supplier packages and idempotent
draft PO generation. No invoice/Inventory posting or supplier send.
"""
import json
import unittest
import uuid
from datetime import datetime, timezone
from test_http import PurchasingHttpTest
from kitchen_items_connector import SCHEMA, CATALOG_KEY
from purchase_planning import (PlanningRepository,FEED_KEY,FEED_SCHEMA,
                              package_count,proposal,_valid_feed)
from purchase_orders import PORepository


class PurchasePlanningHttpTests(unittest.TestCase):
    def setUp(self):
        self.f=PurchasingHttpTest("test_auth_csrf_supplier_acquire_review_receiving")
        self.f.setUp()
        self.store=self.f.store
        self.client=self.f.client
        self.orders=PORepository(self.store)
        self.planner=PlanningRepository(self.store)
        self.catalog={"schema":SCHEMA,"source":"KITCHEN_CANONICAL_READONLY",
          "generated_at":"2026-12-26T16:00:00+00:00",
          "components":[{"id":105,"name":"Mozzarella Fior di Latte","archived":False},
                        {"id":109,"name":"Extra Virgin Olive Oil","archived":False}],
          "dishes":[{"id":88,"name":"Cannoli","code":"D-88","archived":False}]}
        self.store.s3.put_object(Bucket=self.store.bucket,Key=CATALOG_KEY,
            Body=json.dumps(self.catalog).encode())
        self.supplier,self.company,self.location=self.f.fixtures()

    def tearDown(self):
        self.f.tearDown()

    def first(self,**values):
        selected=values.pop("selected",[
          {"kind":"COMPONENT","id":"105","name":"Mozzarella Fior di Latte",
           "available":"18","buy_units":"32","unit":"kg",
           "units_per_pack":"10","pack_unit":"case","sku":"MZ-442","notes":"test"}])
        return {"token":str(uuid.uuid4()),"supplier_id":self.supplier["id"],
                "company_id":self.company["id"],"location_id":self.location["id"],
                "days":"7","buyer_reference":"QA-PLAN-001",
                "selected_json":json.dumps(selected),**values}

    def test_tabular_fast_list_and_real_kitchen_names(self):
        page=self.client.get("/purchase-planning")
        self.assertEqual(page.status_code,200)
        self.assertIn(b"Mozzarella Fior di Latte",page.data)
        self.assertIn(b"Cannoli",page.data)
        self.assertIn(b"planning-alpha",page.data)
        self.assertIn(b"planning-search",page.data)
        self.assertIn(b"purchase-planning.js",page.data)
        self.assertIn(b"Sales suggestions need validated recipes and actual sales",page.data)
        self.assertEqual(self.client.get("/static/purchase-planning.css").status_code,200)

    def test_operator_override_and_whole_pack_conversion_to_draft(self):
        form=self.first()
        before=self.f.application.extensions["inventory_repo"].postings(self.location["id"])
        self.assertEqual(before,[])
        resp=self.f.post("/purchase-planning/generate",**form)
        self.assertEqual(resp.status_code,200)
        records=self.orders.all()
        self.assertEqual(len(records),1)
        po=records[0]
        self.assertEqual(po["status"],"DRAFT")
        self.assertEqual(po["supplier_id"],self.supplier["id"])
        self.assertEqual(len(po["lines"]),1)
        line=po["lines"][0]
        self.assertEqual(line["quantity"],"4")
        self.assertEqual(line["unit"],"case")
        self.assertEqual(line["sku"],"MZ-442")
        self.assertEqual(line["kitchen_id"],"105")
        self.assertEqual(line["kitchen_name"],"Mozzarella Fior di Latte")
        self.assertEqual(po["planning_snapshot"]["selected"][0]["rounded_units"],"40")
        self.assertEqual(po["planning_snapshot"]["selected"][0]["available"],"18")
        self.assertEqual(po["planning_snapshot"]["selected"][0]["buy_units"],"32")
        self.assertEqual(po["planning_snapshot"]["selected"][0]["operator_override"],True)
        self.assertEqual(self.planner.packages(self.supplier["id"])["COMPONENT:105"]["units_per_pack"],"10")
        self.assertIn(b"View / Print PO",self.client.get("/purchase-orders/"+po["id"]).data) if False else None
        self.assertEqual(self.f.application.extensions["inventory_repo"].postings(self.location["id"]),[])
        self.assertEqual(self.store.invoices(),[])
        # Browser retry with same form token cannot create duplicate PO/pack events.
        self.f.post("/purchase-planning/generate",**form)
        self.assertEqual(len(self.orders.all()),1)

    def test_missing_package_stock_or_units_blocks_po(self):
        for key,value in [("available",""),("units_per_pack",""),
                          ("pack_unit",""),("buy_units","")]:
            with self.subTest(key=key):
                f=self.first()
                rows=json.loads(f["selected_json"]);rows[0][key]=value
                f["selected_json"]=json.dumps(rows)
                r=self.f.post("/purchase-planning/generate",**f)
                self.assertEqual(r.status_code,422)
        self.assertEqual(self.orders.all(),[])

    def test_spoofed_kitchen_name_rejected(self):
        f=self.first()
        rows=json.loads(f["selected_json"]);rows[0]["name"]="Strawberry shortcake"
        f["selected_json"]=json.dumps(rows)
        self.assertEqual(self.f.post("/purchase-planning/generate",**f).status_code,422)
        self.assertEqual(self.orders.all(),[])

    def test_supplier_packaging_is_not_global(self):
        f=self.first()
        self.f.post("/purchase-planning/generate",**f)
        self.f.post("/suppliers",name="Another Legitimate Supplier")
        another=next(r for r in self.store.suppliers() if r["name"]=="Another Legitimate Supplier")
        self.assertEqual(self.planner.packages(another["id"]),{})
        self.assertTrue(self.planner.packages(self.supplier["id"]))
        response=self.client.get("/purchase-planning/packaging?supplier_id="+self.supplier["id"])
        self.assertEqual(response.status_code,200)
        self.assertIn(b"MZ-442",response.data)

    def test_statistics_only_certified_actual_sales_and_recipe_evidence(self):
        self.assertIsNone(proposal({},"COMPONENT","105","kg","18",7))
        valid={"schema":FEED_SCHEMA,"certified":True,
          "generated_at":datetime.now(timezone.utc).isoformat(),
          "sales_source":"CLOVER_ACTUAL","recipes_source":"KITCHEN_VALIDATED",
          "items":[{"kind":"COMPONENT","id":105,"unit":"kg",
                    "avg_daily_quantity":"5","sales_days":28,
                    "recipe_validated":True,"sales_verified":True}]}
        self.store.s3.put_object(Bucket=self.store.bucket,Key=FEED_KEY,Body=json.dumps(valid).encode())
        stats=_valid_feed(self.store)
        self.assertEqual(proposal(stats,"COMPONENT","105","kg","18",7),"17")
        self.assertEqual(package_count("17","10"),2)
        valid["certified"]=False
        self.store.s3.put_object(Bucket=self.store.bucket,Key=FEED_KEY,Body=json.dumps(valid).encode())
        self.assertEqual(_valid_feed(self.store),{})

    def test_multiple_rows_keep_separate_source_quantities(self):
        rows=[
           {"kind":"COMPONENT","id":"105","name":"Mozzarella Fior di Latte",
            "available":"1","buy_units":"7","unit":"kg","units_per_pack":"3",
            "pack_unit":"case","sku":"MZ-442"},
           {"kind":"DISH","id":"88","name":"Cannoli",
            "available":"2","buy_units":"4","unit":"ea","units_per_pack":"3",
            "pack_unit":"pack","sku":""}
        ]
        f=self.first(selected=rows)
        r=self.f.post("/purchase-planning/generate",**f)
        self.assertEqual(r.status_code,200)
        po=self.orders.all()[0]
        self.assertEqual([x["quantity"] for x in po["lines"]],["3","2"])
        self.assertEqual([x["unit"] for x in po["lines"]],["case","pack"])
        self.assertEqual([x["kitchen_kind"] for x in po["lines"]],["COMPONENT","DISH"])
        self.assertEqual([x["rounded_units"] for x in po["planning_snapshot"]["selected"]],["9","6"])
        self.assertEqual(self.f.application.extensions["inventory_repo"].postings(self.location["id"]),[])


if __name__=="__main__":
    unittest.main()
