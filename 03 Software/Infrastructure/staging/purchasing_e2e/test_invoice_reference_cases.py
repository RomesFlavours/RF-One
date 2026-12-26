"""Invoice samples provided by the Product Owner: arithmetic regression.

These are **manually verified facts**, NOT OCR of the attached originals.
Real photo/PDF image reading must be separately validated on staging.
"""
import unittest
from purchasing_invoice_store import commercial_totals_check, review_confidence


def confirmed(lines, total, tax=None):
    result={"header":{"total":total,"tax":tax},"lines":[]}
    for v,kind in lines:
        result["lines"].append({"description":kind,"amount":v,"kind":
          "SURCHARGE" if kind in ("Fuel","Delivery") else "PRODUCT"})
    return result


class SupplierInvoiceSamples(unittest.TestCase):
    def test_cheney(self):
        invoice=confirmed([("483.52","Oil"),("144.40","Soppressata"),
                           ("7.00","Fuel")],"634.92")
        self.assertEqual(commercial_totals_check(invoice)["status"],"OK")

    def test_prime_line(self):
        invoice=confirmed([("2212.44","Products"),("8.50","Fuel")],"2220.94")
        self.assertEqual(commercial_totals_check(invoice)["status"],"OK")

    def test_samuels_seafood(self):
        invoice=confirmed([("83.15","Branzino"),("124.72","Salmon"),
                           ("149.90","Shrimp"),("2.99","Delivery")],"360.76")
        self.assertEqual(commercial_totals_check(invoice)["status"],"OK")

    def test_trader_joes_receipt_tax_distinct(self):
        invoice=confirmed([("37.88","Goods")],"38.92",tax="1.04")
        self.assertEqual(commercial_totals_check(invoice)["status"],"OK")

    def test_bbc_wine_with_zero_quantity_rows(self):
        rows=["144","264","312","234","116","156","114","0","240","0","0","0"]
        invoice=confirmed([(n,"Wine") for n in rows],"1580.00")
        self.assertEqual(commercial_totals_check(invoice)["status"],"OK")

    def test_gordon_page_one_of_two_never_auto_verifies(self):
        # User supplied only page 1 of 2, displayed total is page subtotal.
        extraction={"header":{"supplier_name":"Gordon Food Service",
             "total":"1004.30","invoice_number":"9039354564",
             "invoice_date":"2026-08-26"},"fields":[],"lines":[],
             "complete":False,"issues":["Page 2 missing"]}
        self.assertLessEqual(review_confidence(extraction)["score"],35)

    def test_ben_e_keith_page_one_of_two_never_auto_verifies(self):
        extraction={"header":{"supplier_name":"Ben E. Keith",
             "invoice_number":"57978854","invoice_date":"2026-08-26","total":None},
             "fields":[],"lines":[],"complete":False,
             "issues":["Invoice continues on missing page"]}
        self.assertLessEqual(review_confidence(extraction)["score"],35)


if __name__ == "__main__":
    unittest.main()
