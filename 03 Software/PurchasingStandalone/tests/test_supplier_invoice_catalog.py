"""Signed VERIFIED invoices alone enrich commercial products in Purchase Planning.

Tests preserve Kitchen's independent full ingredient list, human-confirmed
mapping, invoice date ordering, supplier alternatives and no Inventory writes.
"""
import json
import unittest
from test_http import PurchasingHttpTest
from supplier_invoice_catalog import SupplierInvoiceCatalog,identity
from quick_planning import QuickPlanningRepository
from kitchen_items_connector import SCHEMA,CATALOG_KEY
from purchase_orders import PORepository


class VerifiedInvoiceCatalogTests(unittest.TestCase):
    def setUp(self):
        self.f=PurchasingHttpTest("test_auth_csrf_supplier_acquire_review_receiving")
        self.f.setUp()
        self.store=self.f.store
        self.client=self.f.client
        self.catalog=SupplierInvoiceCatalog(self.store)
        self.planner=QuickPlanningRepository(self.store)
        self.order=PORepository(self.store)
        self.supplier,self.company,self.site=self.f.fixtures()
        kitchen={"schema":SCHEMA,"generated_at":"2026-12-26T16:30:00+00:00",
            "components":[{"id":105,"name":"Mozzarella Fior di Latte","archived":False},
                          {"id":106,"name":"Pistachio Paste","archived":False}],
            "dishes":[{"id":77,"name":"Cannoli","code":"D-77"}]}
        self.store.s3.put_object(Bucket=self.store.bucket,Key=CATALOG_KEY,
                                  Body=json.dumps(kitchen).encode())

    def tearDown(self):
        self.f.tearDown()

    def invoice(self,date,number,price="64.00",pack="10 kg",sku="MZ-442",
                supplier=None,description="MOZZ FDL 4 x 2.5 KG",verified=True):
        supplier=supplier or self.supplier
        inv,_=self.store.create_invoice(
           [(number+".pdf",b"%PDF-1.4 fake "+number.encode())],
           "stage-owner","SCANNER")
        confirmed={
           "supplier_id":supplier["id"],"company_id":self.company["id"],
           "location_id":self.site["id"],
           "header":{"invoice_number":number,"invoice_date":date,"total":"128.00"},
           "lines":[{"index":0,"description":description,
                     "source_item_code":sku,"source_pack_size":pack,
                     "quantity":"2","unit":"case","unit_price":price,
                     "amount":"128.00","kind":"PRODUCT"}],
        }
        if verified:
            return self.store.verify(inv["id"],"VERIFIED",confirmed,"stage-owner")
        return self.store.verify(inv["id"],"PARTIAL",confirmed,"stage-owner")

    def test_supplier_match_and_new_unpurchased_kitchen_ingredient(self):
        before=self.planner.index()
        self.assertEqual({x["name"] for x in before},
                         {"Mozzarella Fior di Latte","Pistachio Paste"})
        self.assertTrue(all(x["price"] is None and x["packaging"] is None for x in before))
        signed=self.invoice("2026-12-16","TEST-0001")
        result=self.catalog.ingest_verified(signed)
        self.assertEqual(result["indexed_products"],1)
        self.assertEqual(len(self.catalog.unmatched()),1)
        row=self.planner.index()[0]
        self.assertIsNone(row["price"],"Unmatched supplier invoice cannot be attached to a Kitchen item")
        product=self.catalog.unmatched()[0]
        self.catalog.match(self.supplier["id"],product["uid"],105,"stage-owner")
        displayed={x["name"]:x for x in self.planner.index()}
        mozzarella=displayed["Mozzarella Fior di Latte"]
        self.assertEqual(mozzarella["price"],"64.00")
        self.assertEqual(mozzarella["packaging"]["pack_size"],"10 kg")
        self.assertEqual(mozzarella["packaging"]["stock_unit"],"case")
        self.assertEqual(mozzarella["price_source"],"VERIFIED_INVOICE")
        self.assertIsNone(displayed["Pistachio Paste"]["price"])
        self.assertIsNone(displayed["Pistachio Paste"]["packaging"])
        self.assertEqual(len(self.catalog.line_history(self.supplier["id"],product["uid"])),1)
        self.assertEqual(self.f.application.extensions["inventory_repo"].postings(self.site["id"]),[])

    def test_newest_verified_invoice_updates_prices_pack_but_keeps_history(self):
        first=self.invoice("2026-12-16","TEST-A",price="64.00",pack="10 kg")
        self.catalog.ingest_verified(first)
        profile=self.catalog.unmatched()[0]
        self.catalog.match(self.supplier["id"],profile["uid"],105,"stage-owner")
        newer=self.invoice("2026-12-20","TEST-B",price="71.00",pack="4 x 2.5 kg")
        self.catalog.ingest_verified(newer)
        older=self.invoice("2026-12-01","TEST-C",price="40.00",pack="8 kg")
        self.catalog.ingest_verified(older)
        result=self.planner.detail("COMPONENT","105")
        self.assertEqual(result["preferred"]["last_price"],"71.00")
        self.assertEqual(result["preferred"]["pack_size"],"4 x 2.5 kg")
        self.assertEqual(result["preferred"]["last_price_date"],"2026-12-20")
        self.assertEqual(result["preferred"]["price_invoice_number"],"TEST-B")
        self.assertEqual(len(self.catalog.line_history(self.supplier["id"],profile["uid"])),3)
        self.assertEqual(self.catalog.ingest_verified(newer)["indexed_products"],1)
        self.assertEqual(len(self.catalog.line_history(self.supplier["id"],profile["uid"])),3)
        self.assertEqual(result["item"]["name"],"Mozzarella Fior di Latte")
        self.assertEqual(self.f.application.extensions["inventory_repo"].postings(self.site["id"]),[])

    def test_po_price_never_used_and_partial_invoice_never_used(self):
        rows=[{"description":"Mozzarella Fior di Latte","kitchen_kind":"COMPONENT",
               "kitchen_id":"105","sku":"MZ-442","quantity":"2",
               "unit":"case","unit_price":"19.99"}]
        hdr={"supplier_id":self.supplier["id"],"company_id":self.company["id"],
             "location_id":self.site["id"]}
        draft=self.order.create(hdr,rows,"stage-owner")
        self.order.save(draft["id"],hdr,rows,"stage-owner",
                        expected_version=1,finalize=True)
        self.assertIsNone(next(x for x in self.planner.index() if x["id"]=="105")["price"],
            "PO unit price must never feed the Planner")
        partial=self.invoice("2026-12-25","BAD-MISSING-PAGE",verified=False,price="200.00")
        with self.assertRaises(ValueError):
            self.catalog.ingest_verified(partial)
        self.assertEqual(self.catalog.unmatched(),[])

    def test_supplier_alternatives_use_distinct_verified_invoice_sources(self):
        self.invoice("2026-12-16","SUP-A")
        self.catalog.ingest_verified(self.store.invoices()[0])
        first=self.catalog.unmatched()[0]
        self.catalog.match(first["supplier_id"],first["uid"],105,"stage-owner")
        self.f.post("/suppliers",name="Another Vendor")
        supplier=next(x for x in self.store.suppliers() if x["name"]=="Another Vendor")
        self.f.post(f"/suppliers/{supplier['id']}/companies",company_id=self.company["id"])
        signed=self.invoice("2026-12-22","SUP-B",price="62.00",pack="6 kg",
                            sku="MV-9",supplier=supplier)
        self.catalog.ingest_verified(signed)
        match=next(x for x in self.catalog.unmatched() if x["supplier_id"]==supplier["id"])
        self.catalog.match(supplier["id"],match["uid"],105,"stage-owner")
        info=self.planner.detail("COMPONENT","105")
        self.assertEqual(info["preferred"]["last_price"],"62.00")
        self.assertEqual(info["preferred"]["supplier"],"Another Vendor")
        self.assertEqual(info["alternatives"][0]["last_price"],"64.00")
        self.assertEqual(info["alternatives"][0]["supplier"],"Cheney Brothers")

    def test_verified_invoice_product_mapping_routes(self):
        invoice=self.invoice("2026-12-16","TEST-ROUTE")
        self.catalog.ingest_verified(invoice)
        r=self.client.get("/supplier-products")
        self.assertEqual(r.status_code,200)
        self.assertIn(b"MOZZ FDL",r.data)
        self.assertIn(b"Mozzarella Fior di Latte",r.data)
        match=self.catalog.unmatched()[0]
        result=self.f.post(f"/supplier-products/{self.supplier['id']}/{match['uid']}/match",
                           kitchen_id="105")
        self.assertEqual(result.status_code,200)
        self.assertEqual(self.catalog.matched()[0]["kitchen_id"],"105")
        history=self.client.get(
            f"/supplier-products/{self.supplier['id']}/{match['uid']}/history")
        self.assertEqual(history.status_code,200)
        self.assertIn(b"TEST-ROUTE",history.data)

if __name__=="__main__":unittest.main()
