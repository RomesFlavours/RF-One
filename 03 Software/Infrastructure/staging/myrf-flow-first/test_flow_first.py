"""Focused RF1W MyRF regression tests. All writes are in throwaway SQLite."""
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

import myrf_schedule_panel as panel
from patch_work_flow import MARKER, update_home, update_brief


class WorkFlowTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        panel.SCHEDULE.create(self.engine)
        with self.engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE management_activities("
                "id INTEGER PRIMARY KEY, title TEXT, scheduled_date DATE, "
                "due_date DATE, status TEXT)"))
            conn.execute(text(
                "INSERT INTO management_activities VALUES "
                "(5,'Real original task','2026-12-30','2026-12-31','ASSIGNED')"))

    def test_schedule_is_personal_and_never_updates_source(self):
        with Session(self.engine) as db:
            account = SimpleNamespace(id=100)
            items = [dict(source="MANAGEMENT", id=5, title="Real original task",
                          due=date(2026,12,31), status="ASSIGNED")]
            native = panel.attach_schedule(db, account, items)
            self.assertEqual(native[0]["scheduled_date"], date(2026,12,30))
            panel.persist_choice(db, 100, "MANAGEMENT", 5, date(2026,12,29))
            own = panel.attach_schedule(db, account, items)
            self.assertEqual(own[0]["scheduled_date"], date(2026,12,29))
            self.assertEqual(
                db.execute(text("SELECT scheduled_date FROM management_activities WHERE id=5")).scalar_one(),
                "2026-12-30")
            self.assertEqual(
                panel.attach_schedule(db, SimpleNamespace(id=200), items)[0]["scheduled_date"],
                date(2026,12,30))
            panel.persist_choice(db, 100, "MANAGEMENT", 5, None)
            self.assertIsNone(
                panel.attach_schedule(db, account, items)[0]["scheduled_date"])
            self.assertEqual(db.execute(text("SELECT due_date FROM management_activities")).scalar_one(),
                             "2026-12-31")

    def test_authority_is_source_ref_not_title(self):
        with Session(self.engine) as db:
            with self.assertRaises(ValueError):
                panel.persist_choice(db, 100, "BANK", 5, date(2026,12,29))
            with self.assertRaises(ValueError):
                panel.persist_choice(db, 100, "PROJECT", -1, date(2026,12,29))

    def test_today_distinct_from_deadline(self):
        jobs=[
            dict(source="MANAGEMENT",id=1,title="Scheduled task",
                 scheduled_date=date(2026,12,27),due=date(2027,1,4)),
            dict(source="TRAINING",id=2,title="Training",
                 scheduled_date=None,due=None),
            dict(source="PROJECT",id=3,title="Overdue",
                 scheduled_date=date(2026,12,26),due=date(2026,12,25)),
        ]
        s=panel.summarize_work(jobs, day=date(2026,12,27))
        self.assertEqual(len(s["myrf_scheduled_today"]), 1)
        self.assertEqual(len(s["myrf_needs_schedule"]), 1)
        self.assertEqual(len(s["myrf_deadline_late"]), 1)
        self.assertEqual(len(s["myrf_schedule_late"]), 1)
        self.assertEqual(len(s["myrf_agenda_actions"]), 2)
        self.assertEqual(s["myrf_work_total"], 3)

    def test_preserves_module_catalogue_and_brief(self):
        home = Path("/app/RF-One Web/templates/home.html").read_text()
        brief = Path("/app/RF-One Web/templates/management_brief.html").read_text()
        self.assertIn(MARKER, home)
        self.assertIn(MARKER, brief)
        self.assertIn('id="rfone-modules"', home)
        self.assertIn('{% for domain in domains_view %}',home)
        self.assertIn('My Work · Today', home)
        self.assertIn('My scheduled execution and due work', brief)
        self.assertEqual(update_home(home),home)
        self.assertEqual(update_brief(brief),brief)

    def test_private_table_nullable(self):
        columns = {x.name:x for x in panel.SCHEDULE.columns}
        self.assertTrue(columns["scheduled_date"].nullable)


if __name__ == "__main__":
    unittest.main()
