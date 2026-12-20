"""Checks for the shift-based Web workflow, shared by review and submission."""
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from .. import models as m
from . import compensation_period, engine, terms


def locked_run(db, run_id):
    run = db.get(m.CompensationPreparationRun, run_id, with_for_update=True)
    if run:
        terms.lock_entity(db, run.legal_entity_id)
    return run


def covers(term, first, last):
    start = datetime.combine(first, datetime.min.time())
    end = datetime.combine(last + timedelta(days=1), datetime.min.time())
    return (term.valid_from.replace(tzinfo=None) <= start and
            (not term.valid_to or term.valid_to.replace(tzinfo=None) >= end))


def automatic_term(hours, row):
    if (hours.problems or row.hours_reasons or row.regular_hours is None or row.tips is None
            or len(row.hourly_terms) != 1 or row.salaried_terms or row.total_hours <= 0):
        return None
    term = row.hourly_terms[0]
    if covers(term, hours.first_business_date, hours.last_business_date):
        return term
    return None


def calculate_pending(db, run):
    """Never overwrite manual allocations, bonuses or make-up amounts."""
    if run.status not in ("OPEN", "CALCULATED"):
        raise ValueError("Run is no longer editable.")
    hours = compensation_period.build_run_hours(db, run)
    existing = set(db.scalars(select(m.EmployeePayrollCalculation.employee_id).where(
        m.EmployeePayrollCalculation.calculation_run_id == run.id)))
    count = 0
    for row in hours.rows:
        term = automatic_term(hours, row)
        if not term or row.employee_id in existing:
            continue
        engine.calculate_employee_payroll(
            db, run, employee_id=row.employee_id, tips_amount=row.tips,
            earning_lines=[engine.EarningLineInput(compensation_term_id=term.id, hours=row.regular_hours)],
        )
        count += 1
    if count:
        run.status = "OPEN"
    return count


def review(hours, calculations):
    issues = list(hours.problems)
    if hours.provisional:
        issues.append("Period still open. Review after the last business day.")
    if not hours.rows:
        issues.append("No hourly employees with shifts.")
    expected = {row.employee_id for row in hours.rows}
    for employee_id in calculations.keys() - expected:
        issues.append(f"Employee #{employee_id}: saved calculation without matching shifts.")
    for row in hours.rows:
        name = row.display_name or f"Employee #{row.employee_id}"
        calc = calculations.get(row.employee_id)
        if not calc:
            issues.append(f"{name}: not calculated.")
            continue
        if row.hours_reasons or row.regular_hours is None or calc.regular_hours != row.regular_hours:
            issues.append(f"{name}: check Workweek and regular hours against shifts.")
        if row.tips is None or calc.tips_amount != row.tips:
            issues.append(f"{name}: match FINAL Tips before approval.")
        if calc.incentive_recognized_amount != (row.bonus or Decimal(0)):
            issues.append(f"{name}: recalculate incentives.")
        valid = {t.id: t for t in row.hourly_terms}
        for line in calc.earning_lines:
            term = valid.get(line.compensation_term_id)
            first = line.work_date or hours.first_business_date
            last = line.work_date or hours.last_business_date
            if (not term or first < hours.first_business_date or last > hours.last_business_date
                    or not covers(term, first, last) or line.regular_hours < 0
                    or line.hourly_rate_used * 100 != term.hourly_rate_minor):
                issues.append(f"{name}: verify rates and work dates, then recalculate.")
                break
    return issues


def verify(db, run):
    hours = compensation_period.build_run_hours(db, run)
    results = db.scalars(select(m.EmployeePayrollCalculation).where(
        m.EmployeePayrollCalculation.calculation_run_id == run.id))
    issues = review(hours, {r.employee_id: r for r in results})
    if issues:
        raise ValueError(f"Review required ({len(issues)}): " + " ".join(issues[:3]))
