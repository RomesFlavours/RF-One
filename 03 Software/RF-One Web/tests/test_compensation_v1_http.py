#!/usr/bin/env python
"""HTTP-level regression/verification test for Compensation V1 (manual
Payroll Handoff). Mirrors `test_accounts_and_domains_http.py`'s own
convention exactly: a throwaway SQLite database created BEFORE `app.py` is
imported (via `RFONE_DATABASE_URL`), migrated explicitly, Werkzeug's Flask
test client, `main()` returning an exit code. Never touches AWS, ADP, or
any production database — no real data is communicated to a Payroll
Provider and no real payroll is processed.

Exercises the full V1 cycle end to end: ingresso -> preparazione ->
approvazione -> prospetto/export -> conferma comunicazione manuale ->
registrazione risultato -> riconciliazione, plus Legal Entity access
gating and CSV export.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from decimal import Decimal

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

_TEST_DB_FD, _TEST_DB_PATH = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_compensation_http_test_")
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
from db import SessionFactory  # noqa: E402
from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import rfone_account_service as account_service  # noqa: E402

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def extract_csrf(html: bytes) -> str:
    match = CSRF_RE.search(html.decode("utf-8"))
    assert match, "csrf_token not found in response HTML"
    return match.group(1)


def main() -> int:
    checks_passed: list[str] = []
    checks_failed: list[str] = []

    def check(description: str, condition: bool, detail: str = "") -> None:
        if condition:
            checks_passed.append(description)
        else:
            checks_failed.append(description)
            print(f"FAILED: {description}" + (f" ({detail})" if detail else ""))

    try:
        # -----------------------------------------------------------------
        # Seed fixture: one Legal Entity, one Restaurant, one Source
        # System, one Employee with an HOURLY Compensation Term.
        # -----------------------------------------------------------------
        with SessionFactory() as s:
            legal_entity = m.LegalEntity(legal_name="Verification LLC", status="ACTIVE")
            s.add(legal_entity)
            s.flush()

            restaurant = m.Restaurant(name="Verification Restaurant", legal_entity_id=legal_entity.id)
            s.add(restaurant)

            source_system = m.SourceSystem(code="VERIFY_ADP", name="Verification ADP")
            s.add(source_system)

            merchant = m.Merchant(name="Verification Merchant")
            s.add(merchant)
            s.flush()
            from datetime import datetime, time, timedelta, timezone
            from zoneinfo import ZoneInfo

            from rfone_data_store.payroll_calculation import workweek as ww

            # A configured Location linked to the Legal Entity's Restaurant:
            # who is in a run comes from Clover Shifts there, never from
            # Compensation Terms.
            location = m.Location(
                merchant_id=merchant.id, name="Verification Location",
                timezone="America/New_York", operating_day_cutoff_time=time(4, 0),
            )
            s.add(location)
            s.flush()
            s.add(m.RestaurantLocation(restaurant_id=restaurant.id, location_id=location.id, is_primary=True))
            ww.set_workweek_start(
                s, restaurant_id=restaurant.id, start_weekday=0,
                effective_from=datetime(2000, 1, 1, tzinfo=timezone.utc),
            )
            employee = m.Employee(location_id=location.id, display_name="Alex Verification")
            s.add(employee)
            s.flush()

            def add_shifts(emp, days, hours):
                for day in days:  # 10:00 local, on the week of Monday 7 September 2026
                    start = datetime(2026, 9, day, 10, tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)
                    s.add(m.Shift(employee_id=emp.id, clock_in=start, clock_out=start + timedelta(hours=hours)))

            # Show that acquired Shift history covers the run and its first Workweek.
            for day in (datetime(2026, 8, 25, 14, tzinfo=timezone.utc),
                        datetime(2026, 9, 15, 14, tzinfo=timezone.utc)):
                s.add(m.Shift(employee_id=employee.id, location_id=location.id,
                              clock_in=day, clock_out=day + timedelta(hours=1)))

            add_shifts(employee, (8, 9, 10, 11, 12), 9)  # 45 h -> 40 Regular + 5 Overtime
            term = m.EmployeeCompensationTerm(
                employee_id=employee.id, legal_entity_id=legal_entity.id, function_label="Server",
                compensation_basis="HOURLY", hourly_rate_minor=2000,
                valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
            s.add(term)

            # A SALARIED Employee for the same Legal Entity/period — V1's
            # declared, out-of-scope limit. Never calculable; must show up
            # explicitly in the run detail page, never silently.
            salaried_employee = m.Employee(location_id=location.id, display_name="Sam Salaried")
            s.add(salaried_employee)
            s.flush()
            salaried_term = m.EmployeeCompensationTerm(
                employee_id=salaried_employee.id, legal_entity_id=legal_entity.id,
                function_label="Manager", compensation_basis="SALARIED",
                salaried_period_amount_minor=150000,
                valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
            s.add(salaried_term)
            add_shifts(salaried_employee, (7,), 8)

            # Shifts but no Compensation Term at all: must still be in the run.
            no_term_employee = m.Employee(location_id=location.id, display_name="Nina Noterm")
            s.add(no_term_employee)
            s.flush()
            add_shifts(no_term_employee, (8, 9), 6)
            # A Compensation Term but no Shift in the period: not in the run.
            idle_employee = m.Employee(location_id=location.id, display_name="Ivan Idle")
            s.add(idle_employee)
            s.flush()
            s.add(m.EmployeeCompensationTerm(
                employee_id=idle_employee.id, legal_entity_id=legal_entity.id, function_label="Server",
                compensation_basis="HOURLY", hourly_rate_minor=1500,
                valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
            ))
            s.commit()

            legal_entity_id = legal_entity.id
            employee_id = employee.id
            term_id = term.id
            salaried_employee_id = salaried_employee.id
            nina_id = no_term_employee.id
            restaurant_id = restaurant.id
            location_id = location.id
            other_location = m.Location(merchant_id=merchant.id, name="Elsewhere", timezone="America/New_York",
                                        operating_day_cutoff_time=time(4, 0))
            s.add(other_location)
            s.flush()
            outsider = m.Employee(location_id=other_location.id, display_name="Other Registry Site")
            s.add(outsider)
            s.commit()
            outsider_id = outsider.id
            from rfone_data_store import access_profiles as profiles
            company = profiles.CompanyContext(name="Payroll site", legal_entity_id=legal_entity_id)
            area = m.OperationalArea(name="Test floor")
            s.add_all([company, area])
            s.flush()
            member = profiles.CompanyMembership(employee_id=nina_id, company_id=company.id)
            s.add(member)
            # The active employee without shifts has an open Registry membership.
            s.add(profiles.CompanyMembership(employee_id=idle_employee.id, company_id=company.id))
            other_site_id = other_location.id
            payroll_company = company.id
            s.flush()
            for name in ("Service", "Manager", "Other"):
                role = m.RestaurantRole(name=name)
                s.add(role)
                s.flush()
                s.add(profiles.RoleProfileAssignment(membership_id=member.id, role_id=role.id, area_id=area.id))
            s.commit()

            admin = account_service.create_account(
                s, username="RFone", display_name="Pino Miraglia", password="AdminPass123!",
                status="ACTIVE", is_admin=True,
            )
            operator = account_service.create_account(
                s, username="payroll_operator", display_name="Payroll Operator", password="OperatorPass123!",
                status="ACTIVE",
            )
            s.commit()
            admin_id, operator_id = admin.id, operator.id

        # -----------------------------------------------------------------
        # Access gating: a user with no COMPENSATION access is refused.
        # -----------------------------------------------------------------
        no_access_client = web_app.app.test_client()
        resp = no_access_client.get("/login")
        csrf = extract_csrf(resp.data)
        no_access_client.post(
            "/login", data={"username": "payroll_operator", "password": "OperatorPass123!", "csrf_token": csrf},
        )
        resp = no_access_client.get("/compensation")
        check("a user with no COMPENSATION domain access is refused (403)", resp.status_code == 403)

        check("terms restricted to compensation", no_access_client.get("/compensation/terms").status_code == 403)
        # Grant operator COMPENSATION access, as an admin would.
        admin_client = web_app.app.test_client()
        resp = admin_client.get("/login")
        csrf = extract_csrf(resp.data)
        admin_client.post(
            "/login", data={"username": "RFone", "password": "AdminPass123!", "csrf_token": csrf},
        )
        resp = admin_client.get(f"/admin/accounts/{operator_id}/access")
        csrf = extract_csrf(resp.data)
        resp = admin_client.post(
            f"/admin/accounts/{operator_id}/access",
            data={"enabled_COMPENSATION": "on", "enabled_EMPLOYEES": "on", "csrf_token": csrf},
        )
        check("admin grants operator COMPENSATION access (redirects)", resp.status_code in (302, 303))

        operator_client = web_app.app.test_client()
        resp = operator_client.get("/login")
        csrf = extract_csrf(resp.data)
        operator_client.post(
            "/login", data={"username": "payroll_operator", "password": "OperatorPass123!", "csrf_token": csrf},
        )

        resp = operator_client.get("/")
        check(
            "Home shows the Compensation card as a real link, not 'Work in progress'",
            b'href="/compensation"' in resp.data and b"Work in progress" not in resp.data,
        )

        # -----------------------------------------------------------------
        # 1. Ingresso / preparazione — create a run, calculate an Employee.
        # -----------------------------------------------------------------
        resp = operator_client.get("/compensation")
        check("operator can open /compensation (200)", resp.status_code == 200)
        directory_page = operator_client.get(f"/administration/employees/{employee_id}")
        check("directory links to employee terms for authorized operator",
              directory_page.status_code == 200 and
              f"/compensation/terms?employee_id={employee_id}".encode() in directory_page.data)

        resp = operator_client.get("/compensation/runs/new")
        check("run dates display location clock and timezone", b"04:00" in resp.data and b"America/New_York" in resp.data)
        csrf = extract_csrf(resp.data)
        resp = operator_client.post(
            "/compensation/runs/new",
            data={
                "legal_entity_id": str(legal_entity_id), "period_start": "2026-09-01",
                "period_end": "2026-09-14", "csrf_token": csrf,
            },
        )
        check("creating a run redirects to its detail page", resp.status_code in (302, 303))
        run_id = int(resp.headers["Location"].rstrip("/").rsplit("/", 1)[-1])

        resp = operator_client.get(f"/compensation/runs/{run_id}")
        check("run detail page shows the eligible Employee", b"Alex Verification" in resp.data)
        page = resp.data.decode("utf-8")
        alex_hours = page.split(f'id="hours-{employee_id}"', 1)[-1].split("</tr>", 1)[0]
        check(
            "run detail shows Alex's real hours from Shifts: 40.00 Regular / 5.00 Overtime / 45.00 Total, $20.00/hr",
            "40.00" in alex_hours and "5.00" in alex_hours and "45.00" in alex_hours and "$20.00/hr" in alex_hours,
            detail=alex_hours[:400],
        )
        check(
            "an Employee with Shifts but no Compensation Term is in the run, Hourly Wage MISSING",
            "Nina Noterm" in page and "Hourly wage missing" in page and "MISSING" in page,
        )
        check("an Employee with a Compensation Term but no Shift in the period is not in the run",
              "Ivan Idle" not in page)
        check("the SALARIED Employee is not an hourly row, and their Shift hours are informational only",
              f'id="hours-{salaried_employee_id}"' not in page and "8.00 h" in page)
        check(
            "run detail page shows the SALARIED Employee explicitly, flagged as not supported "
            "in V1 (never silently omitted, never given a computed/placeholder value)",
            b"Sam Salaried" in resp.data and b"TO COMPLETE OUTSIDE RF-ONE" in resp.data
            and b"not supported in V1" in resp.data,
        )
        csrf = extract_csrf(resp.data)

        base = f"/compensation/runs/{run_id}"
        terms_url = f"/compensation/terms?employee_id={nina_id}&entity_id={legal_entity_id}&run_id={run_id}"

        def post(path, **data):
            token = extract_csrf(operator_client.get(terms_url).data)
            return operator_client.post(path, data=dict(data, csrf_token=token), follow_redirects=True)

        check("terms POST requires CSRF", operator_client.post(terms_url, data={}).status_code == 400)
        wages = f"/compensation/hourly-wages?site={legal_entity_id}-{location_id}&run_id={run_id}"
        wage_page = operator_client.get(wages).data
        check("wages show only site Registry including people without shifts",
              b"Ivan Idle" in wage_page and b"Nina Noterm" in wage_page and b"Other Registry Site" not in wage_page)
        check("out-of-site employee blocked on write", post(wages, employee_id=outsider_id,
              label="Service", amount="15", start="2026-09-01").status_code == 400)
        check("full name in hours grid and shift evidence", "Alex Verification" in alex_hours and
              "Clover clock times" in page and "2026-09-08 10:00:00" in page and "2026-09-15 04:00" in page)
        check("terms selector without context opens", operator_client.get("/compensation/terms").status_code == 200)
        check("terms page reachable", b"Nina Noterm" in operator_client.get(terms_url).data)
        missing_tips_page = operator_client.get(base).data
        check("missing FINAL Tips: explicit RF-One consolidation warning and unchanged calculation",
              b'id="tip-gaps"' in missing_tips_page and
              b"Tips not consolidated in RF-One" in missing_tips_page and
              b"Not fully consolidated in RF-One" in missing_tips_page and
              b"does not mean that no Tips were collected or paid in Clover" in missing_tips_page and
              b"Calculated 1 new" in post(base + "/calculate-pending").data)
        from datetime import date
        from types import SimpleNamespace
        from rfone_data_store.compensation_period_validation import _final_tips
        with SessionFactory() as s:
            _final_tips(s, SimpleNamespace(restaurant=s.get(m.Restaurant, restaurant_id)),
                        date(2026, 9, 1), date(2026, 9, 13), {employee_id: 10000})
            s.commit()
        check("mismatched source hours rejected", b"Allocate exactly" in post(
            base + f"/employees/{employee_id}/calculate", term_0=str(term_id), hours_0="45").data)
        check("negative bonus rejected", b"non-negative amount" in post(
            base + f"/employees/{employee_id}/calculate", term_0=str(term_id), hours_0="40", bonus_amount="-2").data)
        check("mismatched source tips rejected", b"FINAL Tips changed" in post(
            base + f"/employees/{employee_id}/calculate", term_0=str(term_id), hours_0="40", tips_amount="0").data)
        csrf = extract_csrf(operator_client.get(base).data)
        resp = operator_client.post(
            f"/compensation/runs/{run_id}/employees/{employee_id}/incentives",
            data={
                "label": "Wine Sales Contribution", "amount": "200", "source_note": "September promo",
                "csrf_token": csrf,
            },
        )
        check("adding a positive Incentive Contribution redirects", resp.status_code in (302, 303))

        resp = operator_client.get(f"/compensation/runs/{run_id}")
        csrf = extract_csrf(resp.data)
        resp = operator_client.post(
            f"/compensation/runs/{run_id}/employees/{employee_id}/incentives",
            data={"label": "Performance Contribution", "amount": "-75", "csrf_token": csrf},
        )
        check("adding a negative Incentive Contribution redirects", resp.status_code in (302, 303))

        resp = operator_client.get(f"/compensation/runs/{run_id}")
        csrf = extract_csrf(resp.data)
        resp = operator_client.post(
            f"/compensation/runs/{run_id}/employees/{employee_id}/calculate",
            data={
                "term_0": str(term_id), "hours_0": "40", "tips_amount": "100.00", "bonus_amount": "0",
                "csrf_token": csrf,
            },
        )
        check("calculating the Employee redirects", resp.status_code in (302, 303))

        with SessionFactory() as s:
            from rfone_data_store import models as m2
            from sqlalchemy import select
            calc = s.scalars(
                select(m2.EmployeePayrollCalculation).where(
                    m2.EmployeePayrollCalculation.calculation_run_id == run_id
                )
            ).one()
            check(
                "the persisted calculation reflects the entered hours/tips and the Recognized "
                "Incentive (MAX(0, 200-75) = 125)",
                calc.regular_hours == Decimal("40.0000")
                and calc.regular_pay == Decimal("800.00")
                and calc.tips_amount == Decimal("100.00")
                and calc.incentive_recognized_amount == Decimal("125.00")
                and calc.gross_pay == Decimal("1025.00"),
                detail=f"got hours={calc.regular_hours} pay={calc.regular_pay} incentive={calc.incentive_recognized_amount} gross={calc.gross_pay}",
            )

        # -----------------------------------------------------------------
        # 2. Approvazione.
        check("recalculate accepts persisted precision", b"Compensation calculated" in post(
            base + f"/employees/{employee_id}/calculate", term_0=str(term_id), hours_0="40.0000").data)
        with SessionFactory() as s:
            alex = s.scalar(select(m.EmployeePayrollCalculation).where(m.EmployeePayrollCalculation.employee_id == employee_id))
            live_id = alex.id
        check("active draft cannot be discarded", post(base + f"/discard/{live_id}").status_code == 409)
        check("partial run cannot be marked calculated", b"Review required" in post(base + "/mark-calculated").data)
        with SessionFactory() as s:
            check("partial status remains open", s.get(m.CompensationPreparationRun, run_id).status == "OPEN")
        values = dict(action="new", label="Service", basis="HOURLY", amount="15.25", start="2026-01-01")
        rate_data = {f"label_{nina_id}": "Service", f"amount_{nina_id}": "15.25", f"start_{nina_id}": "2026-01-01"}
        check("invalid batch rolls back every rate", b"No rates saved" in post(
            wages, employee_id=[nina_id, employee_id], **rate_data, **{f"amount_{employee_id}": "1"}).data)
        check("create dated rate from Registry table", b"Hourly wages saved: 1" in post(
            wages, employee_id=nina_id, **rate_data).data)
        check("invalid money rejected", b"two decimals" in post(
            terms_url, **dict(values, amount="10.999")).data)
        check("overlap rejected", b"Overlapping" in post(terms_url, **values).data)
        with SessionFactory() as s:
            old = s.scalar(select(m.EmployeeCompensationTerm).where(m.EmployeeCompensationTerm.employee_id == nina_id))
            old_id = old.id
        change = dict(action="change", previous_id=old_id, basis="HOURLY", amount="16.00", start="2026-09-01")
        page = post(terms_url, **change).data
        check("rate replacement retains history", b"15.25" in page and b"16.00" in page)
        check("stale replacement rejected", b"Refresh its history" in post(terms_url, **change).data)
        check("batch fills only uncalculated employees", b"Calculated 1 new" in post(base + "/calculate-pending").data)
        check("idempotent batch", b"Calculated 0 new" in post(base + "/calculate-pending").data)
        with SessionFactory() as s:
            nina = s.scalar(select(m.EmployeePayrollCalculation).where(
                m.EmployeePayrollCalculation.employee_id == nina_id))
            check("batch uses active rate and FINAL zero", nina and nina.regular_pay == Decimal("192")
                  and nina.tips_amount == 0)
        post(base + "/mark-calculated")
        with SessionFactory() as s:
            check("complete run is calculated", s.get(m.CompensationPreparationRun, run_id).status == "CALCULATED")
            incentive = s.scalar(select(m.IncentiveContribution).where(m.IncentiveContribution.amount == 200))
            incentive.amount = 201
            s.commit()
        check("approval revalidates changed incentives", b"recalculate incentives" in post(base + "/approve").data)
        with SessionFactory() as s:
            incentive = s.scalar(select(m.IncentiveContribution).where(m.IncentiveContribution.amount == 201))
            incentive.amount = 200
            s.commit()

        # -----------------------------------------------------------------
        resp = operator_client.get(f"/compensation/runs/{run_id}")
        csrf = extract_csrf(resp.data)
        resp = operator_client.post(
            f"/compensation/runs/{run_id}/mark-calculated", data={"csrf_token": csrf},
        )
        check("marking the run CALCULATED redirects", resp.status_code in (302, 303))

        resp = operator_client.get(f"/compensation/runs/{run_id}")
        csrf = extract_csrf(resp.data)
        resp = operator_client.post(
            f"/compensation/runs/{run_id}/approve", data={"csrf_token": csrf},
        )
        check("approving the run redirects to the Approved Snapshot",
              resp.status_code in (302, 303) and "/compensation/snapshots/" in resp.headers.get("Location", ""))
        snapshot_id = int(resp.headers["Location"].rstrip("/").rsplit("/", 1)[-1])

        with SessionFactory() as s:
            from sqlalchemy import select as select3
            salaried_in_snapshot = s.scalars(
                select3(m.ApprovedEmployeeCompensationResult).where(
                    m.ApprovedEmployeeCompensationResult.snapshot_id == snapshot_id,
                    m.ApprovedEmployeeCompensationResult.employee_id == salaried_employee_id,
                )
            ).first()
            check(
                "the SALARIED Employee (never calculated) is never included in the Approved "
                "Snapshot — excluded entirely, never with a computed zero",
                salaried_in_snapshot is None,
            )

        # -----------------------------------------------------------------
        check("salary is per period", b"1500.55" in post(
            terms_url, **dict(values, label="Manager", basis="SALARIED", amount="1500.55", start="2026-10-01")).data)
        with SessionFactory() as s:
            salary = s.scalar(select(m.EmployeeCompensationTerm).where(
                m.EmployeeCompensationTerm.employee_id == nina_id, m.EmployeeCompensationTerm.function_label == "Manager"))
            check("salary stored without hourly amount", salary and salary.hourly_rate_minor is None
                  and salary.salaried_period_amount_minor == 150055)
            salary_id = salary.id
        check("salary ended with audit", b"Closed 2026-11-01" in post(
            terms_url, action="close", previous_id=salary_id, start="2026-11-01").data)
        from rfone_data_store.payroll_calculation import compensation_period
        with SessionFactory() as s:
            one_day = m.CompensationPreparationRun(legal_entity_id=legal_entity_id,
                period_start=datetime(2026,10,1,tzinfo=timezone.utc), period_end=datetime(2026,10,1,tzinfo=timezone.utc))
            check("single-day period includes a term beginning on that day",
                  salary_id in [r.id for r in compensation_period.effective_terms(s, one_day, compensation_basis="SALARIED")])
        check("retroactive term blocked", b"approved period" in post(
            terms_url, **dict(values, label="Other")).data)
        # 3. Prospetto/export — manual view + CSV, missing provider mapping
        # correctly flagged (never invented).
        # -----------------------------------------------------------------
        resp = operator_client.get(f"/compensation/snapshots/{snapshot_id}")
        check("snapshot detail page opens (200)", resp.status_code == 200)
        check("snapshot detail shows the approved gross pay", b"1025.00" in resp.data)
        check("snapshot detail flags the missing Payroll Provider employee-ID mapping", b"MISSING" in resp.data)

        resp = operator_client.get(f"/compensation/snapshots/{snapshot_id}/export.csv")
        check("CSV export responds 200 with text/csv", resp.status_code == 200 and "text/csv" in resp.content_type)
        check("CSV export contains the Employee name and the Recognized Incentive", b"Alex Verification" in resp.data and b"125.00" in resp.data.replace(b"\r\n", b"\n"))
        from csv import DictReader
        exported = next(DictReader(resp.get_data(as_text=True).splitlines()))
        check("CSV hands off five overtime hours as hours, apart from regular pay",
              Decimal(exported["Overtime Hours"]) == Decimal("5")
              and Decimal(exported["Regular Pay"]) == Decimal("800"))


        # -----------------------------------------------------------------
        # 4. Conferma comunicazione manuale.
        # -----------------------------------------------------------------
        resp = operator_client.get(f"/compensation/snapshots/{snapshot_id}")
        csrf = extract_csrf(resp.data)
        resp = operator_client.post(
            f"/compensation/snapshots/{snapshot_id}/confirm-communication",
            data={"communicated_at": "2026-09-16", "reference": "ADP batch #7", "csrf_token": csrf},
        )
        check("confirming manual communication redirects", resp.status_code in (302, 303))

        with SessionFactory() as s:
            run_after_export = s.get(m.CompensationPreparationRun, run_id)
            check("the run transitions to EXPORTED after the first communication confirmation", run_after_export.status == "EXPORTED")

        # -----------------------------------------------------------------
        # 5. Registrazione risultato + riconciliazione (a deliberate
        # difference on Regular Pay, a missing Tips line, and a
        # Provider-added Holiday line).
        # -----------------------------------------------------------------
        with SessionFactory() as s:
            restaurant_row = s.scalars(
                select(m.Restaurant).where(m.Restaurant.legal_entity_id == legal_entity_id)
            ).one()
            source_system_row = s.scalars(select(m.SourceSystem)).first()
            restaurant_id_for_form = restaurant_row.id
            source_system_id_for_form = source_system_row.id

        resp = operator_client.get(f"/compensation/snapshots/{snapshot_id}")
        csrf = extract_csrf(resp.data)
        resp = operator_client.post(
            f"/compensation/snapshots/{snapshot_id}/reconciliation/new",
            data={
                "restaurant_id": str(restaurant_id_for_form), "source_system_id": str(source_system_id_for_form),
                "run_type": "REGULAR", "period_start": "2026-09-01", "period_end": "2026-09-14",
                "pay_date": "2026-09-18",
                f"regular_pay_{employee_id}": "790.00",
                f"incentive_{employee_id}": "125.00",
                f"other_label_{employee_id}": "Holiday",
                f"other_amount_{employee_id}": "64.00",
                "csrf_token": csrf,
            },
        )
        check("recording the Provider result redirects to the reconciliation", resp.status_code in (302, 303))
        reconciliation_id = int(resp.headers["Location"].rstrip("/").rsplit("/", 1)[-1])

        resp = operator_client.get(f"/compensation/reconciliations/{reconciliation_id}")
        check("reconciliation detail page opens (200)", resp.status_code == 200)
        check("reconciliation shows a DIFFERENT status for Regular Pay", b"DIFFERENT" in resp.data)
        check("reconciliation shows a MISSING status for Tips (approved, not reported)", b"MISSING_IN_PROVIDER" in resp.data)
        check("reconciliation shows the Provider-added Holiday line as MISSING_IN_RFONE", b"Holiday" in resp.data and b"MISSING_IN_RFONE" in resp.data)
        check("reconciliation never renders a Gross/Net comparison line", b"Gross Pay" not in resp.data and b"Net Pay" not in resp.data)

        with SessionFactory() as s:
            from sqlalchemy import select as select2
            diff_line = s.scalars(
                select2(m.CompensationReconciliationLine).where(
                    m.CompensationReconciliationLine.reconciliation_id == reconciliation_id,
                    m.CompensationReconciliationLine.component_label == "Regular Pay",
                    m.CompensationReconciliationLine.employee_id == employee_id,
                )
            ).one()
            diff_line_id = diff_line.id

        resp = operator_client.get(f"/compensation/reconciliations/{reconciliation_id}")
        csrf = extract_csrf(resp.data)
        resp = operator_client.post(
            f"/compensation/reconciliations/{reconciliation_id}/lines/{diff_line_id}/annotate",
            data={"note": "Provider rounded a partial hour; accepted.", "resolution_status": "ACCEPTED", "csrf_token": csrf},
        )
        check("annotating a reconciliation line redirects", resp.status_code in (302, 303))

        with SessionFactory() as s:
            reloaded_line = s.get(m.CompensationReconciliationLine, diff_line_id)
            check(
                "the annotation (note, resolution, resolver) was persisted",
                reloaded_line.resolution_status == "ACCEPTED"
                and reloaded_line.resolved_by == "Payroll Operator"
                and reloaded_line.note == "Provider rounded a partial hour; accepted.",
            )

        # -----------------------------------------------------------------
        # The originally approved values were never overwritten by the
        # Provider's returned result.
        # -----------------------------------------------------------------
        with SessionFactory() as s:
            approved_result = s.scalars(
                select(m.ApprovedEmployeeCompensationResult).where(
                    m.ApprovedEmployeeCompensationResult.snapshot_id == snapshot_id,
                    m.ApprovedEmployeeCompensationResult.employee_id == employee_id,
                )
            ).one()
            check(
                "the Approved Compensation Snapshot's regular_pay is untouched by the Provider's "
                "different reported value (800.00, never overwritten to 790.00)",
                approved_result.regular_pay == Decimal("800.00"),
            )

        with SessionFactory() as s:
            former = m.Employee(display_name="Former Worker", active=False, location_id=location_id)
            stale = m.Employee(display_name="Stale Worker", active=False, location_id=location_id)
            origin = m.Employee(display_name="Origin Only", active=True, location_id=location_id)
            assigned = m.Employee(display_name="Registry Only", active=True, location_id=other_site_id)
            s.add_all([former, stale, origin, assigned])
            s.flush()
            for worker in (assigned, stale):
                s.add(profiles.CompanyMembership(employee_id=worker.id, company_id=payroll_company))
            for worker, site, day in ((former, location_id, 5), (stale, other_site_id, 5),
                                      (stale, location_id, 16), (origin, other_site_id, 5)):
                start = datetime(2026, 9, day, 14, tzinfo=timezone.utc)
                s.add(m.Shift(employee_id=worker.id, location_id=site, clock_in=start,
                              clock_out=start + timedelta(hours=2)))
            stale_id, assigned_id = stale.id, assigned.id
            s.commit()
        roster = operator_client.get(wages).data
        check("active Registry membership without local Clover origin", b"Registry Only" in roster)
        check("inactive worked here with visible badge", b"Former Worker" in roster and b">Inactive<" in roster)
        check("other site and outside period do not qualify", b"Stale Worker" not in roster)
        check("site origin alone does not qualify", b"Origin Only" not in roster)
        general = operator_client.get(wages.split("&")[0]).data
        check("without run only active assigned staff", b"Former Worker" not in general and b"Registry Only" in general)
        check("excluded employee cannot be submitted", post(wages, employee_id=stale_id).status_code == 400)
        detail = operator_client.get(f"/compensation/terms?entity_id={legal_entity_id}&location_id={location_id}"
                                     f"&employee_id={assigned_id}&run_id={run_id}&from_wages=1")
        check("history selector uses the same roster", detail.status_code == 200 and b"Registry Only" in detail.data
              and b"Stale Worker" not in detail.data)

    finally:
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = _TEST_DB_PATH + suffix
            if os.path.exists(candidate):
                try:
                    os.remove(candidate)
                except OSError:
                    pass

    print()
    print(f"{len(checks_passed)} passed, {len(checks_failed)} failed.")
    if checks_failed:
        print("FAILED CHECKS:")
        for c in checks_failed:
            print(" -", c)
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
