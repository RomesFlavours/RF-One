"""Regression checks for additive MyRF unification over the CURRENT r3 source schema."""
from datetime import date
from pathlib import Path
import unittest

from myrf_schedule_panel import summarize_work
from patch_canonical_r3 import MARKER, update_adapter, update_management_view


class NativeFlowTests(unittest.TestCase):
    def test_priorities_are_distinct_and_deduplicated(self):
        jobs=[
            dict(source="MANAGEMENT",id=1,title="Task A",scheduled_date=date(2026,12,27),due=date(2027,1,5)),
            dict(source="TRAINING",id=2,title="Course",scheduled_date=None,due=None),
            dict(source="PROJECT",id=3,title="Late",scheduled_date=date(2026,12,26),due=date(2026,12,25)),
        ]
        summary=summarize_work(jobs,day=date(2026,12,27))
        self.assertEqual(summary["myrf_work_total"],3)
        self.assertEqual(len(summary["myrf_scheduled_today"]),1)
        self.assertEqual(len(summary["myrf_deadline_late"]),1)
        self.assertEqual(len(summary["myrf_schedule_late"]),1)
        self.assertEqual(len(summary["myrf_needs_schedule"]),1)
        self.assertEqual(len(summary["myrf_agenda_actions"]),2)

    def test_stage_source_permissions_are_explicit(self):
        source=Path("/app/RF-One Web/myrf_schedule_panel.py").read_text()
        func=source.split("def canonical_items(db, account):",1)[1].split("def oversight_counts",1)[0]
        self.assertIn('access.account_may_use_domain_item(',func)
        self.assertIn('access.account_may_enter_domain(db, account, "PROJECTS")',func)
        self.assertIn("check_training_authorization",func)
        self.assertIn('link="/projects/"',func)
        self.assertEqual(update_adapter(source),source)

    def test_native_schedule_is_typed_and_only_date_field(self):
        source=Path("/app/RF-One Web/myrf_schedule_panel.py").read_text()
        persist=source.split("def persist_choice(",1)[1].split("def register_myrf_schedule_panel",1)[0]
        self.assertIn("row.scheduled_date = value",persist)
        self.assertNotIn('db.execute(text("UPDATE "',persist)
        self.assertNotIn("row.due_date =",persist)
        self.assertNotIn("row.percent_complete =",persist)
        self.assertNotIn("row.status =",persist)

    def test_home_and_daily_brief_keep_original_modules(self):
        root=Path("/app/RF-One Web/templates")
        home=(root/"home.html").read_text()
        brief=(root/"management_brief.html").read_text()
        self.assertIn(MARKER,home)
        self.assertIn(MARKER,brief)
        self.assertIn('id="rfone-modules"',home)
        self.assertIn('{% for domain in domains_view %}',home)
        self.assertIn('My Work · Today',home)
        self.assertIn('My scheduled execution and due work',brief)

    def test_management_routes_recheck_project_grant(self):
        source=Path("/app/RF-One Web/management_routes.py").read_text()
        self.assertIn("MYRF_FLOW_PROJECT_GATE_20261227",source)
        self.assertIn("if not access.account_may_enter_domain(db, account, 'PROJECTS'):",source)
        self.assertEqual(update_management_view(source),source)


if __name__=="__main__":
    unittest.main()
