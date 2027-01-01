"""Run: python -m unittest discover -s '03 Software/Treasury/tests' -v"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from treasury_core import make_request, normalize_money, transition, observe_provider, unique_source_key, TreasuryError, Status


def sample():
    return make_request(source_module="TIPS", source_reference="WP:2026-12-31:42",
                        payer_company_id="WP", beneficiary_reference="employee:123",
                        amount="45.31", purpose="Tips", requested_by="operator")


class TreasuryCoreTests(unittest.TestCase):
    def test_money_is_exact(self):
        self.assertEqual(str(normalize_money("2.10")), "2.10")
        for bad in ("0", "-1", "1.001", "NaN", "Infinity", "abc"):
            with self.subTest(bad=bad), self.assertRaises(TreasuryError):
                normalize_money(bad)

    def test_unique_source_scope(self):
        self.assertEqual(unique_source_key("WP", "TIPS", "42"),
                         unique_source_key("WP", "TIPS", "42"))
        self.assertNotEqual(unique_source_key("WP", "TIPS", "42"),
                            unique_source_key("MD", "TIPS", "42"))

    def test_central_approval_only(self):
        p, event = sample()
        self.assertEqual(p.status, Status.PENDING_APPROVAL)
        self.assertEqual(event.action, "CREATE")
        with self.assertRaises(TreasuryError):
            transition(p, action="APPROVE", actor="operator", permission="TREASURY_APPROVE")
        with self.assertRaises(TreasuryError):
            transition(p, action="APPROVE", actor="manager", permission="TIPS_APPROVE")
        p, event = transition(p, action="APPROVE", actor="owner", permission="TREASURY_APPROVE")
        self.assertEqual(p.status, Status.APPROVED)
        self.assertEqual(p.approved_by, "owner")
        self.assertEqual(event.previous_status, "PENDING_APPROVAL")
        with self.assertRaises(TreasuryError):
            transition(p, action="APPROVE", actor="owner", permission="TREASURY_APPROVE")

    def test_rejection_requires_reason(self):
        p, _ = sample()
        with self.assertRaises(TreasuryError):
            transition(p, action="REJECT", actor="owner", permission="TREASURY_APPROVE")
        p, _ = transition(p, action="REJECT", actor="owner", permission="TREASURY_APPROVE", reason="Wrong company")
        self.assertEqual(p.status, Status.REJECTED)

    def test_no_payment_without_approval_and_outcome_evidence(self):
        p, _ = sample()
        with self.assertRaises(TreasuryError):
            transition(p, action="START_EXECUTION", actor="owner", permission="TREASURY_EXECUTE")
        with self.assertRaises(TreasuryError):
            observe_provider(p, provider_status="completed", provider_transaction_id="txn-1", actor="system")
        p, _ = transition(p, action="APPROVE", actor="owner", permission="TREASURY_APPROVE")
        p, _ = transition(p, action="START_EXECUTION", actor="system", permission="TREASURY_EXECUTE")
        with self.assertRaises(TreasuryError):
            observe_provider(p, provider_status="completed", provider_transaction_id="", actor="system")
        p, _ = observe_provider(p, provider_status="completed", provider_transaction_id="txn-1", actor="system")
        self.assertEqual(p.status, Status.COMPLETED)
        with self.assertRaises(TreasuryError):
            observe_provider(p, provider_status="pending", provider_transaction_id="txn-1", actor="system")
        p, _ = observe_provider(p, provider_status="reversed", provider_transaction_id="txn-1", actor="system")
        self.assertEqual(p.status, Status.REVERSED)


if __name__ == "__main__":
    unittest.main()
