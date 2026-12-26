"""Purchase Orders full HTTP flow against disposable, independent DynamoDB/S3."""
import unittest
from purchase_orders import PORepository
from test_http import PurchasingHttpTest


class PurchaseOrderHttpTests(unittest.TestCase):
    def setUp(self):
        # Reuse the existing throwaway moto AWS fixture, not a shared database.
        self.fixture=PurchasingHttpTest("test_auth_csrf_supplier_acquire_review_receiving")
        self.fixture.setUp()
        self.client=self.fixture.client
        self.repo=PORepository(self.fixture.store)

    def tearDown(self):
        self.fixture.tearDown()

    def data(self,supplier,company,location):
        return {
            "supplier_id":supplier["id"],
            "company_id":company["id"],
            "location_id":location["id"],
            "expected_date":"2027-01-06",
            "buyer_reference":"MD-2027-001",
            "supplier_note":"Deliver before lunch",
            "internal_note":"This should NOT appear on printed supplier PO",
            "line_description[]":["Extra Virgin Olive Oil","Special Wine"],
            "line_sku[]":["OIL-1","WINE-2"],
            "line_quantity[]":["2","3"],
            "line_unit[]":["case","bottle"],
            "line_unit_price[]":["12.50",""],
            "line_notes[]":["1 liter","750 ml"],
        }

    def test_tablet_create_edit_finalize_and_print(self):
        self.assertEqual(self.client.get("/purchase-orders").status_code,302)
        self.assertEqual(self.client.get("/purchase-orders/new").status_code,302)
        supplier,company,location=self.fixture.fixtures()
        page=self.client.get("/purchase-orders/new")
        self.assertEqual(page.status_code,200)
        self.assertIn(b"po-add-bottom",page.data)
        self.assertIn(b"line_quantity[]",page.data)
        self.assertIn(b"po-sticky-actions",page.data)
        self.assertIn(b"po-tablet.css",page.data)
        self.assertEqual(self.client.post("/purchase-orders",data={"company_id":company["id"]}).status_code,400)
        payload=self.data(supplier,company,location)
        created=self.fixture.post("/purchase-orders",**payload)
        self.assertEqual(created.status_code,200)
        orders=self.repo.all()
        self.assertEqual(len(orders),1)
        po=orders[0]
        self.assertTrue(po["number"].startswith("PO-"))
        self.assertEqual(po["status"],"DRAFT")
        self.assertEqual(int(po["version"]),1)
        self.assertEqual(int(po["estimated_minor"]),2500)
        self.assertEqual(int(po["unpriced_count"]),1)
        self.assertEqual(len(po["lines"]),2)
        self.assertEqual(po["location_id"],location["id"])
        self.assertEqual(len(self.repo.events(po["id"])),1)

        # Drafts may be printed, but the document clearly says DRAFT.
        printed=self.client.get(f'/purchase-orders/{po["id"]}/print')
        self.assertEqual(printed.status_code,200)
        self.assertIn(b"DRAFT",printed.data)
        self.assertIn(b"USD 25.00",printed.data)
        self.assertIn(b"Pending",printed.data)
        self.assertIn(b"Deliver before lunch",printed.data)
        self.assertNotIn(b"This should NOT appear on printed supplier PO",printed.data)
        guest=self.fixture.application.test_client()
        self.assertEqual(guest.get(f'/purchase-orders/{po["id"]}/print').status_code,302)

        payload["line_quantity[]"]=["4","3"]
        payload["line_unit_price[]"]=["12.50","17.00"]
        stale=self.fixture.post(f'/purchase-orders/{po["id"]}',version="0",action="save",**payload)
        self.assertEqual(stale.status_code,422)
        self.assertEqual(int(self.repo.get(po["id"])["version"]),1)
        saved=self.fixture.post(f'/purchase-orders/{po["id"]}',version="1",action="save",**payload)
        self.assertEqual(saved.status_code,200)
        updated=self.repo.get(po["id"])
        self.assertEqual(updated["status"],"DRAFT")
        self.assertEqual(int(updated["estimated_minor"]),10100)
        self.assertEqual(int(updated["unpriced_count"]),0)
        self.assertEqual(int(updated["version"]),2)

        finalize=self.fixture.post(f'/purchase-orders/{po["id"]}',version="2",action="finalize",**payload)
        self.assertEqual(finalize.status_code,200)
        final=self.repo.get(po["id"])
        self.assertEqual(final["status"],"FINALIZED")
        self.assertEqual(int(final["version"]),3)
        self.assertTrue(final["finalized_at"])
        self.assertEqual(final["finalized_by"],"stage-owner")
        self.assertEqual(len(self.repo.events(po["id"])),3)
        final_screen=self.client.get(f'/purchase-orders/{po["id"]}')
        self.assertIn(b"View / Print PO",final_screen.data)
        self.assertNotIn(b"po-finalize",final_screen.data)
        final_print=self.client.get(f'/purchase-orders/{po["id"]}/print')
        self.assertIn(b"USD 101.00",final_print.data)
        self.assertIn(b"FINALIZED",final_print.data)
        locked=self.fixture.post(f'/purchase-orders/{po["id"]}',version="3",action="save",**payload)
        self.assertEqual(locked.status_code,409)
        self.assertEqual(int(self.repo.get(po["id"])["version"]),3)

    def test_finalize_requires_product_and_positive_quantity(self):
        s,c,loc=self.fixture.fixtures()
        payload=self.data(s,c,loc)
        payload["line_description[]"]=[""]
        payload["line_sku[]"]=[""]
        payload["line_quantity[]"]=[""]
        payload["line_unit[]"]=["ea"]
        payload["line_unit_price[]"]=[""]
        payload["line_notes[]"]=[""]
        self.fixture.post("/purchase-orders",**payload)
        po=self.repo.all()[0]
        self.assertEqual(len(po["lines"]),0)
        response=self.fixture.post(f'/purchase-orders/{po["id"]}',version="1",action="finalize",**payload)
        self.assertEqual(response.status_code,422)
        self.assertIn(b"at least one product",response.data)
        self.assertEqual(self.repo.get(po["id"])["status"],"DRAFT")
        self.assertEqual(len(self.repo.events(po["id"])),1)

    def test_supplier_company_and_site_cannot_be_misassigned(self):
        s,c,loc=self.fixture.fixtures()
        self.fixture.post("/companies",name="Other Business LLC")
        other=next(z for z in self.fixture.store.companies() if z["name"]=="Other Business LLC")
        payload=self.data(s,c,loc)
        payload["company_id"]=other["id"]
        res=self.fixture.post("/purchase-orders",**payload)
        self.assertEqual(res.status_code,422)
        self.assertIn(b"not associated",res.data)
        self.assertEqual(self.repo.all(),[])
        # Link the Supplier, but try another company's delivery location.
        self.fixture.post(f'/suppliers/{s["id"]}/companies',company_id=other["id"])
        res=self.fixture.post("/purchase-orders",**payload)
        self.assertEqual(res.status_code,422)
        self.assertIn(b"delivery location must belong",res.data)
        self.assertEqual(self.repo.all(),[])

    def test_stale_or_missing_line_columns_are_not_accepted(self):
        s,c,loc=self.fixture.fixtures()
        payload=self.data(s,c,loc)
        payload.pop("line_quantity[]")
        response=self.fixture.post("/purchase-orders",**payload)
        self.assertEqual(response.status_code,422)
        self.assertIn(b"order line is incomplete",response.data)
        self.assertEqual(self.repo.all(),[])


if __name__=="__main__":
    unittest.main()
