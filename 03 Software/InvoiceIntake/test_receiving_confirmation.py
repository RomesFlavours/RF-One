"""Local, database-free regression checks for ACQ-005 Receiving Mobile."""
import unittest
from types import SimpleNamespace as Line
from receiving_confirmation import (
    ReceivingValidationError, selectable_invoice_lines, validate_receipt,
)


class ReceivingContractTests(unittest.TestCase):
    def setUp(self):
        self.lines = [
            Line(id=10, line_type="PRODUCT", quantity="12",
                 raw_description="Wine 750ml x 12 bottles"),
            Line(id=11, line_type="PRODUCT", quantity="0",
                 raw_description="Not delivered"),
            Line(id=12, line_type="SURCHARGE", quantity=None,
                 raw_description="Fuel fee"),
            Line(id=13, line_type="PRODUCT", quantity="8.125",
                 raw_description="Fish, billed by weight"),
        ]
        self.good = [
            {"purchase_line_id": 10, "received_quantity": "12"},
            {"purchase_line_id": 13, "received_quantity": "8.125"},
        ]

    def test_only_physical_positive_lines_are_selectable(self):
        self.assertEqual([x.id for x in selectable_invoice_lines(self.lines)], [10, 13])

    def test_matching_receipt(self):
        out = validate_receipt(self.lines, self.good)
        self.assertEqual([x.status for x in out], ["MATCH", "MATCH"])

    def test_difference_must_be_explicit_and_explained(self):
        with self.assertRaisesRegex(ReceivingValidationError, "explain"):
            validate_receipt(self.lines, [
                {"purchase_line_id": 10, "received_quantity": "10"},
                self.good[1],
            ])
        out = validate_receipt(self.lines, [
            {"purchase_line_id": 10, "received_quantity": "10", "note": "2 missing"},
            self.good[1],
        ])
        self.assertEqual(out[0].status, "SHORT")
        self.assertEqual(str(out[0].difference), "-2")

    def test_overage(self):
        out = validate_receipt(self.lines, [
            self.good[0],
            {"purchase_line_id": 13, "received_quantity": "9",
             "note": "Extra accepted"},
        ])
        self.assertEqual(out[1].status, "OVER")

    def test_damage_needs_extra_photo(self):
        with self.assertRaisesRegex(ReceivingValidationError, "own photo"):
            validate_receipt(self.lines, [
                {"purchase_line_id": 10, "received_quantity": "12",
                 "damaged_quantity": "2"},
                self.good[1],
            ])
        out = validate_receipt(self.lines, [
            {"purchase_line_id": 10, "received_quantity": "12",
             "damaged_quantity": "2", "damage_photo_reference": "photo1.jpg"},
            self.good[1],
        ])
        self.assertEqual(out[0].status, "DAMAGED")

    def test_missing_or_duplicate_confirmation_rejected(self):
        for c in [self.good[:1], [self.good[0], self.good[0]], self.good + [self.good[0]]]:
            with self.assertRaises(ReceivingValidationError):
                validate_receipt(self.lines, c)

    def test_negative_nan_and_overprecision_rejected(self):
        for qty in ("-1", "NaN", "Infinity", "0.00001", ""):
            with self.assertRaises(ReceivingValidationError):
                validate_receipt(self.lines, [
                    {"purchase_line_id": 10, "received_quantity": qty},
                    self.good[1],
                ])

    def test_not_received_not_auto_confirmed(self):
        with self.assertRaisesRegex(ReceivingValidationError, "explicit quantity"):
            validate_receipt(self.lines, [
                {"purchase_line_id": 10}, self.good[1],
            ])


if __name__ == "__main__":
    unittest.main()
