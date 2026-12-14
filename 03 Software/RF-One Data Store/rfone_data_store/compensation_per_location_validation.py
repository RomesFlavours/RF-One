"""Synthetic scenarios for COMPENSATION_PER_LOCATION_001 (Product Owner,
2026-12-13): each Location has its own Legal Entity and payroll; the hours of
one person at two Locations stay separate; each Location may have its own
worked period and pay date.

Two synthetic sites, "Synthetic WP" and "Synthetic MD", each with its own
LLC, Restaurant, Workweek and FINAL Tips (explicit fixtures; never real
data, never AWS). Covered:

  1. the same person at both sites on the same day, different rates and Tips,
     overlapping periods, different pay dates: hours, overtime, Tips,
     snapshot, export and reconciliation stay separate;
  2. partial first Workweek: only earlier hours at the SAME site count;
  3. Shift without Location: flagged, counted nowhere, approval blocked;
  4. incomplete run: never approved with a person or an amount missing;
  5. missing FINAL Tips: never zero, nothing saved, approval blocked;
  6. Payroll Provider mapping of another LLC / ambiguous / without
     Restaurant: never used;
  7. Provider result of another site, LLC or period: refused; actual pay
     date kept apart from the expected one;
  8. legacy snapshot (approved before this rule): unchanged, exportable,
     reconcilable (NO_EXPECTED_DATE), never back-filled;
  9. run creation: Location required, LLC derived, mismatch refused; a
     legacy open run gets its Location only by explicit selection;
 10. Tips (Product Owner, 2026-12-13): a Tips run still to be finalized
     blocks approval and is named; without Tips, only an explicit Yes
     approves and the snapshot records who confirmed and when; the export
     leaves the amount empty with the status "Tips omesse su conferma";
     FINAL Tips arriving after the calculation force a recalculation;
     partial or overlapping FINAL coverage stays blocked;
 11. Clover provenance: repeated, contradictory, Location-less acquisitions;
     an explicit Location contradicting the acquisition is reported and
     blocks approval, never moved; the Period Summary counts exactly what
     the run counts.

Disposable database, every scenario rolled back."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import compensation_test_support as support
from . import models as m
from .payroll_calculation import approval, engine, export, reconciliation
from .payroll_calculation import compensation_period as cp

UTC = timezone.utc
D = Decimal


@dataclass
class ValidationResult:
    success: bool
    checks_passed: list[str] = field(default_factory=list)
    checks_failed: list[str] = field(default_factory=list)

    def check(self, description: str, condition: bool, detail: object = "") -> None:
        if condition:
            self.checks_passed.append(description)
        else:
            self.checks_failed.append(f"{description} {detail}".strip())
            self.success = False


def run_validation(session_factory: sessionmaker[Session]) -> ValidationResult:
    result = ValidationResult(success=True)
    for test in (
        _test_same_person_two_sites_same_day,
        _test_partial_week_counts_only_the_same_site,
        _test_shift_without_location_is_uncertain,
        _test_clover_turn_uses_acquisition_location,
        _test_incomplete_run_is_never_approved,
        _test_missing_tips_never_become_zero,
        _test_provider_mapping_only_of_the_run_llc,
        _test_reconciliation_refuses_other_site_llc_or_period,
        _test_legacy_snapshot_is_preserved,
        _test_run_creation_and_explicit_location,
        _test_pending_tips_run_blocks_approval,
        _test_tips_omission_needs_an_explicit_yes_and_is_recorded,
        _test_final_tips_after_calculation_force_recalculation,
        _test_partial_or_overlapping_final_tips_stay_blocked,
        _test_clover_provenance_edge_cases,
        _test_period_summary_uses_the_same_attribution,
    ):
        with session_factory() as session:
            try:
                test(session, result)
            except Exception as exc:  # a crash is a failed check, not a lost suite
                import traceback
                result.check(f"{test.__name__} ran without error", False, traceback.format_exc())
            finally:
                session.rollback()
    return result


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _llc(session: Session, name: str) -> m.LegalEntity:
    legal_entity = m.LegalEntity(legal_name=name, status="ACTIVE")
    session.add(legal_entity)
    session.flush()
    return legal_entity


def _two_sites(session: Session, tag: str) -> tuple[support.Site, support.Site]:
    wp = support.ensure_site(session, _llc(session, f"Synthetic WP {tag} LLC").id, name=f"Synthetic WP {tag}")
    md = support.ensure_site(session, _llc(session, f"Synthetic MD {tag} LLC").id, name=f"Synthetic MD {tag}")
    return wp, md


def _person(session: Session, home: support.Site, name: str) -> m.Employee:
    employee = m.Employee(location_id=home.location.id, display_name=name)
    session.add(employee)
    session.flush()
    return employee


def _term(session: Session, employee: m.Employee, site: support.Site, rate_minor: int) -> m.EmployeeCompensationTerm:
    term = m.EmployeeCompensationTerm(
        employee_id=employee.id, legal_entity_id=site.legal_entity_id, function_label="Server",
        compensation_basis="HOURLY", hourly_rate_minor=rate_minor, valid_from=datetime(2026, 1, 1, tzinfo=UTC),
    )
    session.add(term)
    session.flush()
    return term


def _shift(session: Session, employee: m.Employee, site: support.Site | None, day: date,
           start_hour: int, hours: float) -> m.Shift:
    start = support.local(day, start_hour)
    shift = m.Shift(employee_id=employee.id, location_id=site.location.id if site else None,
                    clock_in=start, clock_out=start + timedelta(hours=hours))
    session.add(shift)
    session.flush()
    return shift


def _run(session: Session, site: support.Site, first: date, last: date, pay: date | None) -> m.CompensationPreparationRun:
    return engine.create_calculation_run(
        session, location_id=site.location.id,
        period_start=datetime(first.year, first.month, first.day, tzinfo=UTC),
        period_end=datetime(last.year, last.month, last.day, tzinfo=UTC),
        expected_pay_date=pay,
    )


def _row(hours: cp.RunHours, employee: m.Employee) -> cp.PersonRow | None:
    return next((r for r in hours.rows if r.employee_id == employee.id), None)


def _calc(session: Session, run: m.CompensationPreparationRun, employee: m.Employee) -> m.EmployeePayrollCalculation | None:
    return session.scalars(select(m.EmployeePayrollCalculation).where(
        m.EmployeePayrollCalculation.calculation_run_id == run.id,
        m.EmployeePayrollCalculation.employee_id == employee.id,
    )).first()


def _raises(fn, error) -> tuple[bool, str]:
    try:
        fn()
    except error as exc:
        return True, str(exc)
    except Exception as exc:  # the wrong error is a failure, with its text
        return False, f"{type(exc).__name__}: {exc}"
    return False, "no error"


def _source(session: Session, code: str) -> m.SourceSystem:
    source = m.SourceSystem(code=code, name=code)
    session.add(source)
    session.flush()
    return source


def _mapping(session: Session, source: m.SourceSystem, restaurant: m.Restaurant | None,
             employee: m.Employee, key: str) -> None:
    session.add(m.PayrollProviderEmployeeIdentity(
        source_system_id=source.id, restaurant_id=restaurant.id if restaurant else None,
        external_employee_key=key, employee_id=employee.id, mapping_status="RESOLVED",
    ))
    session.flush()


def _provider_result(session: Session, source: m.SourceSystem, site: support.Site, employee: m.Employee,
                     first: date, last: date, pay: date, entries, *, location_id=..., restaurant=None):
    return reconciliation.record_manual_provider_result(
        session, source_system_id=source.id, restaurant_id=(restaurant or site.restaurant).id,
        period_start=datetime(first.year, first.month, first.day, tzinfo=UTC),
        period_end=datetime(last.year, last.month, last.day, tzinfo=UTC),
        pay_date=datetime(pay.year, pay.month, pay.day, tzinfo=UTC), run_type="REGULAR",
        employee_results=[reconciliation.ManualEmployeeResult(
            employee_id=employee.id,
            entries=[reconciliation.ManualEarningEntry(t, t.title(), D(a)) for t, a in entries],
        )],
        created_by="synthetic-operator", location_id=site.location.id if location_id is ... else location_id,
    )


# Overlapping periods with different pay dates.
WP_FIRST, WP_LAST, WP_PAY = date(2026, 9, 7), date(2026, 9, 20), date(2026, 9, 25)
MD_FIRST, MD_LAST, MD_PAY = date(2026, 9, 10), date(2026, 9, 23), date(2026, 9, 28)
SAME_DAY = date(2026, 9, 10)


def _scenario_one(session: Session, tag: str):
    """The same person at both sites, same day, different rates and Tips."""
    wp, md = _two_sites(session, tag)
    person = _person(session, wp, f"Same Person {tag}")
    _term(session, person, wp, 2000)   # $20.00 at the WP LLC
    _term(session, person, md, 1800)   # $18.00 at the MD LLC
    # Synthetic WP, Workweek of Mon 7 Sep: 10 + 10 + 10 + 6 (same day, morning) + 6 = 42 h.
    for day, hours in ((date(2026, 9, 7), 10), (date(2026, 9, 8), 10), (date(2026, 9, 9), 10)):
        _shift(session, person, wp, day, 9, hours)
    _shift(session, person, wp, SAME_DAY, 8, 6)        # 08:00-14:00 at WP
    _shift(session, person, wp, date(2026, 9, 11), 9, 6)
    # Synthetic MD: 5 h the same evening, 8 h on Saturday = 13 h.
    _shift(session, person, md, SAME_DAY, 17, 5)       # 17:00-22:00 at MD
    _shift(session, person, md, date(2026, 9, 12), 10, 8)
    support.add_final_tips(session, wp, {person.id: D("150.00")}, first=WP_FIRST, last=WP_LAST)
    support.add_final_tips(session, md, {person.id: D("60.00")}, first=MD_FIRST, last=MD_LAST)
    run_wp = _run(session, wp, WP_FIRST, WP_LAST, WP_PAY)
    run_md = _run(session, md, MD_FIRST, MD_LAST, MD_PAY)
    return wp, md, person, run_wp, run_md


# ---------------------------------------------------------------------------
# 1. Same person, two sites, same day
# ---------------------------------------------------------------------------


def _test_same_person_two_sites_same_day(session: Session, result: ValidationResult) -> None:
    wp, md, person, run_wp, run_md = _scenario_one(session, "S1")
    result.check("1 each run derives its own LLC from its Location",
                 run_wp.legal_entity_id == wp.legal_entity_id and run_md.legal_entity_id == md.legal_entity_id
                 and run_wp.legal_entity_id != run_md.legal_entity_id)

    hours_wp, hours_md = cp.build_run_hours(session, run_wp), cp.build_run_hours(session, run_md)
    row_wp, row_md = _row(hours_wp, person), _row(hours_md, person)
    result.check("1 WP run: only WP Shifts — 42 h = 40 Regular + 2 Overtime",
                 row_wp is not None and (row_wp.total_hours, row_wp.regular_hours, row_wp.overtime_hours)
                 == (D("42.00"), D("40.00"), D("2.00")), row_wp and (row_wp.total_hours, row_wp.overtime_hours))
    result.check("1 MD run: only MD Shifts — 13 h = 13 Regular + 0 Overtime (WP hours never pooled)",
                 row_md is not None and (row_md.total_hours, row_md.regular_hours, row_md.overtime_hours)
                 == (D("13.00"), D("13.00"), D("0.00")), row_md and (row_md.total_hours, row_md.overtime_hours))
    result.check("1 FINAL Tips stay per site: WP 150.00, MD 60.00",
                 row_wp.tips == D("150.00") and row_md.tips == D("60.00"), (row_wp.tips, row_md.tips))
    result.check("1 each run uses the wage of its own LLC: WP 20.00, MD 18.00",
                 row_wp.hourly_wage == D("20.00") and row_md.hourly_wage == D("18.00"),
                 (row_wp.hourly_rates, row_md.hourly_rates))

    support.calculate_all(session, run_wp)
    support.calculate_all(session, run_md)
    calc_wp, calc_md = _calc(session, run_wp, person), _calc(session, run_md, person)
    result.check("1 calculations: WP 40 h x 20 = 800.00 (+2 OT hours not priced); MD 13 h x 18 = 234.00",
                 calc_wp.regular_pay == D("800.00") and calc_wp.overtime_hours == D("2.00")
                 and calc_md.regular_pay == D("234.00") and calc_md.overtime_hours == D("0.00"),
                 (calc_wp.regular_pay, calc_wp.overtime_hours, calc_md.regular_pay))
    result.check("1 gross pay never includes overtime money: WP 800 + 150 Tips = 950.00",
                 calc_wp.gross_pay == D("950.00"), calc_wp.gross_pay)

    snap_wp = approval.approve_compensation_preparation(session, calculation_run_id=run_wp.id, approved_by="synthetic")
    snap_md = approval.approve_compensation_preparation(session, calculation_run_id=run_md.id, approved_by="synthetic")
    result.check("1 snapshots keep Location, LLC, period and expected pay date of their own run",
                 (snap_wp.location_id, snap_wp.legal_entity_id, snap_wp.expected_pay_date)
                 == (wp.location.id, wp.legal_entity_id, WP_PAY)
                 and (snap_md.location_id, snap_md.legal_entity_id, snap_md.expected_pay_date)
                 == (md.location.id, md.legal_entity_id, MD_PAY)
                 and snap_wp.period_start.date() == WP_FIRST and snap_md.period_end.date() == MD_LAST)
    res_wp, res_md = snap_wp.employee_results[0], snap_md.employee_results[0]
    result.check("1 approved results stay separate: WP 40 + 2 OT, tips 150; MD 13 + 0 OT, tips 60",
                 (res_wp.regular_hours, res_wp.overtime_hours, res_wp.tips_amount) == (D("40"), D("2"), D("150"))
                 and (res_md.regular_hours, res_md.overtime_hours, res_md.tips_amount) == (D("13"), D("0"), D("60")),
                 ((res_wp.regular_hours, res_wp.overtime_hours), (res_md.regular_hours, res_md.overtime_hours)))

    source = _source(session, "SYNTH_PROVIDER_S1")
    _mapping(session, source, wp.restaurant, person, "WP-001")
    _mapping(session, source, md.restaurant, person, "MD-077")
    rows_wp = export.build_export_rows(session, snapshot_id=snap_wp.id)
    rows_md = export.build_export_rows(session, snapshot_id=snap_md.id)
    result.check("1 export: each snapshot uses the Provider key of its own LLC (WP-001 / MD-077)",
                 rows_wp[0].provider_external_employee_key == "WP-001"
                 and rows_md[0].provider_external_employee_key == "MD-077",
                 (rows_wp[0].provider_external_employee_key, rows_md[0].provider_external_employee_key))
    result.check("1 export rows carry Location, expected pay date and distinguishable Overtime Hours",
                 rows_wp[0].location_name == wp.location.name and rows_wp[0].expected_pay_date == WP_PAY
                 and rows_wp[0].overtime_hours == D("2") and rows_md[0].location_name == md.location.name
                 and rows_md[0].expected_pay_date == MD_PAY)

    pr_wp = _provider_result(session, source, wp, person, WP_FIRST, WP_LAST, WP_PAY,
                             [("REGULAR", "800.00"), ("TIPS", "150.00")])
    pr_md = _provider_result(session, source, md, person, MD_FIRST, MD_LAST, date(2026, 9, 29),
                             [("REGULAR", "234.00"), ("TIPS", "60.00")])
    rec_wp = reconciliation.reconcile(session, snapshot_id=snap_wp.id, payroll_run_id=pr_wp.id, created_by="synthetic")
    rec_md = reconciliation.reconcile(session, snapshot_id=snap_md.id, payroll_run_id=pr_md.id, created_by="synthetic")
    result.check("1 each reconciliation matches its own site's components",
                 all(l.status == reconciliation.STATUS_MATCH for l in rec_wp.lines if l.rfone_value)
                 and all(l.status == reconciliation.STATUS_MATCH for l in rec_md.lines if l.rfone_value),
                 [(l.component_label, l.status) for l in rec_wp.lines + rec_md.lines])
    result.check("1 pay dates: WP expected = actual (MATCH); MD expected 28 Sep, actual 29 Sep (DIFFERENT), both kept",
                 rec_wp.pay_date_status == "MATCH" and rec_md.pay_date_status == "DIFFERENT"
                 and rec_md.expected_pay_date == MD_PAY and rec_md.actual_pay_date == date(2026, 9, 29))
    ok, why = _raises(lambda: reconciliation.reconcile(
        session, snapshot_id=snap_wp.id, payroll_run_id=pr_md.id, created_by="synthetic"),
        reconciliation.LegalEntityMismatchError)
    result.check("1 the MD Provider result is refused for the WP snapshot", ok, why)


# ---------------------------------------------------------------------------
# 2. Partial first Workweek
# ---------------------------------------------------------------------------


def _test_partial_week_counts_only_the_same_site(session: Session, result: ValidationResult) -> None:
    wp, md = _two_sites(session, "S2")
    person = _person(session, md, "Partial Week Person")
    _term(session, person, md, 1800)
    # Week of Mon 7 Sep. Before the MD period (from Thu 10): 12 h at MD on Tue,
    # 12 h at MD on Wed, and 20 h at WP on Mon (another LLC, another payroll).
    _shift(session, person, wp, date(2026, 9, 7), 6, 10)
    _shift(session, person, wp, date(2026, 9, 7), 17, 10)
    _shift(session, person, md, date(2026, 9, 8), 8, 12)
    _shift(session, person, md, date(2026, 9, 9), 8, 12)
    # Inside the MD period: 20 h at MD -> week total at MD 44 h, 4 h overtime.
    _shift(session, person, md, date(2026, 9, 10), 8, 10)
    _shift(session, person, md, date(2026, 9, 11), 8, 10)
    support.add_final_tips(session, md, {person.id: D("0")}, first=MD_FIRST, last=MD_LAST)
    run_md = _run(session, md, MD_FIRST, MD_LAST, MD_PAY)
    row = _row(cp.build_run_hours(session, run_md), person)
    result.check("2 partial week: 20 h in the period, 4 h overtime from the earlier 24 h at the SAME site",
                 row is not None and (row.total_hours, row.regular_hours, row.overtime_hours)
                 == (D("20.00"), D("16.00"), D("4.00")), row and (row.total_hours, row.overtime_hours))
    result.check("2 ... the 20 h at the other site's LLC never count towards this site's 40",
                 row is not None and row.overtime_hours != D("20.00"))


# ---------------------------------------------------------------------------
# 3. Shift without Location
# ---------------------------------------------------------------------------


def _test_shift_without_location_is_uncertain(session: Session, result: ValidationResult) -> None:
    wp, md, person, run_wp, run_md = _scenario_one(session, "S3")
    _shift(session, person, None, date(2026, 9, 14), 9, 7)   # no Location, inside both periods
    hours_wp = cp.build_run_hours(session, run_wp)
    hours_md = cp.build_run_hours(session, run_md)
    row_wp, row_md = _row(hours_wp, person), _row(hours_md, person)
    result.check("3 the Shift without Location is not imputed to the home site: WP hours stay 42",
                 row_wp.total_hours == D("42.00"), row_wp.total_hours)
    result.check("3 ... nor to the other site: MD hours stay 13", row_md.total_hours == D("13.00"), row_md.total_hours)
    result.check("3 both runs flag it: person hours INCOMPLETE, one uncertain Shift per run",
                 row_wp.hours_status == cp.HOURS_INCOMPLETE and row_md.hours_status == cp.HOURS_INCOMPLETE
                 and hours_wp.uncertain_shifts == 1 and hours_md.uncertain_shifts == 1)
    ok, why = _raises(lambda: cp.calculate_from_hours(session, run_wp, employee_id=person.id),
                      cp.CompensationFromHoursError)
    result.check("3 the person cannot be calculated from uncertain hours", ok, why)
    run_wp.status = "CALCULATED"
    session.flush()
    blockers = cp.approval_blockers(session, run_wp)
    result.check("3 approval blockers name the uncertain Shift",
                 any("without Location" in b for b in blockers), blockers)


# ---------------------------------------------------------------------------
# 4. Incomplete run
# ---------------------------------------------------------------------------


def _test_incomplete_run_is_never_approved(session: Session, result: ValidationResult) -> None:
    wp, _md = _two_sites(session, "S4")
    alice, bruno = _person(session, wp, "Alice Synthetic"), _person(session, wp, "Bruno Synthetic")
    _term(session, alice, wp, 2000)
    _term(session, bruno, wp, 1600)
    support.add_worked_hours(session, wp, alice.id, D("20"), first_day=WP_FIRST)
    support.add_worked_hours(session, wp, bruno.id, D("15"), first_day=WP_FIRST)
    support.add_final_tips(session, wp, {alice.id: D("80"), bruno.id: D("40")}, first=WP_FIRST, last=WP_LAST)
    run = _run(session, wp, WP_FIRST, WP_LAST, WP_PAY)
    cp.calculate_from_hours(session, run, employee_id=alice.id)
    run.status = approval.STATUS_CALCULATED
    session.flush()
    ok, why = _raises(lambda: approval.approve_compensation_preparation(
        session, calculation_run_id=run.id, approved_by="synthetic"), approval.CompensationPreparationBlockedError)
    result.check("4 a run with a person not calculated is refused", ok and "Bruno Synthetic: not calculated" in why, why)
    result.check("4 ... no snapshot exists and the run stays CALCULATED",
                 approval.get_approved_snapshot_by_run(session, run.id) is None and run.status == "CALCULATED")

    cp.calculate_from_hours(session, run, employee_id=bruno.id)
    _calc(session, run, bruno).regular_hours = D("14")   # saved hours no longer match the Shifts
    session.flush()
    ok, why = _raises(lambda: approval.approve_compensation_preparation(
        session, calculation_run_id=run.id, approved_by="synthetic"), approval.CompensationPreparationBlockedError)
    result.check("4 saved hours different from the Shifts are refused", ok and "differ from the hours" in why, why)

    cp.calculate_from_hours(session, run, employee_id=bruno.id)
    snapshot = approval.approve_compensation_preparation(session, calculation_run_id=run.id, approved_by="synthetic")
    result.check("4 once complete, the snapshot holds every expected person with their hours and Tips",
                 {(r.employee_id, r.regular_hours, r.tips_amount) for r in snapshot.employee_results}
                 == {(alice.id, D("20"), D("80")), (bruno.id, D("15"), D("40"))})

    run2 = _run(session, wp, date(2026, 10, 5), date(2026, 10, 11), date(2026, 10, 16))
    run2.status = approval.STATUS_CALCULATED
    ok, why = _raises(lambda: approval.approve_compensation_preparation(
        session, calculation_run_id=run2.id, approved_by="synthetic"), approval.CompensationPreparationNotReadyError)
    result.check("4 a run with no calculation at all is refused", ok, why)


# ---------------------------------------------------------------------------
# 5. Missing FINAL Tips
# ---------------------------------------------------------------------------


def _test_missing_tips_never_become_zero(session: Session, result: ValidationResult) -> None:
    wp, _md = _two_sites(session, "S5")
    person = _person(session, wp, "No Tips Person")
    _term(session, person, wp, 2000)
    support.add_worked_hours(session, wp, person.id, D("10"), first_day=WP_FIRST)
    run = _run(session, wp, WP_FIRST, WP_LAST, WP_PAY)   # no FINAL Tips run for the period
    hours = cp.build_run_hours(session, run)
    row = _row(hours, person)
    result.check("5 missing FINAL Tips may only be omitted after confirmation",
                 row.tips is None and hours.tips_can_be_omitted)
    calc = cp.calculate_from_hours(session, run, employee_id=person.id)
    result.check("5 draft calculation preserves missing Tips as NULL", calc.tips_amount is None)
    run.status = approval.STATUS_CALCULATED
    session.flush()
    ok, why = _raises(lambda: approval.approve_compensation_preparation(
        session, calculation_run_id=run.id, approved_by="synthetic",
        confirm_without_tips=False,
    ), approval.CompensationPreparationBlockedError)
    result.check("5 approval without Yes is refused", ok and "confirm explicitly" in why, why)
    snapshot = approval.approve_compensation_preparation(
        session, calculation_run_id=run.id, approved_by="synthetic", confirm_without_tips=True,
    )
    result.check("5 omission stays NULL in the immutable snapshot and export",
                 snapshot.employee_results[0].tips_amount is None
                 and export.build_export_rows(session, snapshot_id=snapshot.id)[0].tips_amount is None)

    support.add_final_tips(session, wp, {person.id: D("10.00")}, first=WP_FIRST, last=WP_LAST)
    shorter = _run(session, wp, WP_FIRST, WP_LAST - timedelta(days=1), WP_PAY)
    hours = cp.build_run_hours(session, shorter)
    result.check("5 existing FINAL Tips crossing the range cannot be skipped",
                 not hours.tips_available and not hours.tips_can_be_omitted)


def _test_clover_turn_uses_acquisition_location(session: Session, result: ValidationResult) -> None:
    wp, md, person, run_wp, run_md = _scenario_one(session, "Clover")
    source = session.scalar(select(m.SourceSystem).where(m.SourceSystem.code == "CLOVER"))
    if source is None:
        source = _source(session, "CLOVER")
    shift = _shift(session, person, None, date(2026, 9, 14), 9, 7)
    shift.source_system_id, shift.source_shift_id = source.id, "source-shift-audit"
    for site in (md, md):
        ingestion = m.IngestionRun(source_system_id=source.id, location_id=site.location.id,
                                   started_at=shift.clock_in, status="COMPLETE")
        session.add(ingestion)
        session.flush()
        session.add(m.SourceRecord(ingestion_run_id=ingestion.id, source_system_id=source.id,
                                   entity_type="shift", source_id=shift.source_shift_id,
                                   retrieved_at=shift.clock_in))
    session.flush()
    hours_wp = cp.build_run_hours(session, run_wp)
    hours_md = cp.build_run_hours(session, run_md)
    result.check("Clover provenance attributes 7 hours to MD only, even after repeat retrieval",
                 _row(hours_wp, person).total_hours == D("42.00")
                 and _row(hours_md, person).total_hours == D("20.00")
                 and not hours_wp.uncertain_shifts and not hours_md.uncertain_shifts)


# ---------------------------------------------------------------------------
# 6. Provider mapping
# ---------------------------------------------------------------------------


def _test_provider_mapping_only_of_the_run_llc(session: Session, result: ValidationResult) -> None:
    wp, md, person, run_wp, run_md = _scenario_one(session, "S6")
    support.calculate_all(session, run_wp)
    snap = approval.approve_compensation_preparation(session, calculation_run_id=run_wp.id, approved_by="synthetic")
    source = _source(session, "SYNTH_PROVIDER_S6")
    _mapping(session, source, md.restaurant, person, "MD-ONLY")
    session.add(m.PayrollProviderEmployeeIdentity(
        source_system_id=source.id, restaurant_id=wp.restaurant.id, external_employee_key="WP-UNRESOLVED",
        employee_id=person.id, mapping_status="AMBIGUOUS",
    ))
    session.flush()
    row = export.build_export_rows(session, snapshot_id=snap.id)[0]
    result.check("6 a mapping of the other LLC, or not RESOLVED, is never used: MISSING",
                 row.provider_mapping_status == "MISSING" and row.provider_external_employee_key is None,
                 (row.provider_mapping_status, row.provider_external_employee_key))
    _mapping(session, source, wp.restaurant, person, "WP-A")
    other_source = _source(session, "SYNTH_PROVIDER_S6B")
    _mapping(session, other_source, wp.restaurant, person, "WP-B")
    row = export.build_export_rows(session, snapshot_id=snap.id)[0]
    result.check("6 two different keys for the same LLC: AMBIGUOUS, no key shown",
                 row.provider_mapping_status == "AMBIGUOUS" and row.provider_external_employee_key is None,
                 (row.provider_mapping_status, row.provider_external_employee_key))


# ---------------------------------------------------------------------------
# 7. Provider result of another site / LLC / period
# ---------------------------------------------------------------------------


def _test_reconciliation_refuses_other_site_llc_or_period(session: Session, result: ValidationResult) -> None:
    wp, md, person, run_wp, run_md = _scenario_one(session, "S7")
    support.calculate_all(session, run_wp)
    snap = approval.approve_compensation_preparation(session, calculation_run_id=run_wp.id, approved_by="synthetic")
    source = _source(session, "SYNTH_PROVIDER_S7")
    entries = [("REGULAR", "800.00")]

    other_llc = _provider_result(session, source, md, person, WP_FIRST, WP_LAST, WP_PAY, entries)
    ok, why = _raises(lambda: reconciliation.reconcile(session, snapshot_id=snap.id, payroll_run_id=other_llc.id,
                                                       created_by="s"), reconciliation.LegalEntityMismatchError)
    result.check("7 result of the other LLC: refused", ok, why)

    other_site = _provider_result(session, source, wp, person, WP_FIRST, WP_LAST, date(2026, 9, 26), entries,
                                  location_id=md.location.id)
    ok, why = _raises(lambda: reconciliation.reconcile(session, snapshot_id=snap.id, payroll_run_id=other_site.id,
                                                       created_by="s"), reconciliation.LocationMismatchError)
    result.check("7 result recorded for another Location under this LLC's Restaurant: refused", ok, why)

    other_period = _provider_result(session, source, wp, person, WP_FIRST, date(2026, 9, 19), WP_PAY, entries)
    ok, why = _raises(lambda: reconciliation.reconcile(session, snapshot_id=snap.id, payroll_run_id=other_period.id,
                                                       created_by="s"), reconciliation.PeriodMismatchError)
    result.check("7 result of another period: refused", ok, why)

    unlinked = m.Restaurant(name="Synthetic no-LLC Restaurant", legal_entity_id=None)
    session.add(unlinked)
    session.flush()
    no_llc = _provider_result(session, source, wp, person, WP_FIRST, WP_LAST, date(2026, 9, 27), entries,
                              restaurant=unlinked, location_id=None)
    ok, why = _raises(lambda: reconciliation.reconcile(session, snapshot_id=snap.id, payroll_run_id=no_llc.id,
                                                       created_by="s"), reconciliation.LegalEntityMismatchError)
    result.check("7 result whose Restaurant has no LLC: refused (never assumed compatible)", ok, why)
    result.check("7 nothing was reconciled by the refused attempts",
                 not reconciliation.list_reconciliations_for_snapshot(session, snapshot_id=snap.id))


# ---------------------------------------------------------------------------
# 8. Legacy snapshot
# ---------------------------------------------------------------------------


def _test_legacy_snapshot_is_preserved(session: Session, result: ValidationResult) -> None:
    wp, _md = _two_sites(session, "S8")
    person = _person(session, wp, "Legacy Person")
    term = _term(session, person, wp, 2000)
    # A run and snapshot as approved before COMPENSATION_PER_LOCATION_001:
    # no Location, no expected pay date, no overtime hours.
    run = m.CompensationPreparationRun(
        legal_entity_id=wp.legal_entity_id, period_start=datetime(2026, 8, 3, tzinfo=UTC),
        period_end=datetime(2026, 8, 16, tzinfo=UTC), status="APPROVED",
    )
    session.add(run)
    session.flush()
    snapshot = m.ApprovedCompensationSnapshot(
        compensation_preparation_run_id=run.id, legal_entity_id=wp.legal_entity_id,
        period_start=run.period_start, period_end=run.period_end, approved_by="legacy",
        approved_at=datetime(2026, 8, 18, tzinfo=UTC),
    )
    session.add(snapshot)
    session.flush()
    session.add(m.ApprovedEmployeeCompensationResult(
        snapshot_id=snapshot.id, employee_id=person.id, regular_hours=D("30"), regular_pay=D("600.00"),
        tips_amount=D("90.00"), bonus_amount=D("0"), incentive_recognized_amount=D("0"), gross_pay=D("690.00"),
    ))
    session.flush()

    again = approval.approve_compensation_preparation(session, calculation_run_id=run.id, approved_by="other")
    result.check("8 re-approving a legacy run returns the same snapshot, unchanged (no Location invented)",
                 again.id == snapshot.id and again.location_id is None and again.expected_pay_date is None
                 and again.approved_by == "legacy")
    row = export.build_export_rows(session, snapshot_id=snapshot.id)[0]
    result.check("8 a legacy snapshot still exports, with Location, pay date and overtime left empty",
                 row.location_name is None and row.expected_pay_date is None and row.overtime_hours is None
                 and row.gross_pay == D("690.00"))
    source = _source(session, "SYNTH_PROVIDER_S8")
    provider = reconciliation.record_manual_provider_result(
        session, source_system_id=source.id, restaurant_id=wp.restaurant.id,
        period_start=run.period_start, period_end=run.period_end, pay_date=datetime(2026, 8, 21, tzinfo=UTC),
        run_type="REGULAR", created_by="s",
        employee_results=[reconciliation.ManualEmployeeResult(person.id, [
            reconciliation.ManualEarningEntry("REGULAR", "Regular", D("600.00"))])],
    )
    rec = reconciliation.reconcile(session, snapshot_id=snapshot.id, payroll_run_id=provider.id, created_by="s")
    result.check("8 a legacy snapshot reconciles on LLC and period; pay date NO_EXPECTED_DATE (never invented)",
                 rec.pay_date_status == "NO_EXPECTED_DATE" and rec.expected_pay_date is None
                 and rec.actual_pay_date == date(2026, 8, 21))
    session.refresh(snapshot)
    result.check("8 the legacy snapshot itself is never back-filled",
                 snapshot.location_id is None and snapshot.expected_pay_date is None)
    result.check("8 a legacy snapshot gets no invented Tips confirmation; its Tips stay 'included'",
                 snapshot.tips_omission_confirmed_at is None and snapshot.tips_omission_confirmed_by is None
                 and row.tips_status == export.TIPS_STATUS_INCLUDED, row.tips_status)
    # A snapshot approved with omitted Tips before the confirmation was
    # recorded (local revision c2t120261213 only): stated, never presumed.
    run2 = m.CompensationPreparationRun(
        legal_entity_id=wp.legal_entity_id, period_start=datetime(2026, 8, 17, tzinfo=UTC),
        period_end=datetime(2026, 8, 30, tzinfo=UTC), status="APPROVED",
    )
    session.add(run2)
    session.flush()
    snap2 = m.ApprovedCompensationSnapshot(
        compensation_preparation_run_id=run2.id, legal_entity_id=wp.legal_entity_id,
        period_start=run2.period_start, period_end=run2.period_end, approved_by="before-c2u",
        approved_at=datetime(2026, 9, 1, tzinfo=UTC),
    )
    session.add(snap2)
    session.flush()
    session.add(m.ApprovedEmployeeCompensationResult(
        snapshot_id=snap2.id, employee_id=person.id, regular_hours=D("10"), regular_pay=D("200.00"),
        tips_amount=None, bonus_amount=D("0"), incentive_recognized_amount=D("0"), gross_pay=D("200.00"),
    ))
    session.flush()
    row2 = export.build_export_rows(session, snapshot_id=snap2.id)[0]
    result.check("8 omitted Tips without a recorded confirmation are stated as such, never as confirmed",
                 row2.tips_amount is None and row2.tips_status == export.TIPS_STATUS_ABSENT_UNCONFIRMED, row2.tips_status)
    _ = term


# ---------------------------------------------------------------------------
# 9. Run creation and explicit Location
# ---------------------------------------------------------------------------


def _test_run_creation_and_explicit_location(session: Session, result: ValidationResult) -> None:
    wp, md = _two_sites(session, "S9")
    ok, why = _raises(lambda: engine.create_calculation_run(
        session, legal_entity_id=md.legal_entity_id, location_id=wp.location.id,
        period_start=datetime(2026, 9, 7, tzinfo=UTC), period_end=datetime(2026, 9, 20, tzinfo=UTC),
    ), engine.RunLocationError)
    result.check("9 a run whose Location belongs to another LLC is refused", ok, why)

    orphan_merchant = m.Merchant(name="Synthetic orphan merchant")
    session.add(orphan_merchant)
    session.flush()
    orphan = m.Location(merchant_id=orphan_merchant.id, name="Synthetic orphan Location",
                        timezone="America/New_York", operating_day_cutoff_time=time(4, 0))
    session.add(orphan)
    session.flush()
    ok, why = _raises(lambda: engine.create_calculation_run(
        session, location_id=orphan.id,
        period_start=datetime(2026, 9, 7, tzinfo=UTC), period_end=datetime(2026, 9, 20, tzinfo=UTC),
    ), engine.RunLocationError)
    result.check("9 a Location linked to no Restaurant cannot open a run (LLC unknown)", ok, why)

    # A second Location for the WP LLC: that LLC is now ambiguous for legacy runs.
    second = m.Location(merchant_id=orphan_merchant.id, name="Synthetic WP second Location",
                        timezone="America/New_York", operating_day_cutoff_time=time(4, 0))
    session.add(second)
    session.flush()
    second_restaurant = m.Restaurant(name="Synthetic WP second Restaurant", legal_entity_id=wp.legal_entity_id)
    session.add(second_restaurant)
    session.flush()
    session.add(m.RestaurantLocation(restaurant_id=second_restaurant.id, location_id=second.id, is_primary=True))
    session.flush()
    legacy = m.CompensationPreparationRun(
        legal_entity_id=wp.legal_entity_id, period_start=datetime(2026, 9, 7, tzinfo=UTC),
        period_end=datetime(2026, 9, 20, tzinfo=UTC), status="OPEN",
    )
    session.add(legacy)
    session.flush()
    hours = cp.build_run_hours(session, legacy)
    result.check("9 a legacy run without Location shows nobody and asks for the Location",
                 not hours.rows and any("No Location is selected" in p for p in hours.problems), hours.problems)
    result.check("9 the explicit choice offers only the Locations of the run's LLC",
                 {loc.id for loc in engine.locations_of_legal_entity(session, wp.legal_entity_id)}
                 == {wp.location.id, second.id})
    ok, why = _raises(lambda: engine.set_run_location(session, legacy, location_id=md.location.id),
                      engine.RunLocationError)
    result.check("9 selecting a Location of another LLC is refused", ok, why)
    engine.set_run_location(session, legacy, location_id=second.id, expected_pay_date=date(2026, 9, 25))
    result.check("9 the explicit selection saves the Location and the hand-entered pay date",
                 legacy.location_id == second.id and legacy.expected_pay_date == date(2026, 9, 25))
    ok, why = _raises(lambda: engine.set_run_location(session, legacy, location_id=wp.location.id),
                      engine.RunLocationError)
    result.check("9 an already-set Location is never silently replaced", ok, why)


# ---------------------------------------------------------------------------
# 10. Tips: pending runs, explicit Yes, recorded confirmation, export status
# ---------------------------------------------------------------------------


def _approve(session: Session, run, *, confirm, account_id=None):
    try:
        return approval.approve_compensation_preparation(
            session, calculation_run_id=run.id, approved_by="Synthetic Approver",
            confirm_without_tips=confirm, approved_by_account_id=account_id,
        ), ""
    except approval.CompensationPreparationNotReadyError as exc:
        return None, str(exc)


def _account(session: Session, username: str) -> m.RFOneAccount:
    from . import rfone_account_service as accounts
    return accounts.create_account(session, username=username, display_name="Synthetic Approver",
                                   password="SyntheticPass123!", status="ACTIVE")


def _test_pending_tips_run_blocks_approval(session: Session, result: ValidationResult) -> None:
    wp, _md = _two_sites(session, "S10a")
    person = _person(session, wp, "Pending Tips Person")
    _term(session, person, wp, 2000)
    support.add_worked_hours(session, wp, person.id, D("10"), first_day=WP_FIRST)
    run = _run(session, wp, WP_FIRST, WP_LAST, WP_PAY)
    support.calculate_all(session, run)              # no Tips at all: NULL, omittable
    pending = support.add_final_tips(session, wp, {person.id: D("35.00")}, first=WP_LAST - timedelta(days=3),
                                     last=WP_LAST + timedelta(days=3))
    pending.state, pending.finalized_at = m.TIPS_RUN_STATE_CALCULATED, None
    session.flush()
    hours = cp.build_run_hours(session, run)
    result.check("10a a CALCULATED Tips run intersecting the period: Tips neither available nor omittable",
                 not hours.tips_available and not hours.tips_can_be_omitted
                 and f"#{pending.id}" in hours.tips_unavailable_reason, hours.tips_unavailable_reason)
    snapshot, why = _approve(session, run, confirm=True)
    result.check("10a approval refused even with Yes, naming the run to finalize",
                 snapshot is None and f"#{pending.id}" in why and "not yet FINAL" in why, why)
    ok, why = _raises(lambda: cp.calculate_from_hours(session, run, employee_id=person.id), cp.CompensationFromHoursError)
    result.check("10a no calculation from hours while the Tips run is pending", ok and f"#{pending.id}" in why, why)

    failed = support.add_final_tips(session, wp, {}, first=WP_FIRST, last=WP_FIRST + timedelta(days=1))
    failed.state, failed.status = m.TIPS_RUN_STATE_CALCULATED, "FAILED"
    pending.first_business_date = WP_LAST + timedelta(days=1)   # moved outside the period
    session.flush()
    hours = cp.build_run_hours(session, run)
    result.check("10a a failed or non-intersecting CALCULATED run does not block: omission offered again",
                 hours.tips_can_be_omitted, hours.tips_unavailable_reason)


def _test_tips_omission_needs_an_explicit_yes_and_is_recorded(session: Session, result: ValidationResult) -> None:
    wp, md = _two_sites(session, "S10b")
    person = _person(session, wp, "Omitted Tips Person")
    _term(session, person, wp, 2000)
    support.add_worked_hours(session, wp, person.id, D("10"), first_day=WP_FIRST)
    run = _run(session, wp, WP_FIRST, WP_LAST, WP_PAY)
    support.calculate_all(session, run)
    for label, answer in (("No (False)", False), ("an omitted answer (None)", None), ("the string 'yes'", "yes")):
        snapshot, why = _approve(session, run, confirm=answer)
        result.check(f"10b {label} is not an explicit Yes: approval refused",
                     snapshot is None and "confirm explicitly" in why, why)
    account = _account(session, "synthetic_s10b")
    snapshot, why = _approve(session, run, confirm=True, account_id=account.id)
    result.check("10b an explicit Yes approves", snapshot is not None, why)
    result.check("10b the snapshot records who confirmed and when",
                 snapshot.tips_omission_confirmed_by == "Synthetic Approver"
                 and snapshot.tips_omission_confirmed_by_account_id == account.id
                 and snapshot.tips_omission_confirmed_at is not None
                 and snapshot.tips_omission_confirmed_at == snapshot.approved_at)
    row = export.build_export_rows(session, snapshot_id=snapshot.id)[0]
    result.check("10b export: Tips amount empty (None, never 0), status 'Tips omesse su conferma'",
                 row.tips_amount is None and row.tips_status == "Tips omesse su conferma"
                 and row.gross_pay == D("200.00"), (row.tips_amount, row.tips_status, row.gross_pay))

    # With FINAL Tips available a Yes is meaningless: nothing recorded.
    person2 = _person(session, md, "Included Tips Person")
    _term(session, person2, md, 1800)
    support.add_worked_hours(session, md, person2.id, D("10"), first_day=WP_FIRST)
    support.add_final_tips(session, md, {person2.id: D("44.00")}, first=WP_FIRST, last=WP_LAST)
    run2 = _run(session, md, WP_FIRST, WP_LAST, WP_PAY)
    support.calculate_all(session, run2)
    snap2, why = _approve(session, run2, confirm=True, account_id=account.id)
    row2 = export.build_export_rows(session, snapshot_id=snap2.id)[0] if snap2 else None
    result.check("10b with FINAL Tips a Yes records no confirmation; status 'Tips incluse'",
                 snap2 is not None and snap2.tips_omission_confirmed_at is None
                 and snap2.tips_omission_confirmed_by is None and row2.tips_amount == D("44.00")
                 and row2.tips_status == export.TIPS_STATUS_INCLUDED, why)
    ok, why = _raises(lambda: (setattr(snap2, "tips_omission_confirmed_by", "someone"), session.flush()),
                      Exception)
    session.rollback() if ok else None
    result.check("10b the schema refuses a confirmer without a confirmation time", ok, why)


def _test_final_tips_after_calculation_force_recalculation(session: Session, result: ValidationResult) -> None:
    wp, _md = _two_sites(session, "S10c")
    person = _person(session, wp, "Late Tips Person")
    _term(session, person, wp, 2000)
    support.add_worked_hours(session, wp, person.id, D("10"), first_day=WP_FIRST)
    run = _run(session, wp, WP_FIRST, WP_LAST, WP_PAY)
    support.calculate_all(session, run)
    support.add_final_tips(session, wp, {person.id: D("30.00")}, first=WP_FIRST, last=WP_LAST)
    snapshot, why = _approve(session, run, confirm=True)
    result.check("10c FINAL Tips arrived after the calculation: refused even with Yes until recalculated",
                 snapshot is None and "differ from FINAL Tips" in why and "confirm explicitly" not in why, why)
    support.calculate_all(session, run)
    snapshot, why = _approve(session, run, confirm=False)
    result.check("10c after recalculation it approves without any confirmation, with the FINAL Tips",
                 snapshot is not None and snapshot.employee_results[0].tips_amount == D("30.00")
                 and snapshot.tips_omission_confirmed_at is None, why)


def _test_partial_or_overlapping_final_tips_stay_blocked(session: Session, result: ValidationResult) -> None:
    wp, md = _two_sites(session, "S10d")
    for site, tag, extra in ((wp, "partial", None), (md, "overlap", (WP_FIRST, WP_FIRST + timedelta(days=2)))):
        person = _person(session, site, f"{tag} Tips Person")
        term = _term(session, person, site, 2000)
        support.add_worked_hours(session, site, person.id, D("10"), first_day=WP_FIRST)
        if extra is None:
            support.add_final_tips(session, site, {person.id: D("20")}, first=WP_FIRST, last=WP_FIRST + timedelta(days=6))
        else:
            support.add_final_tips(session, site, {person.id: D("20")}, first=WP_FIRST, last=WP_LAST)
            support.add_final_tips(session, site, {person.id: D("5")}, first=extra[0], last=extra[1])
        run = _run(session, site, WP_FIRST, WP_LAST, WP_PAY)
        hours = cp.build_run_hours(session, run)
        result.check(f"10d {tag} FINAL coverage: Tips not available and not omittable",
                     not hours.tips_available and not hours.tips_can_be_omitted, hours.tips_unavailable_reason)
        run.status = approval.STATUS_CALCULATED
        engine.calculate_employee_payroll(session, run, employee_id=person.id, tips_amount=None,
                                          overtime_hours=D("0"),
                                          earning_lines=[engine.EarningLineInput(term.id, D("10"))])
        snapshot, why = _approve(session, run, confirm=True)
        result.check(f"10d {tag} FINAL coverage + Yes: approval refused", snapshot is None, why)


# ---------------------------------------------------------------------------
# 11. Clover provenance and the Period Summary
# ---------------------------------------------------------------------------


def _clover(session: Session) -> m.SourceSystem:
    return session.scalar(select(m.SourceSystem).where(m.SourceSystem.code == "CLOVER")) or _source(session, "CLOVER")


def _acquired(session: Session, shift: m.Shift, source: m.SourceSystem, key: str, *location_ids) -> m.Shift:
    shift.source_system_id, shift.source_shift_id = source.id, key
    for location_id in location_ids:
        ingestion = m.IngestionRun(source_system_id=source.id, location_id=location_id,
                                   started_at=shift.clock_in, status="COMPLETE")
        session.add(ingestion)
        session.flush()
        session.add(m.SourceRecord(ingestion_run_id=ingestion.id, source_system_id=source.id, entity_type="shift",
                                   source_id=key, retrieved_at=shift.clock_in))
    session.flush()
    return shift


def _test_clover_provenance_edge_cases(session: Session, result: ValidationResult) -> None:
    wp, md, person, run_wp, run_md = _scenario_one(session, "S11a")   # WP 42 h, MD 13 h
    clover = _clover(session)
    wp_id, md_id = wp.location.id, md.location.id
    _acquired(session, _shift(session, person, None, date(2026, 9, 14), 9, 7), clover, "s11a-md3", md_id, md_id, md_id)
    hours_wp, hours_md = cp.build_run_hours(session, run_wp), cp.build_run_hours(session, run_md)
    result.check("11a acquired 3 times by MD, no Location: MD only, counted once (13 + 7 = 20 h), WP 42 h",
                 _row(hours_md, person).total_hours == D("20.00") and _row(hours_wp, person).total_hours == D("42.00")
                 and not hours_wp.uncertain_shifts and not hours_md.uncertain_shifts,
                 (_row(hours_wp, person).total_hours, _row(hours_md, person).total_hours))

    _acquired(session, _shift(session, person, None, date(2026, 9, 15), 9, 3), clover, "s11a-both", md_id, wp_id)
    _acquired(session, _shift(session, person, None, date(2026, 9, 16), 9, 2), clover, "s11a-null", md_id, None)
    _shift(session, person, None, date(2026, 9, 17), 9, 1)                               # no provenance at all
    hours_wp, hours_md = cp.build_run_hours(session, run_wp), cp.build_run_hours(session, run_md)
    result.check("11a contradictory, Location-less or absent provenance: counted nowhere, uncertain in both runs",
                 _row(hours_md, person).total_hours == D("20.00") and _row(hours_wp, person).total_hours == D("42.00")
                 and hours_wp.uncertain_shifts == 3 and hours_md.uncertain_shifts == 3,
                 (hours_wp.uncertain_shifts, hours_md.uncertain_shifts))
    ok_wp = any("without Location" in b for b in cp.approval_blockers(session, run_wp, run_hours=hours_wp))
    result.check("11a uncertain Shifts block approval", ok_wp)


def _test_period_summary_uses_the_same_attribution(session: Session, result: ValidationResult) -> None:
    from .payroll_calculation import period_summary as ps
    wp, md, person, run_wp, run_md = _scenario_one(session, "S11b")   # WP 42 h, MD 13 h
    clover = _clover(session)
    wp_id, md_id = wp.location.id, md.location.id
    # Home WP, no Location, acquired by the MD Clover twice -> MD.
    _acquired(session, _shift(session, person, None, date(2026, 9, 14), 9, 7), clover, "s11b-md", md_id, md_id)

    def summary(site, first, last):
        return ps.build_period_summary(session, location_id=site.location.id, first_business_date=first,
                                       last_business_date=last)

    def ps_hours(summary_, employee):
        row = next((r for r in summary_.rows if r.employee_id == employee.id), None)
        return (row.worked_hours, row.overtime_hours) if row else None

    hours_wp, hours_md = cp.build_run_hours(session, run_wp), cp.build_run_hours(session, run_md)
    sum_wp, sum_md = summary(wp, WP_FIRST, WP_LAST), summary(md, MD_FIRST, MD_LAST)
    result.check("11b Period Summary = run, same rule: WP 42 h (2 OT), MD 20 h",
                 ps_hours(sum_wp, person) == (_row(hours_wp, person).total_hours, _row(hours_wp, person).overtime_hours)
                 == (D("42.00"), D("2.00"))
                 and ps_hours(sum_md, person)[0] == _row(hours_md, person).total_hours == D("20.00"),
                 (ps_hours(sum_wp, person), ps_hours(sum_md, person)))

    # Explicit WP Location contradicting an MD acquisition: reported in both
    # runs and both summaries, counted only at WP, never moved.
    conflict = _acquired(session, _shift(session, person, wp, date(2026, 9, 18), 9, 4), clover, "s11b-x", md_id)
    hours_wp, hours_md = cp.build_run_hours(session, run_wp), cp.build_run_hours(session, run_md)
    sum_wp, sum_md = summary(wp, WP_FIRST, WP_LAST), summary(md, MD_FIRST, MD_LAST)
    result.check("11c explicit Location vs Clover acquisition: counted once at its own Location (WP 46 h, MD 20 h)",
                 _row(hours_wp, person).total_hours == D("46.00") and _row(hours_md, person).total_hours == D("20.00")
                 and ps_hours(sum_wp, person)[0] == D("46.00") and ps_hours(sum_md, person)[0] == D("20.00"),
                 (_row(hours_wp, person).total_hours, _row(hours_md, person).total_hours))
    names_ok = all(any(f"#{conflict.id}" in c for c in x)
                   for x in (hours_wp.provenance_conflicts, hours_md.provenance_conflicts,
                             sum_wp.provenance_conflicts, sum_md.provenance_conflicts))
    result.check("11c the conflict is reported in both runs and both Period Summaries", names_ok,
                 (hours_wp.provenance_conflicts, sum_md.provenance_conflicts))
    blockers = cp.approval_blockers(session, run_wp, run_hours=hours_wp)
    result.check("11c the conflict blocks approval (no automatic correction)",
                 any(b.startswith("Shift Location conflict") for b in blockers)
                 and not sum_wp.hours_definitive and conflict.location_id == wp_id)
    result.check("11c the Shift itself is unchanged", conflict.location_id == wp_id)

    # Partial first Workweek at MD (period from Thu 10 Sep): earlier MD hours
    # attributed via Clover count towards MD's 40, never towards WP.
    wp2, md2 = _two_sites(session, "S11d")
    p2 = _person(session, wp2, "Partial Week Clover")
    _term(session, p2, wp2, 2000)
    _term(session, p2, md2, 1800)
    for i, day in enumerate((date(2026, 9, 7), date(2026, 9, 8), date(2026, 9, 9))):
        _acquired(session, _shift(session, p2, None, day, 8, 12), clover, f"s11d-{i}", md2.location.id)
    _shift(session, p2, wp2, date(2026, 9, 7), 21, 2)
    _shift(session, p2, md2, date(2026, 9, 10), 8, 8)
    support.add_final_tips(session, md2, {p2.id: D("0")}, first=MD_FIRST, last=MD_LAST)
    support.add_final_tips(session, wp2, {p2.id: D("0")}, first=WP_FIRST, last=WP_LAST)
    hours_md2 = cp.build_run_hours(session, _run(session, md2, MD_FIRST, MD_LAST, MD_PAY))
    hours_wp2 = cp.build_run_hours(session, _run(session, wp2, WP_FIRST, WP_LAST, WP_PAY))
    s_md2 = summary(md2, MD_FIRST, MD_LAST)
    result.check("11d partial week: 36 earlier MD hours via Clover -> MD 8 h = 4 regular + 4 overtime; WP 2 h, 0 OT",
                 (_row(hours_md2, p2).total_hours, _row(hours_md2, p2).overtime_hours) == (D("8.00"), D("4.00"))
                 and (_row(hours_wp2, p2).total_hours, _row(hours_wp2, p2).overtime_hours) == (D("2.00"), D("0.00"))
                 and ps_hours(s_md2, p2) == (D("8.00"), D("4.00")),
                 (_row(hours_md2, p2).total_hours, _row(hours_md2, p2).overtime_hours, ps_hours(s_md2, p2)))
