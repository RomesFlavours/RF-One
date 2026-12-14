#!/usr/bin/env python
"""HTTP verification of the Product Owner decision of 2026-12-13 ("Conferma
per Tips assenti e provenienza Clover dei turni"), from the form to the
approval service, on a throwaway SQLite database (created BEFORE `app.py` is
imported, like the other Compensation HTTP tests). Synthetic data only;
never AWS, never ADP.

  * a Tips run still to be finalized that intersects the period: the run
    page names it, the Yes/No question is not offered, and even a direct
    POST with Yes is refused;
  * with no Tips to include: only the exact Yes approves — "no", an omitted
    answer, any other value, or a POST without CSRF token never does;
  * the snapshot records who confirmed (label and account) and when; the
    snapshot page shows it; the CSV leaves the Tips amount empty and states
    "Tips omesse su conferma" in the "Tips Status" column;
  * a Provider result with Tips reconciles as MISSING_IN_RFONE, never
    against an invented zero.
"""

from __future__ import annotations

import csv
import io
import os
import re
import sys
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

_TEST_DB_FD, _TEST_DB_PATH = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_tips_confirmation_http_test_")
os.close(_TEST_DB_FD)
os.remove(_TEST_DB_PATH)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "http-test-secret"

_DATA_STORE_DIR = os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store"))
if _DATA_STORE_DIR not in sys.path:
    sys.path.insert(0, _DATA_STORE_DIR)

from rfone_data_store.database import run_migrations_to_head  # noqa: E402

run_migrations_to_head(os.environ["RFONE_DATABASE_URL"])

import app as web_app  # noqa: E402
import db as web_db  # noqa: E402
from db import SessionFactory  # noqa: E402
from sqlalchemy import select  # noqa: E402

from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import rfone_account_service as account_service  # noqa: E402
from rfone_data_store.payroll_calculation import engine as calc_engine  # noqa: E402
from rfone_data_store.payroll_calculation import reconciliation as rc  # noqa: E402
from rfone_data_store.payroll_calculation import workweek as ww  # noqa: E402

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def extract_csrf(html: bytes) -> str:
    match = CSRF_RE.search(html.decode("utf-8"))
    assert match, "csrf_token not found in response HTML"
    return match.group(1)


def main() -> int:
    passed: list[str] = []
    failed: list[str] = []

    def check(description: str, condition: bool, detail: object = "") -> None:
        if condition:
            passed.append(description)
        else:
            failed.append(description)
            print(f"FAILED: {description}" + (f" ({detail})" if detail != "" else ""))

    def snapshots(run_id: int) -> list[m.ApprovedCompensationSnapshot]:
        with SessionFactory() as s:
            return list(s.scalars(select(m.ApprovedCompensationSnapshot).where(
                m.ApprovedCompensationSnapshot.compensation_preparation_run_id == run_id)).all())

    try:
        with SessionFactory() as s:
            le = m.LegalEntity(legal_name="Synthetic WP LLC", status="ACTIVE")
            merchant = m.Merchant(name="Synthetic Merchant")
            s.add_all([le, merchant])
            s.flush()
            restaurant = m.Restaurant(name="Synthetic WP", legal_entity_id=le.id)
            location = m.Location(merchant_id=merchant.id, name="Synthetic WP Location",
                                  timezone="America/New_York", operating_day_cutoff_time=time(4, 0))
            s.add_all([restaurant, location])
            s.flush()
            s.add(m.RestaurantLocation(restaurant_id=restaurant.id, location_id=location.id, is_primary=True))
            ww.set_workweek_start(s, restaurant_id=restaurant.id, start_weekday=0,
                                  effective_from=datetime(2000, 1, 1, tzinfo=UTC))
            anchor = m.Employee(location_id=location.id, display_name="History Anchor")
            person = m.Employee(location_id=location.id, display_name="Tess Synthetic")
            s.add_all([anchor, person])
            s.flush()
            for moment in (datetime(2026, 8, 3, 14, tzinfo=UTC), datetime(2026, 12, 1, 14, tzinfo=UTC)):
                s.add(m.Shift(employee_id=anchor.id, location_id=location.id, clock_in=moment,
                              clock_out=moment + timedelta(hours=1)))
            for day in (8, 9):
                start = datetime(2026, 9, day, 10, tzinfo=NY).astimezone(UTC)
                s.add(m.Shift(employee_id=person.id, location_id=location.id, clock_in=start,
                              clock_out=start + timedelta(hours=5)))
            s.add(m.EmployeeCompensationTerm(employee_id=person.id, legal_entity_id=le.id, function_label="Server",
                                             compensation_basis="HOURLY", hourly_rate_minor=2000,
                                             valid_from=datetime(2026, 1, 1, tzinfo=UTC)))
            provider = m.SourceSystem(code="SYNTH_ADP", name="Synthetic ADP")
            s.add(provider)
            # A Tips run still to be finalized, intersecting the period.
            pending = m.TipDistributionCalculationRun(
                restaurant_id=restaurant.id, period_start=datetime(2026, 9, 14, 8, tzinfo=UTC),
                period_end=datetime(2026, 9, 28, 8, tzinfo=UTC), status="COMPLETE",
                state=m.TIPS_RUN_STATE_CALCULATED, first_business_date=date(2026, 9, 14),
                last_business_date=date(2026, 9, 27), timezone_name="America/New_York",
                operating_day_cutoff_time=time(4, 0), control_difference_minor=0,
            )
            s.add(pending)
            s.flush()
            run = calc_engine.create_calculation_run(
                s, location_id=location.id, period_start=datetime(2026, 9, 7, tzinfo=UTC),
                period_end=datetime(2026, 9, 20, tzinfo=UTC), expected_pay_date=date(2026, 9, 25))
            admin = account_service.create_account(s, username="RFone", display_name="Synthetic Admin",
                                                   password="AdminPass123!", status="ACTIVE", is_admin=True)
            s.commit()
            run_id, person_id, pending_id = run.id, person.id, pending.id
            restaurant_id, location_id, provider_id, admin_id = restaurant.id, location.id, provider.id, admin.id

        client = web_app.app.test_client()
        resp = client.get("/login")
        client.post("/login", data={"username": "RFone", "password": "AdminPass123!", "csrf_token": extract_csrf(resp.data)})
        resp = client.get(f"/admin/accounts/{admin_id}/access")
        client.post(f"/admin/accounts/{admin_id}/access",
                    data={"enabled_COMPENSATION": "on", "csrf_token": extract_csrf(resp.data)})

        # --- 1. Pending Tips run -------------------------------------------
        resp = client.get(f"/compensation/runs/{run_id}")
        page = resp.data.decode("utf-8")
        check("the run page names the Tips run to finalize",
              resp.status_code == 200 and f"#{pending_id}" in page and "not yet FINAL" in page, resp.status_code)
        client.post(f"/compensation/runs/{run_id}/calculate-all", data={"csrf_token": extract_csrf(resp.data)})
        with SessionFactory() as s:
            calcs = s.scalars(select(m.EmployeePayrollCalculation).where(
                m.EmployeePayrollCalculation.calculation_run_id == run_id)).all()
            check("nobody is calculated while the Tips run is pending", not calcs, len(calcs))
            # Mark CALCULATED with a NULL-Tips calculation, as if computed before.
            term = s.scalars(select(m.EmployeeCompensationTerm).where(
                m.EmployeeCompensationTerm.employee_id == person_id)).one()
            r = s.get(m.CompensationPreparationRun, run_id)
            calc_engine.calculate_employee_payroll(
                s, r, employee_id=person_id, tips_amount=None, overtime_hours=Decimal("0"),
                earning_lines=[calc_engine.EarningLineInput(term.id, Decimal("10"))])
            r.status = "CALCULATED"
            s.commit()
        resp = client.get(f"/compensation/runs/{run_id}")
        check("no Yes/No question is offered while a Tips run is pending",
              b"Proceed without FINAL Tips?" not in resp.data)
        token = extract_csrf(resp.data)
        resp = client.post(f"/compensation/runs/{run_id}/approve",
                           data={"csrf_token": token, "confirm_without_tips": "yes"}, follow_redirects=True)
        check("a direct POST with Yes is refused while the Tips run is pending, naming it",
              not snapshots(run_id) and f"#{pending_id}".encode() in resp.data)

        # --- 2. No Tips to include: only the exact Yes approves ---------------
        with SessionFactory() as s:
            moved = s.get(m.TipDistributionCalculationRun, pending_id)
            moved.first_business_date, moved.last_business_date = date(2026, 9, 21), date(2026, 10, 4)
            moved.period_start, moved.period_end = datetime(2026, 9, 21, 8, tzinfo=UTC), datetime(2026, 10, 5, 8, tzinfo=UTC)
            s.commit()
        resp = client.get(f"/compensation/runs/{run_id}")
        page = resp.data.decode("utf-8")
        check("with no Tips to include the run page asks Yes/No (Yes required in the form)",
              "Proceed without FINAL Tips?" in page and 'value="yes" required' in page and 'value="no"' in page)
        token = extract_csrf(resp.data)
        for label, data in (("No", {"confirm_without_tips": "no"}), ("an omitted answer", {}),
                            ("'YES'", {"confirm_without_tips": "YES"}), ("'on'", {"confirm_without_tips": "on"}),
                            ("'true'", {"confirm_without_tips": "true"}), ("' yes'", {"confirm_without_tips": " yes"})):
            resp = client.post(f"/compensation/runs/{run_id}/approve", data={"csrf_token": token, **data})
            check(f"a direct POST with {label} does not approve",
                  resp.status_code in (302, 303) and f"/compensation/runs/{run_id}" in resp.headers.get("Location", "")
                  and not snapshots(run_id), resp.headers.get("Location"))
        resp = client.post(f"/compensation/runs/{run_id}/approve", data={"confirm_without_tips": "yes"})
        check("a POST with Yes but without CSRF token is refused", resp.status_code in (400, 403) and not snapshots(run_id),
              resp.status_code)
        resp = client.post(f"/compensation/runs/{run_id}/approve", data={"csrf_token": token, "confirm_without_tips": "yes"})
        snaps = snapshots(run_id)
        check("the exact Yes approves (one snapshot)", len(snaps) == 1, resp.headers.get("Location"))
        snap = snaps[0]
        check("the snapshot records who confirmed (label and account) and when",
              snap.tips_omission_confirmed_by == "Synthetic Admin" and snap.tips_omission_confirmed_by_account_id == admin_id
              and snap.tips_omission_confirmed_at is not None,
              (snap.tips_omission_confirmed_by, snap.tips_omission_confirmed_by_account_id))
        with SessionFactory() as s:
            results = s.scalars(select(m.ApprovedEmployeeCompensationResult).where(
                m.ApprovedEmployeeCompensationResult.snapshot_id == snap.id)).all()
            check("the snapshot keeps Tips absent (NULL), gross = regular pay 200.00",
                  len(results) == 1 and results[0].tips_amount is None and results[0].gross_pay == Decimal("200.00"))

        resp = client.get(f"/compensation/snapshots/{snap.id}")
        page = resp.data.decode("utf-8")
        check("the snapshot page shows 'Tips omesse su conferma' and who confirmed",
              "Tips omesse su conferma" in page and "confirmed by Synthetic Admin" in page)
        resp = client.get(f"/compensation/snapshots/{snap.id}/export.csv")
        rows = list(csv.reader(io.StringIO(resp.data.decode("utf-8"))))
        head = rows[0]
        line = next((r for r in rows[1:] if r and r[0] == "Tess Synthetic"), [])
        check("CSV: Tips amount empty (never 0), 'Tips Status' = 'Tips omesse su conferma'",
              "Tips Status" in head and line and line[head.index("Tips")] == ""
              and line[head.index("Tips Status")] == "Tips omesse su conferma", (head, line))

        # --- 3. Reconciliation -------------------------------------------------
        with SessionFactory() as s:
            result = rc.record_manual_provider_result(
                s, source_system_id=provider_id, restaurant_id=restaurant_id, location_id=location_id,
                period_start=datetime(2026, 9, 7, tzinfo=UTC), period_end=datetime(2026, 9, 20, tzinfo=UTC),
                pay_date=datetime(2026, 9, 25, tzinfo=UTC), run_type="REGULAR", created_by="synthetic",
                employee_results=[rc.ManualEmployeeResult(person_id, [
                    rc.ManualEarningEntry("REGULAR", "Regular", Decimal("200.00")),
                    rc.ManualEarningEntry("TIPS", "Tips", Decimal("12.00"))])])
            rec = rc.reconcile(s, snapshot_id=snap.id, payroll_run_id=result.id, created_by="synthetic")
            lines = {line.component_label: (line.status, line.rfone_value) for line in rec.lines}
            s.commit()
            rec_id = rec.id
        check("reconciliation: Regular MATCH; Provider Tips MISSING_IN_RFONE with no RF-One value (never 0)",
              lines.get("Regular Pay", ("",))[0] == "MATCH" and lines.get("Tips") == ("MISSING_IN_RFONE", None), lines)
        check("the reconciliation page opens", client.get(f"/compensation/reconciliations/{rec_id}").status_code == 200)
    finally:
        web_db._engine.dispose()
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = _TEST_DB_PATH + suffix
            if os.path.exists(candidate):
                try:
                    os.remove(candidate)
                except OSError as exc:
                    print(f"cleanup: {exc}")

    print()
    print(f"{len(passed)} passed, {len(failed)} failed.")
    if failed:
        print("FAILED CHECKS:")
        for c in failed:
            print(" -", c)
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
