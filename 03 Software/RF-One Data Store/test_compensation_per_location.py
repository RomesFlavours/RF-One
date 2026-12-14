#!/usr/bin/env python
"""Run the COMPENSATION_PER_LOCATION_001 synthetic scenarios
(`rfone_data_store/compensation_per_location_validation.py`), then verify the
local migration `c2l120261213` on its own disposable SQLite database:

  * open runs get a Location only when their LLC has exactly one Location;
    an ambiguous or unlinked LLC keeps NULL (explicit selection required);
  * approved runs and their snapshots are never touched; no pay date is
    ever invented;
  * downgrade removes the new columns again;

then the local migration `c2u120261213` (who confirmed approving without
FINAL Tips, and when), upgrading a `c2t120261213` database that already
holds calculations, earning lines, incentives and approved snapshots:

  * every existing row is unchanged; no confirmation is invented for any
    existing snapshot (including one with omitted Tips);
  * a confirmer without a confirmation time is refused by the schema;
  * downgrade is refused while a confirmation exists, and otherwise
    restores `c2t120261213` with the data intact.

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
TIPS_OPTIONAL, TIPS_CONFIRMATION = "c2t120261213", "c2u120261213"
_CONFIRMATION_COLUMNS = ("tips_omission_confirmed_by", "tips_omission_confirmed_by_account_id",
                         "tips_omission_confirmed_at")
_COMPENSATION_TABLES = (
    "payroll_calculation_runs", "employee_payroll_calculations", "employee_payroll_calculation_earning_lines",
    "incentive_contributions", "approved_compensation_snapshots", "approved_employee_compensation_results",
    "approved_employee_earning_lines", "approved_incentive_contribution_lines",
)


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


def _table_dump(url: str) -> dict[str, tuple[int, str]]:
    """Row count and content hash of every table, on the columns that exist
    at `c2t120261213` (the confirmation columns are excluded)."""
    import hashlib

    engine = create_engine(url)
    out = {}
    with engine.connect() as c:
        for table in inspect(engine).get_table_names():
            if table == "alembic_version":
                continue
            cols = [col["name"] for col in inspect(engine).get_columns(table) if col["name"] not in _CONFIRMATION_COLUMNS]
            rows = c.execute(text(f'SELECT {", ".join(chr(34) + x + chr(34) for x in cols)} FROM "{table}" ORDER BY 1')).all()
            out[table] = (len(rows), hashlib.sha256(repr([tuple(r) for r in rows]).encode()).hexdigest())
    engine.dispose()
    return out


def _tips_confirmation_migration_checks() -> tuple[list[str], list[str]]:
    from datetime import date, datetime, timedelta, timezone
    from decimal import Decimal

    from rfone_data_store import compensation_test_support as support
    from rfone_data_store import models as m
    from rfone_data_store import rfone_account_service as accounts
    from rfone_data_store.payroll_calculation import approval, engine as eng, incentives

    passed, failed = [], []

    def check(description: str, condition: bool, detail: object = "") -> None:
        (passed if condition else failed).append(description if condition else f"{description} {detail}")

    utc = timezone.utc
    fd, path = tempfile.mkstemp(suffix=".db", prefix="rfone_test_comp_tips_confirmation_migration_")
    os.close(fd)
    os.remove(path)
    url = f"sqlite:///{path.replace(os.sep, '/')}"
    try:
        _alembic(url, "upgrade", TIPS_CONFIRMATION)
        engine = create_configured_engine(url)
        with create_session_factory(engine)() as s:
            le = m.LegalEntity(legal_name="Migration LLC", status="ACTIVE")
            s.add(le)
            s.flush()
            site = support.ensure_site(s, le.id, name="Migration Site")
            people = []
            for i, rate in enumerate((2000, 1700)):
                p = m.Employee(location_id=site.location.id, display_name=f"Migration {i}")
                s.add(p)
                s.flush()
                s.add(m.EmployeeCompensationTerm(employee_id=p.id, legal_entity_id=le.id, function_label="Server",
                                                 compensation_basis="HOURLY", hourly_rate_minor=rate,
                                                 valid_from=datetime(2026, 1, 1, tzinfo=utc)))
                people.append(p)
            support.add_worked_hours(s, site, people[0].id, Decimal("44"), first_day=date(2026, 9, 7))
            support.add_worked_hours(s, site, people[1].id, Decimal("12"), first_day=date(2026, 9, 7))
            support.add_worked_hours(s, site, people[0].id, Decimal("8"), first_day=date(2026, 10, 5))

            def new_run(first, last, pay):
                return eng.create_calculation_run(
                    s, location_id=site.location.id, expected_pay_date=pay,
                    period_start=datetime(first.year, first.month, first.day, tzinfo=utc),
                    period_end=datetime(last.year, last.month, last.day, tzinfo=utc))

            # A: approved with FINAL Tips, an incentive, earning lines.
            support.add_final_tips(s, site, {people[0].id: Decimal("120.50"), people[1].id: Decimal("0")},
                                   first=date(2026, 9, 7), last=date(2026, 9, 20))
            run_a = new_run(date(2026, 9, 7), date(2026, 9, 20), date(2026, 9, 25))
            incentives.add_incentive_contribution(s, calculation_run_id=run_a.id, employee_id=people[0].id,
                                                  label="Wine", amount=Decimal("40"), created_by="migration")
            support.calculate_all(s, run_a)
            approval.approve_compensation_preparation(s, calculation_run_id=run_a.id, approved_by="migration")
            # B: calculated, not approved.
            run_b = new_run(date(2026, 9, 7), date(2026, 9, 20), date(2026, 9, 26))
            support.calculate_all(s, run_b)
            # C: approved without FINAL Tips, on confirmation.
            account = accounts.create_account(s, username="migration_approver", display_name="Migration Approver",
                                              password="MigrationPass123!", status="ACTIVE")
            run_c = new_run(date(2026, 10, 5), date(2026, 10, 18), date(2026, 10, 23))
            support.calculate_all(s, run_c)
            snap_c = approval.approve_compensation_preparation(
                s, calculation_run_id=run_c.id, approved_by="Migration Approver", confirm_without_tips=True,
                approved_by_account_id=account.id, now=datetime(2026, 10, 20, tzinfo=utc))
            snap_c_id = snap_c.id
            s.commit()
        engine.dispose()

        try:
            _alembic(url, "downgrade", TIPS_OPTIONAL)
            check("c2u migration: downgrade is refused while a Tips confirmation is recorded", False, "downgraded")
        except RuntimeError as exc:
            check("c2u migration: downgrade is refused while a Tips confirmation is recorded",
                  "erase who confirmed" in str(exc), exc)
        engine = create_engine(url)
        with engine.begin() as c:
            version = c.execute(text("SELECT version_num FROM alembic_version")).scalar()
            kept = c.execute(text("SELECT tips_omission_confirmed_by FROM approved_compensation_snapshots "
                                  "WHERE id = :i"), {"i": snap_c_id}).scalar()
            # Simulate a snapshot approved at c2t (omitted Tips, nothing recorded).
            c.execute(text("UPDATE approved_compensation_snapshots SET tips_omission_confirmed_by = NULL, "
                           "tips_omission_confirmed_by_account_id = NULL, tips_omission_confirmed_at = NULL"))
        engine.dispose()
        check("c2u migration: ... the database stays at c2u with the confirmation intact",
              version == TIPS_CONFIRMATION and kept == "Migration Approver", (version, kept))

        _alembic(url, "downgrade", TIPS_OPTIONAL)
        engine = create_engine(url)
        cols = {c["name"] for c in inspect(engine).get_columns("approved_compensation_snapshots")}
        with engine.connect() as c:
            counts = {t: c.execute(text(f'SELECT COUNT(*) FROM "{t}"')).scalar() for t in _COMPENSATION_TABLES}
            null_tips = c.execute(text("SELECT COUNT(*) FROM approved_employee_compensation_results "
                                       "WHERE tips_amount IS NULL")).scalar()
        engine.dispose()
        check("c2u migration: a c2t database with calculations, earning lines, incentives and snapshots "
              "(one with omitted Tips) is the starting point",
              not cols & set(_CONFIRMATION_COLUMNS) and all(counts[t] > 0 for t in _COMPENSATION_TABLES)
              and null_tips >= 1, (counts, null_tips))
        before = _table_dump(url)

        _alembic(url, "upgrade", TIPS_CONFIRMATION)
        after = _table_dump(url)
        changed = [t for t in before if before[t] != after.get(t)]
        check("c2u migration: upgrade from c2t keeps every row of every table unchanged", not changed, changed)
        engine = create_engine(url)
        with engine.connect() as c:
            invented = c.execute(text("SELECT COUNT(*) FROM approved_compensation_snapshots WHERE "
                                      "tips_omission_confirmed_by IS NOT NULL OR tips_omission_confirmed_at IS NOT NULL "
                                      "OR tips_omission_confirmed_by_account_id IS NOT NULL")).scalar()
            fk = c.execute(text("PRAGMA foreign_key_check")).all()
        check("c2u migration: no confirmation is invented for any existing snapshot, no FK violation",
              invented == 0 and not fk, (invented, fk))
        try:
            with engine.begin() as c:
                c.execute(text("UPDATE approved_compensation_snapshots SET tips_omission_confirmed_by = 'x' "
                               "WHERE id = :i"), {"i": snap_c_id})
            check("c2u migration: a confirmer without a confirmation time is refused", False, "accepted")
        except Exception as exc:  # IntegrityError from the CHECK constraint
            check("c2u migration: a confirmer without a confirmation time is refused",
                  "CHECK" in str(exc).upper(), exc)
        engine.dispose()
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
    confirmation_passed, confirmation_failed = _tips_confirmation_migration_checks()
    passed = result.checks_passed + migration_passed + confirmation_passed
    failed = result.checks_failed + migration_failed + confirmation_failed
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
