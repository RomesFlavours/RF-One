"""Tests for the independent MyRF store (no operational tables or external DB)."""
import os
from datetime import date
import unittest
from types import SimpleNamespace
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

import myrf_schedule_panel as panel


class PersonalScheduleTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        panel.SCHEDULE.create(self.engine)
        with self.engine.begin() as conn:
            conn.execute(text("CREATE TABLE untouched_source (id INTEGER PRIMARY KEY, title TEXT)"))
            conn.execute(text("INSERT INTO untouched_source (id,title) VALUES (3,'Important source')"))

    def test_date_parsing(self):
        self.assertEqual(panel.validate_date("2027-01-03"), date(2027, 1, 3))
        self.assertIsNone(panel.validate_date(""))
        with self.assertRaises(ValueError):
            panel.validate_date("2027-02-31")

    def test_upsert_and_cross_account_isolation(self):
        with Session(self.engine) as db:
            panel.persist_choice(db, 11, "PROJECT", 3, date(2027, 1, 3))
            panel.persist_choice(db, 22, "PROJECT", 3, date(2027, 1, 4))
            db.commit()
        with Session(self.engine) as db:
            rows = list(db.execute(panel.SCHEDULE.select()).mappings())
            self.assertEqual(len(rows), 2)
            own = panel.attach_schedule(db, SimpleNamespace(id=11),
                [dict(source="PROJECT",id=3,title="Important source",due=None,status="Open")])
            self.assertEqual(own[0]["scheduled_date"], date(2027, 1, 3))
            self.assertEqual(db.execute(text("SELECT title FROM untouched_source")).scalar_one(),
                             "Important source")
            panel.persist_choice(db, 11, "PROJECT", 3, date(2027, 1, 8))
            panel.persist_choice(db, 22, "PROJECT", 3, None)
            db.commit()
        with Session(self.engine) as db:
            rows = list(db.execute(panel.SCHEDULE.select()).mappings())
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["scheduled_date"], date(2027, 1, 8))

    def test_invalid_source_rejected(self):
        with Session(self.engine) as db:
            with self.assertRaises(ValueError):
                panel.persist_choice(db, 11, "BANK", 3, date(2027, 1, 3))

    def test_staging_guard_rejects_nonstaging(self):
        a = os.environ.pop("RFONE_STAGING_WORLD_MODE", None)
        try:
            with self.assertRaises(RuntimeError):
                panel.bootstrap_staging_table(None)
        finally:
            if a is not None:
                os.environ["RFONE_STAGING_WORLD_MODE"] = a


if __name__ == "__main__":
    unittest.main()
