"""Payroll Calculation Engine — minimum services only (Product Owner
decision, corrected Option C; then corrected again for multi-rate earning
lines).

Computes RF-One's INTERNAL EXPECTED payroll. An Employee may work at more
than one hourly rate within the same calculation run (e.g. Server hours and
Manager hours) — each rate is its own `EmployeePayrollCalculationEarningLine`,
and the `EmployeePayrollCalculation` summary aggregates them:

    line.regular_pay      = line.regular_hours x line.hourly_rate_used
    summary.regular_hours = SUM(line.regular_hours)
    summary.regular_pay   = SUM(line.regular_pay)
    summary.gross_pay     = summary.regular_pay + tips_amount + bonus_amount

This is never the actual payroll processed by the external provider (ADP) —
that remains `rfone_data_store.payroll` / `payroll_runs` /
`employee_payroll_results`, unchanged. Naming note: this engine's internal
run concept is `CompensationPreparationRun` (formerly `PayrollCalculationRun`
— renamed by explicit Product Owner decision, since RF-One does not perform
Payroll), never to be confused with the Administration/Payroll domain's own
`PayrollRun`.

No overtime, deductions, taxes, employer taxes, bonus formula, or
payroll-provider submission is computed here. `tips_amount` and
`bonus_amount` are always caller-supplied employee-summary input facts —
never split into earning lines — and Tips calculation logic
(`rfone_data_store.tips`) and Bonus rules (future Performance Shared Domain
capability) are never invoked or reimplemented by this module.

Compensation V1 manual Payroll Handoff task: `calculate_employee_payroll`
also resolves this Employee/run's persisted `IncentiveContribution` rows
(`rfone_data_store.payroll_calculation.incentives`) and sets
`incentive_recognized_amount = MAX(0, SUM(contribution.amount))` — never a
separate "Disincentive" value (functional spec §14). `tip_credit_makeup_amount`
is an optional caller-supplied input, left `None` ("to be completed by the
Payroll Provider") when not supplied — never defaulted to zero. Re-calling
this function for the same (run, employee) replaces the prior summary and
its earning lines (delete-then-insert) — never leaves two summaries for one
employee in one run — but only while the run is still OPEN/CALCULATED;
recalculating an already-APPROVED run's employee is rejected, since its
values were already copied into an immutable `ApprovedCompensationSnapshot`.

Compensation is resolved exclusively from the existing
`EmployeeCompensationTerm` rows. This engine does not auto-pick "the" rate
for an Employee — the caller selects which `compensation_term_id` applies to
each earning line (Product Owner decision, rule 6: the existing
`EmployeeCompensationTerm`/`function_label` model already allows more than
one concurrently valid HOURLY term for the same Employee under different
functions — Compensation Terms.md, "Multiple functions / multiple rates" —
so no change to that model or to `rfone_data_store.payroll_calculation.compensation`
was needed). This engine only VALIDATES that the selected term actually belongs
to the Employee, to the Legal Entity of the `CompensationPreparationRun`
(`EmployeeCompensationTerm.legal_entity_id`), is HOURLY, and is effective
for the line's `work_date` (or, when `work_date` is absent, for the
calculation run's period) — reusing the existing `terms_valid_during`
helper rather than inventing a new effective-date rule. A term with a NULL
`legal_entity_id` is always rejected — it cannot prove which Legal Entity it
belongs to (a data-readiness/backfill condition for historical rows, not a
model contradiction).

Every `CompensationPreparationRun` belongs to exactly one Legal Entity
(`legal_entity_id` — Product Owner decision: the canonical `LegalEntity`
model, not `Restaurant`. An earlier version of this engine used
`restaurant_id`, reusing `Restaurant` as the Legal Entity; a follow-up
read-only verification confirmed `Restaurant` is formally an Operational
Unit, not the Legal Entity — a Legal Entity may own several Restaurants, so
scoping by `restaurant_id` would have incorrectly split one Legal Entity's
payroll across its Restaurants. `LegalEntity` is used instead). Results for
different Legal Entities are never combined into one run, and a
compensation term belonging to a different Legal Entity is rejected before
anything is persisted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from . import compensation as compensation_helpers
from . import incentives as incentive_helpers

_MINOR_UNIT = Decimal(100)
_CENTS = Decimal("0.01")
_EDITABLE_STATUSES = ("OPEN", "CALCULATED")


def _minor_to_decimal(amount_minor: int) -> Decimal:
    return Decimal(amount_minor) / _MINOR_UNIT


def _as_naive_utc(value: datetime) -> datetime:
    """Strips `tzinfo` if present, never converts it (this schema's own
    convention — models.py module docstring — is that persisted datetimes
    are already normalized to UTC by the application/ingestion layer before
    persisting, tz-aware or not). SQLite, unlike PostgreSQL, does not
    reliably round-trip `tzinfo` on a `DateTime(timezone=True)` column once
    an ORM object is reloaded from a real query rather than served from the
    Session identity map — comparing a reloaded (naive) term against a
    caller-supplied aware bound would otherwise raise `TypeError`
    nondeterministically. Normalizing both sides the same way keeps the
    effective-date check correct regardless of backend or object-identity
    timing."""
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


@dataclass(frozen=True)
class _NormalizedTerm:
    """A `compensation.CompensationTermLike`-shaped, naive-UTC view of one
    `EmployeeCompensationTerm` row — passed into the existing
    `terms_valid_during` helper instead of the raw ORM row, so normalization
    never mutates real persisted state."""

    function_label: str
    valid_from: datetime
    valid_to: datetime | None


@dataclass(frozen=True)
class EarningLineInput:
    """One caller-supplied earning-line request: this many hours, at the
    rate carried by this specific `EmployeeCompensationTerm`. `work_date` is
    optional (Product Owner decision, rule 2) — when absent, effective-date
    validation falls back to the calculation run's whole period."""

    compensation_term_id: int
    hours: Decimal
    work_date: date | None = None


class InvalidCompensationTermError(ValueError):
    """Raised when a caller-selected `compensation_term_id` cannot be used
    for an earning line — wrong Employee, wrong Legal Entity, not HOURLY, or
    not effective for the line's `work_date`/the run's period. RF-One never
    silently substitutes a different term."""


class CalculationRunNotEditableError(ValueError):
    """Raised when `calculate_employee_payroll` is called against a
    `CompensationPreparationRun` that is no longer OPEN/CALCULATED (already
    APPROVED/EXPORTED/CLOSED) — its values were already copied into an
    immutable `ApprovedCompensationSnapshot` and must never be silently
    replaced."""


def _validate_hourly_term_effective(
    session: Session,
    *,
    compensation_term_id: int,
    employee_id: int,
    legal_entity_id: int,
    work_date: date | None,
    period_start: datetime,
    period_end: datetime,
) -> m.EmployeeCompensationTerm:
    term = session.get(m.EmployeeCompensationTerm, compensation_term_id)
    if term is None:
        raise InvalidCompensationTermError(
            f"EmployeeCompensationTerm {compensation_term_id} does not exist"
        )
    if term.employee_id != employee_id:
        raise InvalidCompensationTermError(
            f"EmployeeCompensationTerm {compensation_term_id} does not belong to "
            f"employee_id={employee_id}"
        )
    if term.legal_entity_id != legal_entity_id:
        raise InvalidCompensationTermError(
            f"EmployeeCompensationTerm {compensation_term_id} belongs to a different "
            f"Legal Entity (legal_entity_id={term.legal_entity_id!r}) than the "
            f"CompensationPreparationRun's Legal Entity (legal_entity_id={legal_entity_id})"
        )
    if term.compensation_basis != compensation_helpers.HOURLY:
        raise InvalidCompensationTermError(
            f"EmployeeCompensationTerm {compensation_term_id} is not HOURLY"
        )

    normalized = _NormalizedTerm(
        function_label=term.function_label,
        valid_from=_as_naive_utc(term.valid_from),
        valid_to=_as_naive_utc(term.valid_to) if term.valid_to is not None else None,
    )
    if work_date is not None:
        # A single calendar day, as a half-open [day, day+1) window — the
        # same interval-overlap semantics `terms_valid_during` already uses
        # for a period, applied to one day instead of inventing a separate
        # point-in-time rule.
        day_start = datetime(work_date.year, work_date.month, work_date.day)
        window_start, window_end = day_start, day_start + timedelta(days=1)
    else:
        window_start, window_end = _as_naive_utc(period_start), _as_naive_utc(period_end)

    active = compensation_helpers.terms_valid_during([normalized], window_start, window_end)
    if not active:
        when = (
            f"work_date={work_date}"
            if work_date is not None
            else f"period {period_start}..{period_end}"
        )
        raise InvalidCompensationTermError(
            f"EmployeeCompensationTerm {compensation_term_id} is not effective for {when}"
        )
    return term


def calculate_earning_line(*, hours: Decimal, hourly_rate: Decimal) -> Decimal:
    """`regular_pay` for one earning line — the entire per-line MVP formula
    (Product Owner decision, rule 4). No overtime, no deductions, no taxes."""

    return (hours * hourly_rate).quantize(_CENTS)


class RunLocationError(ValueError):
    """Raised when a run's Location cannot be used for its Legal Entity
    (COMPENSATION_PER_LOCATION_001): the Location does not exist, is linked
    to no Restaurant of that Legal Entity, or is linked to more than one —
    RF-One never guesses which payroll a Location belongs to."""


def location_restaurant_links(session: Session, location_id: int) -> list[m.RestaurantLocation]:
    """The currently open Restaurant links of one Location."""
    return list(session.scalars(
        select(m.RestaurantLocation).where(
            m.RestaurantLocation.location_id == location_id,
            m.RestaurantLocation.valid_to.is_(None),
        ).order_by(m.RestaurantLocation.id)
    ).all())


def legal_entity_for_location(session: Session, location_id: int) -> tuple[int, int]:
    """(legal_entity_id, restaurant_id) of a Location, through
    Location -> RestaurantLocation (open) -> Restaurant.legal_entity_id.
    Raises `RunLocationError` unless exactly one Restaurant with a Legal
    Entity answers: the payroll of a Location is never inferred from its
    name or from the Employee's home Location."""
    if session.get(m.Location, location_id) is None:
        raise RunLocationError(f"Location {location_id} does not exist")
    restaurants = {}
    for link in location_restaurant_links(session, location_id):
        restaurant = session.get(m.Restaurant, link.restaurant_id) if link.restaurant_id else None
        if restaurant is not None:
            restaurants[restaurant.id] = restaurant
    if not restaurants:
        raise RunLocationError(f"Location {location_id} is linked to no Restaurant: its Legal Entity is unknown")
    if len(restaurants) > 1:
        raise RunLocationError(
            f"Location {location_id} is linked to more than one Restaurant "
            f"({sorted(restaurants)}): its Legal Entity is ambiguous"
        )
    restaurant = next(iter(restaurants.values()))
    if restaurant.legal_entity_id is None:
        raise RunLocationError(
            f"Restaurant {restaurant.name!r} of Location {location_id} has no Legal Entity on file"
        )
    return restaurant.legal_entity_id, restaurant.id


def locations_of_legal_entity(session: Session, legal_entity_id: int) -> list[m.Location]:
    """Every Location whose open Restaurant link resolves, unambiguously, to
    this Legal Entity — the only Locations a run of this LLC may use."""
    candidates = session.scalars(
        select(m.Location)
        .join(m.RestaurantLocation, m.RestaurantLocation.location_id == m.Location.id)
        .join(m.Restaurant, m.Restaurant.id == m.RestaurantLocation.restaurant_id)
        .where(m.Restaurant.legal_entity_id == legal_entity_id, m.RestaurantLocation.valid_to.is_(None))
        .order_by(m.Location.name, m.Location.id)
    ).unique().all()
    result = []
    for location in candidates:
        try:
            if legal_entity_for_location(session, location.id)[0] == legal_entity_id:
                result.append(location)
        except RunLocationError:
            continue
    return result


def create_calculation_run(
    session: Session,
    *,
    legal_entity_id: int | None = None,
    period_start: datetime,
    period_end: datetime,
    status: str = "OPEN",
    location_id: int | None = None,
    expected_pay_date: date | None = None,
) -> m.CompensationPreparationRun:
    """Creates one `CompensationPreparationRun` — RF-One's own expected-payroll
    calculation cycle, never the Administration/Payroll domain's
    provider-facing `PayrollRun`. Results for different Legal Entities are
    never combined into one run.

    COMPENSATION_PER_LOCATION_001: a run is for ONE Location, and its Legal
    Entity is derived from that Location (`legal_entity_for_location`). When
    both are given they must agree (`RunLocationError` otherwise). A run
    without a Location can still be created for backward compatibility, but
    it cannot be approved (`compensation_period.approval_blockers`).
    `expected_pay_date` is entered by hand: no payroll calendar generates it."""

    if period_end < period_start:
        raise ValueError("period_end cannot be before period_start")
    if location_id is not None:
        derived, _restaurant_id = legal_entity_for_location(session, location_id)
        if legal_entity_id is not None and legal_entity_id != derived:
            raise RunLocationError(
                f"Location {location_id} belongs to Legal Entity {derived}, not {legal_entity_id}"
            )
        legal_entity_id = derived
    if legal_entity_id is None:
        raise ValueError("create_calculation_run requires a Location (or, for legacy callers, a Legal Entity)")

    run = m.CompensationPreparationRun(
        legal_entity_id=legal_entity_id, location_id=location_id, period_start=period_start,
        period_end=period_end, expected_pay_date=expected_pay_date, status=status,
    )
    session.add(run)
    session.flush()
    return run


def set_run_location(
    session: Session, run: m.CompensationPreparationRun, *, location_id: int,
    expected_pay_date: date | None = None,
) -> m.CompensationPreparationRun:
    """Explicit selection of the Location (and, optionally, the expected pay
    date) of an existing OPEN/CALCULATED run — the path for legacy runs whose
    Location could not be recovered unambiguously. The Location must resolve
    to the run's own Legal Entity; an already-set different Location is never
    overwritten silently (its saved calculations would belong to the other
    site), so it is refused."""
    if run.status not in _EDITABLE_STATUSES:
        raise CalculationRunNotEditableError(
            f"CompensationPreparationRun {run.id} is not editable (status={run.status!r})"
        )
    derived, _restaurant_id = legal_entity_for_location(session, location_id)
    if derived != run.legal_entity_id:
        raise RunLocationError(
            f"Location {location_id} belongs to Legal Entity {derived}, not to this run's "
            f"Legal Entity {run.legal_entity_id}"
        )
    if run.location_id is not None and run.location_id != location_id:
        raise RunLocationError(
            f"CompensationPreparationRun {run.id} already belongs to Location {run.location_id}"
        )
    run.location_id = location_id
    if expected_pay_date is not None:
        run.expected_pay_date = expected_pay_date
    session.flush()
    return run


def get_calculation_run(session: Session, calculation_run_id: int) -> m.CompensationPreparationRun | None:
    return session.get(m.CompensationPreparationRun, calculation_run_id)


def calculate_employee_payroll(
    session: Session,
    calculation_run: m.CompensationPreparationRun,
    *,
    employee_id: int,
    earning_lines: Sequence[EarningLineInput],
    tips_amount: Decimal | None = Decimal("0"),
    bonus_amount: Decimal = Decimal("0"),
    tip_credit_makeup_amount: Decimal | None = None,
    overtime_hours: Decimal | None = None,
) -> m.EmployeePayrollCalculation:
    """Validates each requested earning line's selected compensation term,
    persists one `EmployeePayrollCalculationEarningLine` per line, and
    persists the aggregated `EmployeePayrollCalculation` summary.
    `tips_amount`/`bonus_amount` are caller-supplied employee-summary input
    facts (default zero) — never computed here, never split into lines.
    `tip_credit_makeup_amount` is an optional caller-supplied input; left
    `None` ("to be completed by the Payroll Provider") when not given —
    never defaulted to zero.

    `overtime_hours` (COMPENSATION_PER_LOCATION_001) is stored as an HOURS
    figure only, distinguishable in the export: it is never priced, never part
    of `regular_pay`/`gross_pay` — its monetary treatment stays with the
    Payroll Provider. `None` means "not computed" (legacy/manual entry).

    `incentive_recognized_amount` is never a caller-supplied argument — it
    is always resolved from this Employee/run's already-persisted
    `IncentiveContribution` rows (`incentives.calculate_recognized_incentive`),
    so it always reflects whatever Contributions exist at calculation time.
    `gross_pay = regular_pay + tips_amount + bonus_amount +
    incentive_recognized_amount` — `tip_credit_makeup_amount` is preserved
    for handoff but never composed into an RF-One-computed total (its
    calculation belongs to the Payroll Provider).

    Re-calling this for the same (run, employee) replaces the prior summary
    and its earning lines (delete-then-insert), so an operator correcting
    entries before approval never ends up with two summaries for one
    employee in one run. Raises `CalculationRunNotEditableError` if the run
    is no longer OPEN/CALCULATED (already APPROVED/EXPORTED/CLOSED) —
    recalculating an approved run's employee is never allowed; its values
    were already copied into an immutable `ApprovedCompensationSnapshot`.

    Raises `InvalidCompensationTermError` (a `ValueError`) if any requested
    line's `compensation_term_id` does not belong to this Employee, belongs
    to a different Legal Entity than `calculation_run.legal_entity_id` (or
    has a NULL `legal_entity_id` — never assumed to match), is not HOURLY,
    or is not effective for its `work_date`/the run's period — no earning
    line or summary is persisted for a rejected request."""

    if not earning_lines:
        raise ValueError("calculate_employee_payroll requires at least one earning line")
    if overtime_hours is not None and overtime_hours < 0:
        raise ValueError("overtime_hours cannot be negative")
    if calculation_run.status not in _EDITABLE_STATUSES:
        raise CalculationRunNotEditableError(
            f"CompensationPreparationRun {calculation_run.id} is not editable "
            f"(status={calculation_run.status!r})"
        )

    resolved_lines: list[tuple[EarningLineInput, m.EmployeeCompensationTerm, Decimal, Decimal]] = []
    for line_input in earning_lines:
        term = _validate_hourly_term_effective(
            session,
            compensation_term_id=line_input.compensation_term_id,
            employee_id=employee_id,
            legal_entity_id=calculation_run.legal_entity_id,
            work_date=line_input.work_date,
            period_start=calculation_run.period_start,
            period_end=calculation_run.period_end,
        )
        hourly_rate = _minor_to_decimal(term.hourly_rate_minor)
        line_pay = calculate_earning_line(hours=line_input.hours, hourly_rate=hourly_rate)
        resolved_lines.append((line_input, term, hourly_rate, line_pay))

    total_regular_hours = sum((li.hours for li, _t, _r, _p in resolved_lines), Decimal("0"))
    total_regular_pay = sum((line_pay for _li, _t, _r, line_pay in resolved_lines), Decimal("0"))

    contributions = incentive_helpers.list_incentive_contributions(
        session, calculation_run_id=calculation_run.id, employee_id=employee_id,
    )
    incentive_recognized_amount = incentive_helpers.calculate_recognized_incentive(contributions)

    gross_pay = total_regular_pay + (tips_amount or Decimal("0")) + bonus_amount + incentive_recognized_amount

    existing = session.scalars(
        select(m.EmployeePayrollCalculation).where(
            m.EmployeePayrollCalculation.calculation_run_id == calculation_run.id,
            m.EmployeePayrollCalculation.employee_id == employee_id,
        )
    ).first()
    if existing is not None:
        # Delete the child earning lines explicitly first — the
        # relationship carries no delete-orphan cascade (this schema's own
        # convention elsewhere), so deleting only the parent would try to
        # null out the children's NOT NULL FK instead of removing them.
        for existing_line in existing.earning_lines:
            session.delete(existing_line)
        session.delete(existing)
        session.flush()

    summary = m.EmployeePayrollCalculation(
        calculation_run_id=calculation_run.id,
        employee_id=employee_id,
        regular_hours=total_regular_hours,
        overtime_hours=overtime_hours,
        regular_pay=total_regular_pay,
        tips_amount=tips_amount,
        bonus_amount=bonus_amount,
        incentive_recognized_amount=incentive_recognized_amount,
        tip_credit_makeup_amount=tip_credit_makeup_amount,
        gross_pay=gross_pay,
    )
    session.add(summary)
    session.flush()

    for line_input, term, hourly_rate, line_pay in resolved_lines:
        session.add(
            m.EmployeePayrollCalculationEarningLine(
                employee_payroll_calculation_id=summary.id,
                work_date=line_input.work_date,
                compensation_term_id=term.id,
                regular_hours=line_input.hours,
                hourly_rate_used=hourly_rate,
                regular_pay=line_pay,
            )
        )
    session.flush()
    return summary


def remove_employee_calculation(
    session: Session, calculation_run: m.CompensationPreparationRun, *, employee_id: int,
) -> bool:
    """Removes one Employee's saved calculation (summary and earning lines)
    from an OPEN/CALCULATED run — e.g. a calculation saved for someone who has
    no hours at the run's Location (COMPENSATION_PER_LOCATION_001), which
    blocks approval. Never touches an approved run. True when one existed."""
    if calculation_run.status not in _EDITABLE_STATUSES:
        raise CalculationRunNotEditableError(
            f"CompensationPreparationRun {calculation_run.id} is not editable "
            f"(status={calculation_run.status!r})"
        )
    existing = session.scalars(
        select(m.EmployeePayrollCalculation).where(
            m.EmployeePayrollCalculation.calculation_run_id == calculation_run.id,
            m.EmployeePayrollCalculation.employee_id == employee_id,
        )
    ).first()
    if existing is None:
        return False
    for line in existing.earning_lines:
        session.delete(line)
    session.delete(existing)
    session.flush()
    return True
