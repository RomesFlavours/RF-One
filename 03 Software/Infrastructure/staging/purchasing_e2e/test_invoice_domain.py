"""Domain-level tests: invoice verification, confidence, zero items and damage."""
import unittest
from purchasing_invoice_store import (
    amount_minor, dec_quantity, commercial_key, review_confidence,
    normalize_confirmed, receiving_confirmation, source_fingerprint,
    commercial_totals_check,
)


def extracted():
    return {
      "header":{"supplier_name":"BBC Wine Imports","invoice_number":"7143",
                "invoice_date":"2026-12-16","total":"1580.00"},
      "fields":[{"key":"supplier_name","text":"BBC Wine Imports","page":1,
                 "bbox":[100,40,750,140],"readability":"CLEAR"}],
      "lines":[
       {"description":"Wine","quantity":"6","unit":"bottle",
        "unit_price":"24.00","amount":"144.00","kind":"PRODUCT",
        "page":1,"bbox":[10,10,800,100],"readability":"CLEAR"},
       {"description":"Out of stock","quantity":"0","unit":"bottle",
        "unit_price":"22.00","amount":"0.00","kind":"PRODUCT",
        "page":1,"bbox":[10,150,800,180],"readability":"CLEAR"},
       {"description":"Fuel charge","quantity":None,"unit":None,
        "unit_price":None,"amount":"7.00","kind":"SURCHARGE",
        "page":1,"bbox":[10,200,800,240],"readability":"CLEAR"},
      ],
      "issues":[],"complete":True,
    }


class InvoiceDomainTest(unittest.TestCase):
    def test_heuristic_is_not_probability(self):
        c=review_confidence(extracted())
        self.assertEqual(c["type"],"HEURISTIC_NOT_PROBABILITY")
        self.assertTrue(0<c["score"]<=100)
    def test_incomplete_invoice_caps_confidence(self):
        x=extracted();x["complete"]=False
        self.assertLessEqual(review_confidence(x)["score"],35)
    def test_source_hash_is_deterministic_ordered(self):
        self.assertEqual(source_fingerprint([b"abc",b"def"]),
                         source_fingerprint([b"abc",b"def"]))
        self.assertNotEqual(source_fingerprint([b"abc",b"def"]),
                            source_fingerprint([b"def",b"abc"]))
    def test_manual_review_preserves_zero_and_nonproduct_line(self):
        x=extracted()
        h={k:str(v or "") for k,v in x["header"].items()}
        lines=[{k:str(p.get(k) or "") for k in
                ("description","quantity","unit","unit_price","amount")} for p in x["lines"]]
        result=normalize_confirmed(x,h,lines)
        self.assertEqual(len(result["lines"]),3)
        self.assertEqual(result["lines"][1]["quantity"],"0")
        self.assertEqual(result["lines"][2]["kind"],"SURCHARGE")
    def test_receiving_requires_every_nonzero_physical_line(self):
        x=extracted()
        h={k:str(v or "") for k,v in x["header"].items()}
        lines=[{k:str(p.get(k) or "") for k in
                ("description","quantity","unit","unit_price","amount")} for p in x["lines"]]
        c=normalize_confirmed(x,h,lines)
        with self.assertRaisesRegex(ValueError,"explicit"):
            receiving_confirmation(c,[])
        status,got=receiving_confirmation(c,[{
            "index":0,"received_quantity":"6","damaged_quantity":"0"
        }])
        self.assertEqual(status,"VERIFIED")
        self.assertEqual(len(got),1)
    def test_receiving_short_needs_reason(self):
        x=extracted()
        h={k:str(v or "") for k,v in x["header"].items()}
        lines=[{k:str(p.get(k) or "") for k in
                ("description","quantity","unit","unit_price","amount")} for p in x["lines"]]
        c=normalize_confirmed(x,h,lines)
        with self.assertRaisesRegex(ValueError,"Explain"):
            receiving_confirmation(c,[{"index":0,"received_quantity":"4"}])
        status,got=receiving_confirmation(c,[{
            "index":0,"received_quantity":"4","note":"2 missing"
        }])
        self.assertEqual(status,"WITH_DIFFERENCES")
        self.assertEqual(got[0]["difference"],"-2")
    def test_invoice_fingerprint_does_not_depend_on_scan(self):
        h=extracted()["header"]
        self.assertEqual(commercial_key(3,5,h),commercial_key(3,5,h))
        self.assertNotEqual(commercial_key(3,5,h),commercial_key(3,6,h))
    def test_commercial_total_checked_before_bank_publication(self):
        x=extracted()
        h={k:str(v or "") for k,v in x["header"].items()}
        lines=[{k:str(p.get(k) or "") for k in
                ("description","quantity","unit","unit_price","amount")} for p in x["lines"]]
        reviewed=normalize_confirmed(x,h,lines)
        self.assertEqual(commercial_totals_check(reviewed)["status"],"MISMATCH")
        reviewed["header"]["total"]="151.00"
        self.assertEqual(commercial_totals_check(reviewed)["status"],"OK")

    def test_staging_sqlite_schema_invoice_source_and_canonical_receipt(self):
        from sqlalchemy import create_engine, inspect
        from rfone_data_store import models as m
        from purchasing_master import MASTER_TABLES
        from purchasing_invoice_store import INVOICE_TABLES
        engine=create_engine("sqlite:///:memory:")
        needed=[m.LegalEntity.__table__,m.Restaurant.__table__,
                m.Supplier.__table__,m.RFOneAccount.__table__,
                m.PurchaseDocument.__table__,m.PurchaseLine.__table__,
                m.ReceivingRecord.__table__,m.ReceivingLine.__table__,
                *MASTER_TABLES,*INVOICE_TABLES]
        m.Base.metadata.create_all(bind=engine,tables=needed,checkfirst=True)
        tables=set(inspect(engine).get_table_names())
        self.assertIn("purchasing_invoice_intakes",tables)
        self.assertIn("purchasing_physical_receipts",tables)
        self.assertIn("receiving_lines",tables)
        constraints=inspect(engine).get_check_constraints("receiving_lines")
        source=" ".join(x.get("sqltext","") for x in constraints)
        self.assertIn("purchase_line_id IS NOT NULL",source)
        self.assertIn("photo_evidence IS NOT NULL",source)
        engine.dispose()

    def test_money_rounding(self):
        self.assertEqual(amount_minor("$1,580.00"),158000)
        self.assertEqual(str(dec_quantity("16.0800")),"16.0800")

if __name__=="__main__":
    unittest.main()
