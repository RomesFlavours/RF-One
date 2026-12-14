"""Regression coverage for a single weekly OT threshold across confirmed employers."""

from datetime import timedelta
from decimal import Decimal

import pytest

from rfone_data_store import models as m
from rfone_data_store.compensation_period_validation import NOW, WEEK1, _employee, _local, _run, _shift, _site, _term
from rfone_data_store.database import (
    cleanup_disposable_test_database_url, create_configured_engine, create_session_factory, resolve_test_database_url,
)
from rfone_data_store.payroll_calculation import approval, compensation_period, engine, export, joint_employment, period_summary


@pytest.fixture(scope="module")
def session_factory():
    url = resolve_test_database_url("compensation_joint_employment")
    db_engine = create_configured_engine(url)
    try:
        yield create_session_factory(db_engine)
    finally:
        db_engine.dispose()
        cleanup_disposable_test_database_url(url)


@pytest.fixture
def db(session_factory):
    with session_factory() as session:
        yield session
        session.rollback()


def worked(db, employee, site, offset, hours, *, start=10):
    shift = _shift(db, employee, _local(WEEK1 + timedelta(days=offset), start), hours)
    shift.location_id = site.location.id
    db.flush()
    return shift


def confirm(db, employee, *sites, first=WEEK1, until=None):
    return joint_employment.confirm_group(
        db, employee_id=employee.id, entity_ids=[site.legal_entity.id for site in sites],
        effective_from=first, effective_until=until, confirmed_by="Test payroll authority",
    )


def row(db, run, employee):
    return next(result for result in compensation_period.build_run_hours(db, run, now=NOW).rows
                if result.employee_id == employee.id)


def save(db, run, person, site, hours, *, term=None):
    term = term if term is not None else _term(db, person, site.legal_entity)
    engine.calculate_employee_payroll(
        db, run, employee_id=person.id,
        earning_lines=[engine.EarningLineInput(
            compensation_term_id=term.id, hours=Decimal(hours),
            work_date=run.period_start.date() if run.period_start == run.period_end else None,
        )],
    )
    run.status = "CALCULATED"
    return term


@pytest.mark.parametrize("origin", ["Winter Park", "RF Gelati"])
def test_confirmed_employers_share_threshold_and_export_only_their_hours(db, origin):
    source, md = _site(db, origin), _site(db, "Mount Dora")
    employee = _employee(db, source, "One Registry Identity")
    unrelated_person = _employee(db, source, "Other Registry Identity")
    for person in (employee, unrelated_person):
        for day in range(3):
            worked(db, person, source, day, 10)
        worked(db, person, md, 3, 8)
        worked(db, person, md, 4, 7)
    confirm(db, employee, source, md)
    wp_run, md_run = [_run(db, site.legal_entity, WEEK1, WEEK1 + timedelta(days=6)) for site in (source, md)]
    wp_row, md_row = [row(db, run, employee) for run in (wp_run, md_run)]
    assert (wp_row.total_hours, md_row.total_hours) == (30, 15)
    assert (wp_row.overtime_hours, md_row.overtime_hours) == (0, 5)
    assert dict(md_row.hours_by_location) == {source.location.name: 30, md.location.name: 15}
    assert not md_row.hours_reasons
    assert row(db, md_run, unrelated_person).overtime_hours == 0
    summary = period_summary.build_period_summary(
        db, location_id=md.location.id, first_business_date=WEEK1,
        last_business_date=WEEK1 + timedelta(days=6), now=NOW,
    )
    assert next(item for item in summary.rows if item.employee_id == employee.id).overtime_hours == 5

    save(db, wp_run, employee, source, "30")
    md_term = save(db, md_run, employee, md, "15")
    with pytest.raises(approval.CompensationPreparationIncompleteDataError, match="Regular Hours"):
        approval.approve_compensation_preparation(db, calculation_run_id=md_run.id, approved_by="Payroll")
    save(db, md_run, employee, md, "10", term=md_term)
    approved = [approval.approve_compensation_preparation(db, calculation_run_id=run.id, approved_by="Payroll")
                for run in (wp_run, md_run)]
    provider = m.SourceSystem(code="JOINT_TEST_PROVIDER", name="Joint Test Provider")
    db.add(provider)
    db.flush()
    for site, key in ((source, "source-key"), (md, "md-key")):
        db.add(m.PayrollProviderEmployeeIdentity(
            source_system_id=provider.id, restaurant_id=site.restaurant.id, employee_id=employee.id,
            external_employee_key=key, mapping_status="RESOLVED",
        ))
    db.flush()
    exports = [export.build_export_rows(db, snapshot_id=snapshot.id)[0] for snapshot in approved]
    assert [(item.regular_hours, item.overtime_hours, item.joint_employment) for item in exports] == [
        (30, 0, True), (10, 5, True),
    ]
    assert [item.provider_external_employee_key for item in exports] == ["source-key", "md-key"]
    assert exports[1].joint_workweeks == [
        {"workweek_start": WEEK1.isoformat(), "regular_hours": "10.00", "overtime_hours": "5.00",
         "worked_seconds": "54000.0", "overtime_seconds": "18000.0"},
    ]
    assert exports[1].straight_time_rates == ["20.00"]


def test_partial_period_counts_pre_period_hours_at_other_employer(db):
    wp, md = _site(db), _site(db, "Mount Dora")
    employee = _employee(db, wp, "Cross-site Employee")
    for day in range(4):
        worked(db, employee, wp, day, 10)
    worked(db, employee, md, 4, 5)
    worked(db, employee, wp, 4, 3, start=17)
    confirm(db, employee, wp, md)
    day = WEEK1 + timedelta(days=4)
    wp_row = row(db, _run(db, wp.legal_entity, day, day), employee)
    md_run = _run(db, md.legal_entity, day, day)
    md_row = row(db, md_run, employee)
    assert (wp_row.total_hours, wp_row.overtime_hours, md_row.total_hours, md_row.overtime_hours) == (3, 3, 5, 5)
    assert dict(md_row.hours_by_location) == {wp.location.name: 3, md.location.name: 5}
    save(db, md_run, employee, md, "0")
    snapshot = approval.approve_compensation_preparation(db, calculation_run_id=md_run.id, approved_by="Payroll")
    payroll_row = export.build_export_rows(db, snapshot_id=snapshot.id)[0]
    assert (payroll_row.regular_pay, payroll_row.overtime_hours, payroll_row.straight_time_rates) == (0, 5, ["20.00"])


def test_same_entity_includes_earlier_hours_from_a_second_location(db):
    wp, md = _site(db), _site(db, "Mount Dora")
    md.restaurant.legal_entity_id = wp.legal_entity.id
    employee = _employee(db, wp, "Same Employer")
    for day in range(4):
        worked(db, employee, wp, day, 10)
    worked(db, employee, md, 4, 5)
    day = WEEK1 + timedelta(days=4)
    result = row(db, _run(db, wp.legal_entity, day, day), employee)
    assert (result.total_hours, result.regular_hours, result.overtime_hours) == (5, 0, 5)
    assert result.overtime_by_location == {md.location.id: 5 * 3600}
    assert not result.joint_employment


@pytest.mark.parametrize("problem", ["overlap", "unlocated", "partial_confirmation"])
def test_uncertain_joint_hours_are_not_approved(db, problem):
    wp, md = _site(db), _site(db, "Mount Dora")
    employee = _employee(db, wp, "Needs Review")
    worked(db, employee, wp, 0, 8)
    shift = worked(db, employee, md, 0 if problem == "overlap" else 1, 5)
    if problem == "unlocated":
        shift.location_id = None
    first = WEEK1 + timedelta(days=1) if problem == "partial_confirmation" else WEEK1
    confirm(db, employee, wp, md, first=first)
    run = _run(db, wp.legal_entity, WEEK1, WEEK1 + timedelta(days=6))
    result = row(db, run, employee)
    assert result.overtime_hours is None
    assert result.hours_reasons
    save(db, run, employee, wp, "8")
    with pytest.raises(approval.CompensationPreparationIncompleteDataError, match="Cannot approve overtime"):
        approval.approve_compensation_preparation(db, calculation_run_id=run.id, approved_by="Payroll")


def test_no_confirmation_and_expired_confirmation_keep_entities_separate(db):
    wp, md = _site(db), _site(db, "Mount Dora")
    employee = _employee(db, wp, "Independent Employee")
    for day in range(3):
        worked(db, employee, wp, day, 10)
    worked(db, employee, md, 3, 8)
    worked(db, employee, md, 4, 7)
    run = _run(db, md.legal_entity, WEEK1, WEEK1 + timedelta(days=6))
    assert not row(db, run, employee).joint_employment
    assert row(db, run, employee).overtime_hours == 0
    confirm(db, employee, wp, md, first=WEEK1 - timedelta(days=7), until=WEEK1)
    assert not row(db, run, employee).joint_employment
    assert row(db, run, employee).overtime_hours == 0


def test_three_confirmed_entities_and_a_fresh_threshold_next_week(db):
    wp, gelati, md = _site(db), _site(db, "RF Gelati"), _site(db, "Mount Dora")
    employee = _employee(db, wp, "Three Employers")
    for day in range(2):
        worked(db, employee, wp, day, 10)
    worked(db, employee, gelati, 2, 10)
    worked(db, employee, md, 3, 8)
    worked(db, employee, md, 4, 7)
    worked(db, employee, md, 7, 10)
    confirm(db, employee, wp, gelati, md)
    result = row(db, _run(db, md.legal_entity, WEEK1, WEEK1 + timedelta(days=8)), employee)
    assert (result.total_hours, result.regular_hours, result.overtime_hours) == (25, 20, 5)


def test_overlapping_confirmations_are_rejected(db):
    wp, gelati, md = _site(db), _site(db, "RF Gelati"), _site(db, "Mount Dora")
    employee = _employee(db, wp, "Overlapping Confirmations")
    confirm(db, employee, wp, md)
    with pytest.raises(ValueError, match="overlapping"):
        confirm(db, employee, gelati, md, first=WEEK1 + timedelta(days=7))
