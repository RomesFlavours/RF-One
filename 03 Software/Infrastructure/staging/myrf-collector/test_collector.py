"""Contract regression for source-review collector. No real data changes."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import myrf_operational_collector as ops


class CollectorTests(TestCase):
    def test_no_global_finance_access_for_non_owner(self):
        with patch.object(ops, "can_control", side_effect=AssertionError("should not call")):
            self.assertIsNone(ops.owner_review(None, SimpleNamespace(id=1,is_owner=False)))

    def test_only_explicit_source_state_predicates(self):
        groups=ops._all_signals()
        self.assertEqual(len({x["code"] for x in groups}),len(groups))
        self.assertIn("BANK",{x["code"] for x in groups})
        self.assertIn("COMPENSATION",{x["code"] for x in groups})
        self.assertIn("SELECTION",{x["code"] for x in groups})
        self.assertIn("PURCHASING",{x["code"] for x in groups})
        self.assertIn("EMPLOYEES",{x["code"] for x in groups})
        self.assertIn("TIPS",{x["code"] for x in groups})
        for group in groups:
            self.assertTrue(group["checks"])
            for label,model,predicate in group["checks"]:
                self.assertTrue(label)
                self.assertTrue(model.__tablename__)
                self.assertIsNotNone(predicate)

    def test_no_mutating_source_actions(self):
        script=Path("/app/RF-One Web/myrf_operational_collector.py").read_text()
        self.assertNotIn("session.add(", script)
        self.assertNotIn("db.add(", script)
        self.assertNotIn("db.commit(", script)
        self.assertNotIn("create_attention(", script)
        self.assertNotIn("route_attention(", script)

    def test_module_navigation_and_roles_preserved(self):
        home=Path("/app/RF-One Web/templates/home.html").read_text()
        brief=Path("/app/RF-One Web/templates/management_brief.html").read_text()
        page=Path("/app/RF-One Web/templates/myrf_operations.html").read_text()
        self.assertIn("MYRF_COLLECTOR_20261227",home)
        self.assertIn("MYRF_COLLECTOR_20261227",brief)
        self.assertIn("RF-One modules",home)
        self.assertIn('id="rfone-modules"',home)
        self.assertIn('{% for domain in domains_view %}',home)
        self.assertIn("Operational Inbox",page)
        self.assertIn("Partial source visibility",page)

    def test_guard_limited_to_own_path(self):
        from staging_guard import allowed_path
        self.assertTrue(allowed_path("/myrf/operations","GET"))
        self.assertFalse(allowed_path("/myrf/unreleased","GET"))


if __name__=="__main__":
    import unittest
    unittest.main()
