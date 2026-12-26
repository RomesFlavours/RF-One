"""PO domain regression: exact money, incomplete prices, dates and no external writes."""
import unittest
from purchase_orders import order_lines, order_header


class PurchaseOrderDomainTests(unittest.TestCase):
    def test_decimal_quantity_rounds_minor_units(self):
        d=order_lines([{"description":"Olive oil","quantity":"1.5","unit":"case",
                        "unit_price":"12.50"}],required=True)
        self.assertEqual(d["estimated_minor"],1875)
        self.assertEqual(d["lines"][0]["quantity"],"1.5")
        self.assertEqual(d["lines"][0]["unit_price"],"12.50")
        self.assertEqual(d["unpriced_count"],0)

    def test_unpriced_is_not_free(self):
        d=order_lines([{"description":"Special wine","quantity":"3","unit":"case","unit_price":""}],required=True)
        self.assertEqual(d["lines"][0]["estimated_line_minor"],None)
        self.assertEqual(d["estimated_minor"],0)
        self.assertEqual(d["unpriced_count"],1)

    def test_empty_initial_tablet_row_is_ignored_in_draft(self):
        d=order_lines([{"description":"","quantity":"","unit":"ea",
                        "unit_price":"","notes":"","sku":""}])
        self.assertEqual(d["lines"],[])
        with self.assertRaisesRegex(ValueError,"at least one"):
            order_lines([{"description":"","unit":"ea"}],required=True)

    def test_invalid_or_zero_quantity_rejected(self):
        for raw in ("0","-2","nan","1.12345",""):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                order_lines([{"description":"Wine","quantity":raw,"unit_price":"13.00"}],required=True)

    def test_negative_price_rejected(self):
        with self.assertRaises(ValueError):
            order_lines([{"description":"Olive oil","quantity":"1","unit_price":"-1.00"}],required=True)

    def test_no_silent_truncation(self):
        with self.assertRaisesRegex(ValueError,"70"):
            order_lines([{"description":"P","quantity":"1"} for _ in range(71)])

    def test_buyer_site_and_dates_are_explicit(self):
        h=order_header({"supplier_id":"sup","company_id":"buyer",
                        "location_id":"site","expected_date":"2027-01-08",
                        "supplier_note":"Deliver before 10am","internal_note":"test"})
        self.assertEqual(h["currency"],"USD")
        self.assertEqual(h["location_id"],"site")
        self.assertEqual(h["supplier_note"],"Deliver before 10am")
        with self.assertRaises(ValueError):
            order_header({"supplier_id":"sup","company_id":"buyer","expected_date":"2027-22-01"})

    def test_product_description_and_pricing_required_when_present(self):
        with self.assertRaisesRegex(ValueError,"description"):
            order_lines([{"sku":"WINE-1","quantity":"2","unit_price":"10.00"}],required=True)
        with self.assertRaises(ValueError):
            order_lines([{"description":"Test","quantity":"1","unit_price":"5,1.2"}],required=True)


if __name__=="__main__":
    unittest.main()
