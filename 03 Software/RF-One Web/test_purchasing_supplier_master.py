"""Purchasing global Supplier + standalone Bank optional integration regressions.

Runs against disposable SQLite; no AWS, no credentials, no production data.
"""
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from rfone_data_store import models as m
from rfone_data_store.bank_reconciliation.optional_supplier_evidence import for_unknown_who
from purchasing_master import (
    MASTER_TABLES, PurchasingSupplierMaster, PurchasingSupplierAlias,
    PurchasingSupplierLegacy, PurchasingSupplierCompany,
    add_master, add_alias, add_company, link_legacy, supplier_candidates,
)


class PurchasingSupplierTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        m.Base.metadata.create_all(
            self.engine, tables=[
                m.LegalEntity.__table__, m.Restaurant.__table__,
                m.Supplier.__table__, *MASTER_TABLES,
            ],
        )
        self.db = Session(self.engine)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_supplier_can_serve_multiple_companies_without_duplicate(self):
        vendor = add_master(self.db, "Cheney Brothers")
        a = m.LegalEntity(legal_name="Angeli e Demoni LLC", status="ACTIVE")
        b = m.LegalEntity(legal_name="RF Mount Dora LLC", status="ACTIVE")
        self.db.add_all([a, b])
        self.db.flush()
        add_company(self.db, vendor.id, a.id, customer_number="WP")
        add_company(self.db, vendor.id, b.id, customer_number="MD")
        self.assertEqual(self.db.query(PurchasingSupplierMaster).count(), 1)
        self.assertEqual(self.db.query(PurchasingSupplierCompany).count(), 2)

    def test_exact_alias_is_supplier_evidence_not_who(self):
        vendor = add_master(self.db, "Cheney Brothers")
        add_alias(self.db, vendor.id, "CHENEY BROS INC")
        result = supplier_candidates(self.db, "CHENEY BROS INC")
        self.assertEqual(result["status"], "EXACT_SUPPLIER_EVIDENCE_ONLY")
        self.assertEqual(result["candidates"][0]["supplier_id"], vendor.id)
        self.assertIsNone(result["who"])
        self.assertIsNone(result["why"])
        self.assertFalse(result["accounting_decision"])

    def test_duplicate_or_conflicting_alias_rejected(self):
        a = add_master(self.db, "Cheney Brothers")
        b = add_master(self.db, "Gordon Food Service")
        add_alias(self.db, a.id, "CHENEY BROS")
        with self.assertRaises(ValueError):
            add_alias(self.db, b.id, "CHENEY BROS")
        with self.assertRaises(ValueError):
            add_master(self.db, "CHENEY BROS")

    def test_legacy_candidate_unverified_and_no_bank_needed(self):
        legacy = m.Supplier(name="Prime Line", status="ACTIVE")
        self.db.add(legacy)
        self.db.flush()
        found = supplier_candidates(self.db, "Prime Line")
        self.assertEqual(found["candidates"][0]["identity_status"], "LEGACY_UNVERIFIED")
        self.assertIsNone(found["who"])
        master = add_master(self.db, "Prime Line Distributors")
        link_legacy(self.db, master.id, legacy.id)
        found_after = supplier_candidates(self.db, "Prime Line")
        self.assertEqual(found_after["status"], "SUPPLIER_SUGGESTIONS_REVIEW")

    def test_bank_without_purchasing_is_healthy(self):
        result = for_unknown_who(descriptor="ANY WHO", bank_who_resolved=False)
        self.assertEqual(result["status"], "PURCHASING_UNAVAILABLE")
        self.assertEqual(result["candidates"], [])

    def test_bank_queries_suppliers_only_if_who_unknown(self):
        called = []
        def port(name):
            called.append(name)
            return {"candidates": [{"supplier_name": "Cheney Brothers"}]}
        result = for_unknown_who(
            descriptor="CHENEY BROS", bank_who_resolved=True, supplier_lookup=port)
        self.assertEqual(result["status"], "BANK_WHO_ALREADY_KNOWN")
        self.assertEqual(called, [])
        result = for_unknown_who(
            descriptor="CHENEY BROS", bank_who_resolved=False, supplier_lookup=port)
        self.assertEqual(result["status"], "SUPPLIER_EVIDENCE_AVAILABLE")
        self.assertEqual(called, ["CHENEY BROS"])
        self.assertFalse(result["accounting_decision"])

    def test_optional_provider_failure_does_not_break_bank(self):
        def broken(name):
            raise RuntimeError("Purchasing offline")
        result = for_unknown_who(
            descriptor="CHENEY BROS", bank_who_resolved=False,
            supplier_lookup=broken)
        self.assertEqual(result["status"], "PURCHASING_UNAVAILABLE")

if __name__ == "__main__":
    unittest.main()
