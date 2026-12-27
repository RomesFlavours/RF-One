"""MyRF explicit source-exception to Management follow-up contract tests."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import myrf_source_followup as workflow


class FollowUpContract(TestCase):
    def test_reference_is_stable_and_source_is_whitelisted(self):
        self.assertEqual(workflow.source_reference("BANK","bank_monthly_source_periods",24),
                         "MYRF:BANK:bank_monthly_source_periods:24")
        spec=workflow._case_selector("BANK",2)
        self.assertIsNotNone(spec)
        self.assertEqual(spec[2].__tablename__,"bank_monthly_source_periods")
        self.assertIsNone(workflow._case_selector("BANK",999))
        self.assertIsNone(workflow._case_selector("TIPS",0))
        self.assertIsNone(workflow._case_selector("UNRECOGNIZED",0))

    def test_not_an_unverified_auto_approval(self):
        source=Path("/app/RF-One Web/myrf_source_followup.py").read_text()
        self.assertIn("mg.create_activity(db,actor,form)",source)
        self.assertIn("with_for_update()",source)
        self.assertIn("m.ManagementActivity.reference == reference",source)
        self.assertIn("assignees(db,domain)",source)
        self.assertNotIn("row.status =",source)
        self.assertNotIn("source.status =",source)
        self.assertNotIn("payment_provider",source)
        self.assertNotIn("submit_payment(",source)

    def test_invalid_role_never_enters_source(self):
        from types import SimpleNamespace
        from werkzeug.exceptions import Forbidden
        with patch.object(workflow,"can_control",return_value=True):
            with self.assertRaises(Forbidden):
                workflow.create_followup(
                    None,SimpleNamespace(is_owner=False),domain="BANK",
                    check_index=2,row_id=5,assigned=1,due_date="2027-01-05",priority="NORMAL")


if __name__=="__main__":
    import unittest
    unittest.main()
