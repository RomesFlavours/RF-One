#!/usr/bin/env python
"""Run the COMPENSATION_PER_LOCATION_001 synthetic scenarios
(`rfone_data_store/compensation_per_location_validation.py`), then verify the
local migration `c2l120261213` on its own disposable SQLite database:

  * open runs get a Location only when their LLC has exactly one Location;
    an ambiguous or unlinked LLC keeps NULL (explicit selection required);
  * approved runs and their snapshots are never touched; no pay date is
    ever invented;
  * downgrade removes the new columns again.

Disposable databases only (created under the OS temp directory and deleted
afterwards). Never touches AWS or the canonical local database.

Usage:
    python test_compensation_per_location.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

from rfone_data_store.compensation_per_location_validation import run_validation
from rfone_data_store.database import (
    cleanup_disposable_test_database_url,
    create_configured_engine,
    create_session_factory,
    redact_database_url,
    resolve_test_database_url,
)

HERE = Path(__file__).resolve().parent
BEFORE, AFTER = "r2e120261205", "c2l120261213"


def _alembic(url: str, action: str, revision: str) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(HERE / "alembic.ini"))
    cfg.set_main_option("script_location", str(HERE / "migrations"))
    previous = os.environ.get("ALEMBIC_DATABASE_URL_OVERRIDE")
    os.environ["ALEMBIC_DATABASE_URL_OVERRIDE"] = url
    try:
        getattr(command, action)(cfg, revision)
    finally:
        if previous is None:
            os.environ.pop("ALEMBIC_DATABASE_URL_OVERRIDE", None)
        else:
            os.environ["ALEMBIC_DATABASE_URL_OVERRIDE"] = previous


def _migration_checks() -> tuple[list[str], list[str]]:
    passed, failed = [], []

    def check(description: str, condition: bool, detail: object = "") -> None:
        (passed if condition else failed).append(description if condition else f"{description} {detail}")

    fd, path = tempfile.mkstemp(suffix=".db", prefix="rfone_test_comp_per_location_migration_")
    os.close(fd)
    os.remove(path)
    url = f"sqlite:///{path.replace(os.sep, '/')}"
    try:
        _alembic(url, "upgrade", BEFORE)
        engine = create_engine(url)
        with engine.begin() as c:
            c.execute(text("INSERT INTO merchants (id, name, active) VALUES (1, 'M', 1)"))
            for lid, name in ((1, 'Unique Loc'), (2, 'Ambig Loc A'), (3, 'Ambig Loc B')):
                c.execute(text("INSERT INTO locations (id, merchant_id, name, active) VALUES (:i, 1, :n, 1)"), {"i": lid, "n": name})
            for le in (1, 2, 3):
                c.execute(text("INSERT INTO legal_entities (id, legal_name, status) VALUES (:i, :n, 'ACTIVE')"),
                          {"i": le, "n": f"LLC {le}"})
            # LLC 1: one Location. LLC 2: two Locations (ambiguous). LLC 3: no Restaurant.
            for rid, le in ((1, 1), (2, 2), (3, 2)):
                c.execute(text("INSERT INTO restaurants (id, name, legal_entity_id) VALUES (:i, :n, :l)"),
                          {"i": rid, "n": f"R{rid}", "l": le})
            for rid, lid in ((1, 1), (2, 2), (3, 3)):
                c.execute(text("INSERT INTO restaurant_locations (restaurant_id, location_id, is_primary) "
                               "VALUES (:r, :l, 1)"), {"r": rid, "l": lid})
            for run_id, le, status in ((1, 1, 'OPEN'), (2, 1, 'CALCULATED'), (3, 2, 'OPEN'), (4, 3, 'OPEN'),
                                       (5, 1, 'APPROVED')):
                c.execute(text("INSERT INTO payroll_calculation_runs (id, legal_entity_id, period_start, period_end, "
                               "status) VALUES (:i, :l, '2026-09-01 00:00:00', '2026-09-14 00:00:00', :s)"),
                          {"i": run_id, "l": le, "s": status})
            c.execute(text("INSERT INTO approved_compensation_snapshots (id, compensation_preparation_run_id, "
                           "legal_entity_id, period_start, period_end, approved_by, approved_at) VALUES "
                           "(1, 5, 1, '2026-09-01 00:00:00', '2026-09-14 00:00:00', 'legacy', '2026-09-15 00:00:00')"))
        engine.dispose()

        _alembic(url, "upgrade", AFTER)
        engine = create_engine(url)
        with engine.connect() as c:
            runs = dict(c.execute(text("SELECT id, location_id FROM payroll_calculation_runs")).all())
            pay = c.execute(text("SELECT COUNT(*) FROM payroll_calculation_runs WHERE expected_pay_date IS NOT NULL")).scalar()
            snap = c.execute(text("SELECT location_id, expected_pay_date FROM approved_compensation_snapshots")).one()
        engine.dispose()
        check("migration: OPEN and CALCULATED runs of an LLC with one Location get that Location",
              runs[1] == 1 and runs[2] == 1, runs)
        check("migration: a run of an LLC with two Locations keeps NULL (explicit selection)", runs[3] is None, runs)
        check("migration: a run of an LLC with no Restaurant keeps NULL", runs[4] is None, runs)
        check("migration: an APPROVED run is never touched", runs[5] is None, runs)
        check("migration: no expected pay date is invented", pay == 0, pay)
        check("migration: the approved snapshot is preserved without Location or pay date",
              tuple(snap) == (None, None), tuple(snap))

        _alembic(url, "downgrade", BEFORE)
        engine = create_engine(url)
        cols = {c["name"] for c in inspect(engine).get_columns("payroll_calculation_runs")}
        snap_cols = {c["name"] for c in inspect(engine).get_columns("approved_compensation_snapshots")}
        with engine.connect() as c:
            kept = c.execute(text("SELECT COUNT(*) FROM approved_compensation_snapshots")).scalar()
        engine.dispose()
        check("migration: downgrade removes the new columns and keeps the data",
              "location_id" not in cols and "expected_pay_date" not in cols and "location_id" not in snap_cols
              and kept == 1, (cols, kept))
    finally:
        for suffix in ("", "-wal", "-shm", "-journal"):
            if os.path.exists(path + suffix):
                os.remove(path + suffix)
    return passed, failed


def main() -> int:
    url = resolve_test_database_url("compensation_per_location")
    print(f"Database URL: {redact_database_url(url)}")
    engine = create_configured_engine(url)
    try:
        result = run_validation(create_session_factory(engine))
    finally:
        engine.dispose()
        cleanup_disposable_test_database_url(url)

    migration_passed, migration_failed = _migration_checks()
    passed = result.checks_passed + migration_passed
    failed = result.checks_failed + migration_failed
    for description in passed:
        print(f"  ok: {description}")
    if not failed:
        print(f"Compensation per Location tests: SUCCESS ({len(passed)}/{len(passed)} checks passed)")
        return 0
    print(f"Compensation per Location tests: FAILURE ({len(passed)} passed, {len(failed)} failed)")
    for description in failed:
        print(f"  FAILED: {description}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
