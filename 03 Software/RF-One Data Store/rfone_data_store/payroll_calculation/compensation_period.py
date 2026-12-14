"""Who is in a Compensation Preparation Run, and with how many hours.

Product Owner decision (Compensation from real hours): a person is in a
`CompensationPreparationRun` when they worked — when they have Clover Shifts
in the run's period at the run's Location.

COMPENSATION_PER_LOCATION_001 (Product Owner, 2026-12-13): each Location has
its own Legal Entity and its own payroll. A run is for ONE Location; its
Legal Entity is derived from it; the hours, overtime hours and FINAL Tips of
the same person at two Locations stay in two runs, never merged. A Shift
without Location is never imputed to the home Location: it is reported as
uncertain and blocks approval. `approval_blockers` states, before approval,
everything that keeps the run from being complete. An
`EmployeeCompensationTerm` is NEVER a condition for being in the run: it is
only the source of the hourly wage, and a missing wage is shown as MISSING,
never a reason to drop the person.

    Shift -> Location -> RestaurantLocation -> Restaurant.legal_entity_id

The run's period is read as an INCLUSIVE range of Business Dates
(`period_start`'s date to `period_end`'s date), turned into instants by each
Location's own timezone and operating-day cutoff, exactly like the Period
Summary. Hours are counted by the shared `worked_time` module: per Employee
and per Workweek, the first 40 hours are Regular Hours and the rest are
Overtime Hours; the 40 restart every Workweek; Total = Regular + Overtime.
RF-One counts overtime HOURS only — their monetary value stays with the
Payroll Provider (`COMPENSATION_AND_INCOME_COMPOSITION_001.md` §8), and its
absence is never reported as a problem with the hours.

Two statuses are kept apart, per person:

  * Hours: COMPLETE, or INCOMPLETE with the reason — the person's own
    open/invalid/overlapping Shifts, an overtime split that cannot be made
    (no Workweek, ...), or a Shift history starting too late at a Location
    they worked at. Every Location-wide note is also stated once for the
    run (`hours_warnings`).
  * Compensation data: COMPLETE, or INCOMPLETE with the reason (hourly wage
    missing, more than one rate, Tips not available, ...).

A period that has not ended yet makes the whole run PROVISIONAL (stated
once) without making anyone's hours incomplete; an acquired Shift history
that starts after the period begins DOES make the hours of everyone who
worked at that Location INCOMPLETE, because real hours may be missing.

SALARIED people are listed apart (`RunHours.salaried`), from their
Compensation Term, with or without Shifts: Regular/Overtime never apply to a
salary, and Shift hours are informational only.

A Restaurant with no `legal_entity_id`, or a Location linked to no
Restaurant, is never silently skipped: its Shifts in the period are counted
and reported as not attributable to any Legal Entity. Nothing here writes to
the database or guesses an association. Read-only; recomputed on every call.
READY FOR PAYMENT is deliberately not modeled yet."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from ..tips.distribution_engine import business_date_window_utc
from . import compensation as compensation_helpers
from . import engine
from . import incentives as incentives_service
from . import period_summary as period_summary_service
from . import worked_time as wt

UTC = timezone.utc

HOURS_COMPLETE = "HOURS_COMPLETE"
HOURS_INCOMPLETE = "HOURS_INCOMPLETE"
DATA_COMPLETE = "COMPENSATION_DATA_COMPLETE"
DATA_INCOMPLETE = "COMPENSATION_DATA_INCOMPLETE"

_THRESHOLD_SECONDS = float(wt.OVERTIME_WEEKLY_THRESHOLD_HOURS * wt.SECONDS_PER_HOUR)


# ---------------------------------------------------------------------------
# Result shapes
# ---------------------------------------------------------------------------


@dataclass
class UnattributedHours:
    """Shifts in the period that no Legal Entity can claim, and why."""
    location_id: int
    location_name: str | None
    restaurant_id: int | None
    restaurant_name: str | None
    reason: str
    shifts: int
    employees: int


@dataclass
class PersonRow:
    employee_id: int
    display_name: str | None
    worked_seconds: float = 0.0
    overtime_seconds: float | None = 0.0   # None: the overtime split is not available
    location_names: list[str] = field(default_factory=list)
    hours_issues: list[wt.ShiftIssue] = field(default_factory=list)
    hours_reasons: list[str] = field(default_factory=list)
    hourly_terms: list[m.EmployeeCompensationTerm] = field(default_factory=list)
    salaried_terms: list[m.EmployeeCompensationTerm] = field(default_factory=list)
    bonus: Decimal | None = None           # Recognized Incentive; None: nothing entered
    tips: Decimal | None = None            # None: not available
    data_reasons: list[str] = field(default_factory=list)
    uncertain_shifts: int = 0              # Shifts without Location (never counted)

    @property
    def total_hours(self) -> Decimal:
        return wt.hours(self.worked_seconds)

    @property
    def overtime_hours(self) -> Decimal | None:
        return None if self.overtime_seconds is None else wt.hours(self.overtime_seconds)

    @property
    def regular_hours(self) -> Decimal | None:
        # Derived from the two rounded figures so Regular + Overtime == Total exactly.
        overtime = self.overtime_hours
        return None if overtime is None else self.total_hours - overtime

    @property
    def hourly_rates(self) -> list[Decimal]:
        return sorted({
            (Decimal(t.hourly_rate_minor) / 100).quantize(Decimal("0.01")) for t in self.hourly_terms
        })

    @property
    def hourly_wage(self) -> Decimal | None:
        """The wage when exactly one hourly rate applies; None otherwise."""
        rates = self.hourly_rates
        return rates[0] if len(rates) == 1 else None

    @property
    def hours_status(self) -> str:
        return HOURS_INCOMPLETE if self.hours_reasons else HOURS_COMPLETE

    @property
    def data_status(self) -> str:
        return DATA_INCOMPLETE if self.data_reasons else DATA_COMPLETE


@dataclass
class SalariedRow:
    """A person paid on a SALARIED Compensation Term for this Legal Entity
    and period. Listed whether or not they have Shifts: Regular/Overtime
    never apply to a salary, and any Shift hours are informational only."""
    employee_id: int
    display_name: str | None
    terms: list[m.EmployeeCompensationTerm] = field(default_factory=list)
    informational_hours: Decimal | None = None   # None: no Shift in the period


@dataclass
class RunHours:
    run_id: int
    legal_entity_id: int
    first_business_date: date
    last_business_date: date
    rows: list[PersonRow] = field(default_factory=list)
    salaried: list[SalariedRow] = field(default_factory=list)
    # The period has not ended yet: every figure is provisional, but the
    # hours acquired so far are complete as hours (never HOURS INCOMPLETE
    # for this reason alone).
    provisional: bool = False
    # Why some or all hours of this Legal Entity cannot be computed (no
    # Restaurant linked, unconfigured Location, ...).
    problems: list[str] = field(default_factory=list)
    hours_warnings: list[str] = field(default_factory=list)
    unattributed: list[UnattributedHours] = field(default_factory=list)
    tips_available: bool = False
    tips_can_be_omitted: bool = False
    tips_unavailable_reason: str = ""
    location_names: list[str] = field(default_factory=list)
    # COMPENSATION_PER_LOCATION_001: the run's one Location.
    location_id: int | None = None
    location_name: str | None = None
    restaurant_id: int | None = None
    # Shifts without Location of people of this Location: never counted here
    # or elsewhere, and blocking approval until resolved.
    uncertain_shifts: int = 0
    uncertain_employees: int = 0
    # Coverage the acquired Shift history cannot vouch for (no history, latest
    # Shift too old): blocking approval.
    coverage_gaps: list[str] = field(default_factory=list)
    # Shifts whose own Location contradicts their Clover acquisition (counted
    # here and acquired elsewhere, or the reverse): blocking approval, never
    # corrected automatically.
    provenance_conflicts: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Compensation Terms — the source of the wage, never of inclusion
# ---------------------------------------------------------------------------


def _naive(value: datetime) -> datetime:
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


def effective_terms(
    session: Session, run: m.CompensationPreparationRun, *, compensation_basis: str,
    employee_ids: list[int] | None = None,
) -> list[m.EmployeeCompensationTerm]:
    """Every `EmployeeCompensationTerm` of the given basis for this run's
    Legal Entity that is effective at some point during the run's period."""
    query = select(m.EmployeeCompensationTerm).where(
        m.EmployeeCompensationTerm.legal_entity_id == run.legal_entity_id,
        m.EmployeeCompensationTerm.compensation_basis == compensation_basis,
    )
    if employee_ids is not None:
        query = query.where(m.EmployeeCompensationTerm.employee_id.in_(employee_ids))
    period_start, period_end = _naive(run.period_start), _naive(run.period_end)
    active = []
    for term in session.scalars(query).all():
        valid_from = _naive(term.valid_from)
        valid_to = _naive(term.valid_to) if term.valid_to is not None else period_end
        if valid_from < period_end and valid_to > period_start:
            active.append(term)
    return active


# ---------------------------------------------------------------------------
# The run's hours
# ---------------------------------------------------------------------------


def run_business_dates(run: m.CompensationPreparationRun) -> tuple[date, date]:
    return wt.aware_utc(run.period_start).date(), wt.aware_utc(run.period_end).date()


def _location_names(session: Session, ids: set[int]) -> dict[int, str | None]:
    if not ids:
        return {}
    return {loc.id: loc.name for loc in session.scalars(select(m.Location).where(m.Location.id.in_(ids))).all()}


def _unattributed(
    session: Session, *, location: m.Location, restaurant: m.Restaurant | None, reason: str,
    first: date, last: date,
) -> UnattributedHours | None:
    """Shifts of the period at a Location no Legal Entity can claim."""
    if location.timezone and location.operating_day_cutoff_time:
        start, end = business_date_window_utc(location, first, last)
    else:  # no Business Date configuration: a plain UTC day range, only to count
        start = datetime(first.year, first.month, first.day, tzinfo=UTC)
        end = datetime(last.year, last.month, last.day, tzinfo=UTC) + timedelta(days=1)
    shifts = wt.load_location_shifts(session, location_id=location.id, window_start=start, window_end=end)
    counted = wt.shifts_in_period(shifts, period_start=start, period_end=end)
    if not counted:
        return None
    return UnattributedHours(
        location_id=location.id, location_name=location.name,
        restaurant_id=restaurant.id if restaurant else None,
        restaurant_name=restaurant.name if restaurant else None,
        reason=reason, shifts=len(counted), employees=len({s.employee_id for s in counted}),
    )


@dataclass
class _LocationContext:
    location: m.Location
    restaurant_id: int
    period_start: datetime
    period_end: datetime
    windows: wt.WorkweekWindows
    coverage: wt.Coverage

    @property
    def key(self) -> tuple:
        weeks = tuple(self.windows.weeks) if self.windows.weeks is not None else None
        return (self.period_start, self.period_end, weeks)


def build_run_hours(
    session: Session, run: m.CompensationPreparationRun, *, now: datetime | None = None,
) -> RunHours:
    """The run's people and hours, at the run's ONE Location
    (COMPENSATION_PER_LOCATION_001). Never raises for a data condition:
    every gap is stated on the result.

    * Only Shifts attributed to the run's Location are counted
      (`worked_time.attributed_location`: the Shift's own Location, else its
      unique Clover provenance). A Shift without either is never attributed
      to the Employee's home Location: it is reported as a Shift whose
      Location is uncertain (`uncertain_shifts`), and the hours of its
      Employee are INCOMPLETE until it is resolved. A Shift whose own
      Location contradicts its Clover acquisition is reported
      (`provenance_conflicts`) and blocks approval.
    * A partial first Workweek counts the earlier hours of that week at the
      SAME Location only, so overtime hours at another Location (another
      Legal Entity, another payroll) never spill into this run.
    * FINAL Tips are those of the run's Restaurant only."""
    first, last = run_business_dates(run)
    result = RunHours(run.id, run.legal_entity_id, first, last, location_id=run.location_id)
    now = wt.aware_utc(now) or datetime.now(UTC)

    # --- Hours that no Legal Entity can claim (informational) ----------------
    for restaurant in session.scalars(select(m.Restaurant).where(m.Restaurant.legal_entity_id.is_(None))).all():
        for link in session.scalars(
            select(m.RestaurantLocation).where(m.RestaurantLocation.restaurant_id == restaurant.id)
        ).all():
            found = _unattributed(
                session, location=session.get(m.Location, link.location_id), restaurant=restaurant,
                reason="Restaurant has no Legal Entity (Restaurant.legal_entity_id is empty)",
                first=first, last=last,
            )
            if found:
                result.unattributed.append(found)
    linked_locations = select(m.RestaurantLocation.location_id)
    for other in session.scalars(select(m.Location).where(m.Location.id.not_in(linked_locations))).all():
        found = _unattributed(
            session, location=other, restaurant=None, reason="Location is linked to no Restaurant",
            first=first, last=last,
        )
        if found:
            result.unattributed.append(found)

    if run.location_id is None:
        result.problems.append(
            "No Location is selected for this run. Each Location has its own Legal Entity and payroll: "
            "select the Location explicitly; RF-One never guesses it."
        )
        return result

    location = session.get(m.Location, run.location_id)
    result.location_name = location.name if location else None
    result.location_names = [location.name] if location else []
    try:
        legal_entity_id, restaurant_id = engine.legal_entity_for_location(session, run.location_id)
    except engine.RunLocationError as exc:
        result.problems.append(f"{exc}. Hours cannot be attributed to this run's payroll.")
        return result
    if legal_entity_id != run.legal_entity_id:
        result.problems.append(
            f"Location {location.name!r} belongs to Legal Entity {legal_entity_id}, not to this run's "
            f"Legal Entity {run.legal_entity_id}."
        )
        return result
    result.restaurant_id = restaurant_id

    missing = [n for n, v in (("timezone", location.timezone),
                              ("operating-day cutoff", location.operating_day_cutoff_time)) if not v]
    if missing:
        result.problems.append(
            f"Location {location.name!r} has no {' and no '.join(missing)} configured: its Shifts cannot "
            "be turned into Business Dates and are not counted. No default is ever assumed."
        )
        return result

    period_start, period_end = business_date_window_utc(location, first, last)
    windows = wt.workweek_windows(
        session, restaurant_id=restaurant_id, location=location,
        first_business_date=first, last_business_date=last, period_start=period_start,
    )
    cov = wt.coverage(
        session, location=location, window_start=windows.window_start,
        period_start=period_start, period_end=period_end, now=now,
    )
    result.provisional = cov.period_open
    result.hours_warnings.extend(
        f"{location.name}: {w}" for w in cov.messages if not w.startswith("The period has not ended yet")
    )
    if cov.no_history or cov.latest_shift_stale:
        result.coverage_gaps.extend(
            f"{location.name}: {w}" for w in cov.messages if not w.startswith("The period has not ended yet")
            and not w.startswith("Acquired Shifts start at")
        )
    ctx = _LocationContext(location, restaurant_id, period_start, period_end, windows, cov)

    # --- Shifts at this Location only ----------------------------------------
    by_employee: dict[int, list[m.Shift]] = {}
    for shift in wt.load_location_shifts(
        session, location_id=location.id, window_start=windows.window_start, window_end=period_end,
    ):
        by_employee.setdefault(shift.employee_id, []).append(shift)

    # --- Shifts without Location: uncertain, never imputed --------------------
    uncertain = wt.uncertain_shifts(
        session, location_id=location.id, window_start=windows.window_start, window_end=period_end,
        counted_employee_ids=by_employee,
    )
    uncertain_by_employee = uncertain.by_employee
    result.uncertain_shifts = uncertain.shifts
    result.uncertain_employees = uncertain.employees

    # --- Own Location contradicting the Clover acquisition: reported ---------
    conflicts = wt.provenance_conflicts(
        session, location_id=location.id, window_start=windows.window_start, window_end=period_end,
    )
    if conflicts:
        names = wt.location_names(
            session, {c.shift_location_id for c in conflicts} | {i for c in conflicts for i in c.acquired_location_ids},
        )
        result.provenance_conflicts = [c.describe(names) for c in conflicts]

    rows: dict[int, PersonRow] = {}
    for employee_id, shifts in by_employee.items():
        intervals, issues = wt.employee_intervals(
            shifts, window_start=windows.window_start, window_end=period_end,
        )
        worked, overtime = wt.count_hours(
            intervals, period_start=period_start, period_end=period_end,
            weeks=windows.weeks, threshold_seconds=_THRESHOLD_SECONDS,
        )
        if worked <= 0 and not issues:
            continue  # only earlier hours of the first Workweek: not in the run
        row = PersonRow(employee_id=employee_id, display_name=None, hours_issues=issues)
        row.hours_reasons.extend(i.detail for i in issues)
        row.location_names = [location.name]
        row.worked_seconds = worked
        if windows.weeks is None:
            row.overtime_seconds = None
            row.hours_reasons.append(f"Overtime hours not available: {windows.unavailable_reason}")
        else:
            row.overtime_seconds = overtime
        if cov.history_starts_after_period:
            row.hours_reasons.append(f"Shift history starts after the beginning of the period ({location.name}).")
        elif cov.history_starts_late:
            row.hours_reasons.append(
                f"Shift history starts after the beginning of the period's first Workweek "
                f"({location.name}): overtime hours may be understated."
            )
        rows[employee_id] = row

    for employee_id, count in uncertain_by_employee.items():
        row = rows.get(employee_id)
        if row is None:
            row = rows[employee_id] = PersonRow(
                employee_id=employee_id, display_name=None, location_names=[location.name],
            )
        row.uncertain_shifts = count
        row.hours_reasons.append(
            f"{count} Shift(s) without Location in this period or its first Workweek: their Location is "
            "uncertain, so they are not counted here or at any other Location. Resolve their Location first."
        )

    # --- Compensation data: wage, bonus, tips --------------------------------
    _resolve_tips(session, result, ctx, rows)

    if rows:
        for employee in session.scalars(select(m.Employee).where(m.Employee.id.in_(list(rows)))).all():
            rows[employee.id].display_name = employee.display_name

    employee_ids = list(rows)
    if employee_ids:
        for term in effective_terms(session, run, compensation_basis=compensation_helpers.HOURLY,
                                    employee_ids=employee_ids):
            rows[term.employee_id].hourly_terms.append(term)
    # SALARIED: listed from the Compensation Term, separately from the hourly
    # logic. A person holding only SALARIED terms is not an hourly row.
    salaried: dict[int, SalariedRow] = {}
    for term in effective_terms(session, run, compensation_basis=compensation_helpers.SALARIED):
        entry = salaried.setdefault(term.employee_id, SalariedRow(term.employee_id, None))
        entry.terms.append(term)
        if term.employee_id in rows:
            rows[term.employee_id].salaried_terms.append(term)
            entry.informational_hours = rows[term.employee_id].total_hours
    for employee_id, entry in salaried.items():
        if employee_id in rows and not rows[employee_id].hourly_terms:
            entry.display_name = rows.pop(employee_id).display_name
    missing_names = [e for e in salaried if salaried[e].display_name is None]
    if missing_names:
        for employee in session.scalars(select(m.Employee).where(m.Employee.id.in_(missing_names))).all():
            salaried[employee.id].display_name = employee.display_name
    result.salaried = sorted(salaried.values(), key=lambda r: (r.display_name or "", r.employee_id))
    for row in rows.values():
        contributions = incentives_service.list_incentive_contributions(
            session, calculation_run_id=run.id, employee_id=row.employee_id,
        )
        if contributions:
            row.bonus = incentives_service.calculate_recognized_incentive(contributions)

    for row in rows.values():
        if not row.hourly_terms:
            row.data_reasons.append(
                "Hourly wage missing: no HOURLY Compensation Term for this Legal Entity in this period."
            )
        elif len(row.hourly_rates) > 1:
            row.data_reasons.append(
                "More than one hourly rate applies, and Clover Shifts do not say which hours belong to "
                "which function."
            )
        if not result.tips_available and not result.tips_can_be_omitted:
            row.data_reasons.append(f"Tips not available: {result.tips_unavailable_reason}")

    result.rows = sorted(
        rows.values(),
        key=lambda r: ((r.display_name or "").split()[1:] or [""], r.display_name or "", r.employee_id),
    )
    return result


def _resolve_tips(
    session: Session, result: RunHours, ctx: _LocationContext, rows: dict[int, PersonRow],
) -> None:
    """FINAL Tips of the run's Restaurant, through the Period Summary's own
    rule (whole FINAL runs covering every date exactly once; otherwise not
    available — never zero, never prorated). A person with FINAL Tips at
    this Location but no Shift hours here is added to the run with INCOMPLETE
    hours: the Tips are never dropped and never moved to another site."""
    stub = period_summary_service.PeriodSummary(
        location_id=ctx.location.id, location_name=ctx.location.name, restaurant_id=ctx.restaurant_id,
        first_business_date=result.first_business_date, last_business_date=result.last_business_date,
    )
    amounts = period_summary_service.resolve_finalized_tips(session, stub, ctx.location)
    result.hours_warnings.extend(f"{ctx.location.name}: {w}" for w in stub.hours_warnings)
    if stub.tips_status != period_summary_service.TIPS_AVAILABLE:
        result.tips_can_be_omitted = stub.no_final_tips_in_range
        result.tips_unavailable_reason = f"{ctx.location.name}: {stub.tips_unavailable_reason}"
        return
    result.tips_available = True
    for employee_id, amount in amounts.items():
        if employee_id not in rows and amount:
            row = rows[employee_id] = PersonRow(
                employee_id=employee_id, display_name=None, location_names=[ctx.location.name],
            )
            row.hours_reasons.append(
                "FINAL Tips at this Location but no Shift hours here in this period: check the Shifts."
            )
    for row in rows.values():
        row.tips = (Decimal(amounts.get(row.employee_id, 0)) / 100).quantize(Decimal("0.01"))


# ---------------------------------------------------------------------------
# Calculation from the hours, and readiness for approval
# ---------------------------------------------------------------------------


class CompensationFromHoursError(ValueError):
    """Raised when one person's calculation cannot be produced from the
    run's hours: hours incomplete, overtime split unavailable, hourly wage
    missing or ambiguous, Tips not available. Nothing is persisted, and no
    missing figure is ever replaced by zero."""


def _row_for(run_hours: RunHours, employee_id: int) -> PersonRow | None:
    return next((r for r in run_hours.rows if r.employee_id == employee_id), None)


def calculate_from_hours(
    session: Session, run: m.CompensationPreparationRun, *, employee_id: int,
    run_hours: RunHours | None = None, now: datetime | None = None,
    bonus_amount: Decimal = Decimal("0"), tip_credit_makeup_amount: Decimal | None = None,
) -> m.EmployeePayrollCalculation:
    """Saves one person's `EmployeePayrollCalculation` from the run's own
    hours (COMPENSATION_PER_LOCATION_001): Regular Hours priced at the one
    hourly wage of this Legal Entity, Overtime Hours stored as hours only,
    FINAL Tips of this Location. Raises `CompensationFromHoursError` when any
    of these is not complete."""
    run_hours = run_hours or build_run_hours(session, run, now=now)
    if run_hours.problems:
        raise CompensationFromHoursError("; ".join(run_hours.problems))
    row = _row_for(run_hours, employee_id)
    if row is None:
        raise CompensationFromHoursError(
            f"Employee {employee_id} has no hours at this run's Location in this period"
        )
    reasons = row.hours_reasons + row.data_reasons
    if row.overtime_hours is None and not any(r.startswith("Overtime hours not available") for r in reasons):
        reasons.append("Overtime hours not available")
    if reasons:
        raise CompensationFromHoursError(
            f"{row.display_name or employee_id}: cannot calculate from hours — " + "; ".join(reasons)
        )
    wage = row.hourly_wage
    term = max(
        (t for t in row.hourly_terms
         if (Decimal(t.hourly_rate_minor) / 100).quantize(Decimal("0.01")) == wage),
        key=lambda t: (_naive(t.valid_from), t.id),
    )
    return engine.calculate_employee_payroll(
        session, run, employee_id=employee_id,
        earning_lines=[engine.EarningLineInput(compensation_term_id=term.id, hours=row.regular_hours)],
        tips_amount=row.tips, bonus_amount=bonus_amount,
        tip_credit_makeup_amount=tip_credit_makeup_amount, overtime_hours=row.overtime_hours,
    )


def approval_blockers(
    session: Session, run: m.CompensationPreparationRun, *, now: datetime | None = None,
    run_hours: RunHours | None = None, confirm_without_tips: bool = False,
) -> list[str]:
    """Why this run cannot be approved yet; empty when it can
    (COMPENSATION_PER_LOCATION_001). Checks, against the run's own hours:
    Location and expected pay date present; no Location/configuration
    problem; period ended and Shift history acquired; no Shift with uncertain
    Location; every expected person complete and calculated; saved Regular
    Hours, Overtime Hours and Tips equal to the hours; no calculation for
    someone without hours here. SALARIED people stay outside V1 and are
    listed apart, never blocking."""
    blockers: list[str] = []
    if run.expected_pay_date is None:
        blockers.append("Expected pay date missing: enter it by hand (no payroll calendar generates it).")
    run_hours = run_hours or build_run_hours(session, run, now=now)
    blockers.extend(run_hours.problems)
    if run.location_id is None or run_hours.problems:
        return blockers
    # Only the boolean True is an explicit Yes: "no", None, a string or any
    # other truthy value is not (Product Owner, 2026-12-13).
    if run_hours.tips_can_be_omitted and confirm_without_tips is not True:
        blockers.append("Tips not available: confirm explicitly to approve without FINAL Tips.")
    if run_hours.provisional:
        blockers.append("The period has not ended yet: hours are still accruing.")
    blockers.extend(f"Shift coverage: {g}" for g in run_hours.coverage_gaps)
    if run_hours.uncertain_shifts:
        blockers.append(
            f"{run_hours.uncertain_shifts} Shift(s) without Location for {run_hours.uncertain_employees} "
            "person(s) of this Location: their Location is uncertain and must be resolved."
        )
    blockers.extend(f"Shift Location conflict: {c}" for c in run_hours.provenance_conflicts)

    calculations = {
        c.employee_id: c for c in session.scalars(
            select(m.EmployeePayrollCalculation).where(m.EmployeePayrollCalculation.calculation_run_id == run.id)
        ).all()
    }
    if not run_hours.rows:
        blockers.append("Nobody has hours at this Location in this period.")
    for row in run_hours.rows:
        who = row.display_name or f"Employee {row.employee_id}"
        if row.hours_reasons:
            blockers.append(f"{who}: hours incomplete — " + "; ".join(row.hours_reasons))
        if row.data_reasons:
            blockers.append(f"{who}: compensation data incomplete — " + "; ".join(row.data_reasons))
        calc = calculations.get(row.employee_id)
        if calc is None:
            blockers.append(f"{who}: not calculated.")
            continue
        if row.regular_hours is not None and Decimal(calc.regular_hours) != row.regular_hours:
            blockers.append(f"{who}: saved Regular Hours {calc.regular_hours} differ from the hours ({row.regular_hours}).")
        if calc.overtime_hours is None or (
            row.overtime_hours is not None and Decimal(calc.overtime_hours) != row.overtime_hours
        ):
            blockers.append(f"{who}: saved Overtime Hours {calc.overtime_hours} differ from the hours ({row.overtime_hours}).")
        if calc.tips_amount != row.tips:
            blockers.append(f"{who}: saved Tips {calc.tips_amount} differ from FINAL Tips ({row.tips}).")
    in_rows = {row.employee_id for row in run_hours.rows}
    for employee_id in sorted(set(calculations) - in_rows):
        employee = session.get(m.Employee, employee_id)
        who = employee.display_name if employee else f"Employee {employee_id}"
        blockers.append(f"{who}: calculated, but has no hours at this Location in this period.")
    return blockers
