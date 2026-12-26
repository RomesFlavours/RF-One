import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from domain import (norm, cents, quantity, source_hash, commercial_hash,
                    confidence, validate_review, expected_physical_lines,
                    validate_receiving, arithmetic)


def sample():
    return {"header": {"supplier_name":"BBC Wine Imports", "invoice_number":"7143", "invoice_date":"2026-12-16", "total":"27.00"},
            "complete":True, "issues":[],
            "fields":[{"key":"supplier_name","text":"BBC Wine Imports","bbox":[20,20,700,100],"readability":"CLEAR"}],
            "lines": [
                {"description":"Oil","quantity":"2","unit":"bottles","unit_price":"12.50","amount":"25.00","kind":"PRODUCT", "bbox":[5,200,600,260],"readability":"CLEAR"},
                {"description":"Out of stock","quantity":"0","unit":"bottles","unit_price":"4.00","amount":"0.00","kind":"PRODUCT","bbox":[5,270,600,320],"readability":"CLEAR"},
                {"description":"Fuel","quantity":None,"unit":None,"unit_price":None,"amount":"2.00","kind":"SURCHARGE","bbox":[5,330,600,370],"readability":"CLEAR"}
            ]}


def review(extraction=None, **kwargs):
    e=extraction or sample()
    lines=[{key:row.get(key) for key in ("description","quantity","unit","unit_price","amount")} for row in e["lines"]]
    return validate_review(e,e["header"].copy(),lines,supplier_id="v1",company_id="c1",**kwargs)

class PurchasingDomainTests(unittest.TestCase):
    def test_supplier_names_are_normalized_without_fuzzy_merging(self):
        self.assertEqual(norm("  Chénéy Bros., Inc.  "), "CHENEY BROS INC")
        self.assertNotEqual(norm("Cheney Bros"),norm("Cheney Brothers"))
    def test_source_digest_depends_on_file_order_and_content(self):
        self.assertEqual(source_hash([b"a",b"b"]),source_hash([b"a",b"b"]))
        self.assertNotEqual(source_hash([b"a",b"b"]),source_hash([b"b",b"a"]))
    def test_money_and_quantities_without_float_rounding(self):
        self.assertEqual(cents("$1,580.00"),158000)
        self.assertEqual(str(quantity("16.0800")),"16.0800")
        self.assertIsNone(quantity("-1"))
    def test_commercial_dedup_is_about_vendor_buyer_invoice_date_and_amount(self):
        h=sample()["header"]
        self.assertNotEqual(commercial_hash("s1","company1",h),commercial_hash("s1","company2",h))
    def test_line_totals_include_surcharge_and_zero_qty(self):
        state,v=review();self.assertEqual(state,"VERIFIED")
        self.assertEqual(len(v["lines"]),3)
        self.assertEqual(v["arithmetic"]["status"],"OK")
        self.assertEqual([x["index"] for x in expected_physical_lines(v)],[0])
    def test_missing_page_is_not_archivable(self):
        e=sample();e["complete"]=False
        self.assertLessEqual(confidence(e)["score"],30)
        with self.assertRaisesRegex(ValueError,"incomplete"):
            review(e)
        state,v=review(e,incomplete_note="Page 2 of 2 missing")
        self.assertEqual(state,"PARTIAL")
    def test_arithmetic_mismatch_requires_explanation_and_is_not_verified(self):
        e=sample();e["header"]["total"]="270.00"
        with self.assertRaisesRegex(ValueError,"discrepancy"):
            review(e)
        state,v=review(e,exception_note="Please check source invoice")
        self.assertEqual(state,"EXCEPTION")
        self.assertEqual(v["arithmetic"]["status"],"MISMATCH")
    def test_receiving_no_autofilled_quantities(self):
        _,confirmed=review()
        with self.assertRaisesRegex(ValueError,"Every physical"):
            validate_receiving(confirmed,[])
        status,lines=validate_receiving(confirmed,[{"index":0,"received":"2","damaged":"0"}])
        self.assertEqual(status,"VERIFIED")
        self.assertEqual(len(lines),1)
    def test_receiving_variance_requires_reason(self):
        _,confirmed=review()
        with self.assertRaisesRegex(ValueError,"Explain difference"):
            validate_receiving(confirmed,[{"index":0,"received":"1","damaged":"0"}])
        status,rows=validate_receiving(confirmed,[{"index":0,"received":"1","damaged":"0","note":"One missing"}])
        self.assertEqual(status,"WITH_DIFFERENCES")
        self.assertEqual(rows[0]["difference"],"-1")
    def test_damaged_goods_require_real_photo(self):
        _,confirmed=review()
        with self.assertRaisesRegex(ValueError,"Damage photo"):
            validate_receiving(confirmed,[{"index":0,"received":"2","damaged":"1"}])
        status,_=validate_receiving(confirmed,[{"index":0,"received":"2","damaged":"1","photo_key":"evidence/photo.jpg"}])
        self.assertEqual(status,"WITH_DIFFERENCES")
    def test_not_confusing_Bill_To_with_Ship_To(self):
        e=sample();e["header"].update({"bill_to":"Angeli e Demoni LLC","ship_to":"Mount Dora, FL"})
        state,v=review(e)
        self.assertEqual(state,"VERIFIED")
        self.assertNotEqual(v["header"]["bill_to"],v["header"]["ship_to"])

if __name__ == "__main__":unittest.main()
