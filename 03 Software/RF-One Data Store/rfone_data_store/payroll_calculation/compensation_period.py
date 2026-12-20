"""Who is in a Compensation Preparation Run, and with how many hours.

Product Owner decision (Compensation from real hours): a person is in a
`CompensationPreparationRun` when they worked — when they have Clover Shifts
in the run's period at a Location belonging to the run's Legal Entity. An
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
    (e.g. incompatible joint Workweeks), or late Shift history at a Location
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

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import models as m
from ..tips.distribution_engine import business_date_window_utc
from . import compensation as compensation_helpers
from . import incentives as incentives_service
from . import joint_employment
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
    hours_by_location: list[tuple[str, Decimal]] = field(default_factory=list)
    joint_employment: bool = False
    overtime_by_location: dict[int, float] | None = None
    weekly_hours: list[tuple] = field(default_factory=list)
    punches: list[tuple] = field(default_factory=list)
    joint_workweeks: list[dict[str, str]] = field(default_factory=list)
    hours_issues: list[wt.ShiftIssue] = field(default_factory=list)
    hours_reasons: list[str] = field(default_factory=list)
    hourly_terms: list[m.EmployeeCompensationTerm] = field(default_factory=list)
    salaried_terms: list[m.EmployeeCompensationTerm] = field(default_factory=list)
    bonus: Decimal | None = None           # Recognized Incentive; None: nothing entered
    tips: Decimal | None = None            # None: not available
    data_reasons: list[str] = field(default_factory=list)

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
    tips_unavailable_reason: str = ""
    tip_gaps: list[tuple[str, list[date]]] = field(default_factory=list)
    location_names: list[str] = field(default_factory=list)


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
    period_start = _naive(run.period_start)
    period_end = datetime.combine(run.period_end.date() + timedelta(days=1), datetime.min.time())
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
    legal_entity_id: int
    period_start: datetime
    period_end: datetime
    windows: wt.WorkweekWindows
    coverage: wt.Coverage

    @property
    def key(self) -> tuple:
        weeks = tuple(self.windows.weeks) if self.windows.weeks is not None else None
        return (self.period_start, self.period_end, weeks)


def _merge(intervals: list[tuple[datetime, datetime]]) -> tuple[list[tuple[datetime, datetime]], bool]:
    """Union of intervals from several Locations; True when two overlapped."""
    merged: list[tuple[datetime, datetime]] = []
    overlapped = False
    for start, end in sorted(intervals):
        if merged and start < merged[-1][1]:
            overlapped = True
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged, overlapped


def _overtime_at_locations(
    intervals: list[tuple[datetime, datetime, int]], *, week_start: datetime, week_end: datetime,
    period_start: datetime, period_end: datetime,
) -> dict[int, float]:
    totals: dict[int, float] = {}
    for index, start, end in wt.weekly_overtime(
        [(start, end) for start, end, _ in intervals],
        week_start=week_start, week_end=week_end, threshold_seconds=_THRESHOLD_SECONDS,
    ):
        location_id = intervals[index][2]
        totals[location_id] = totals.get(location_id, 0.0) + wt.overlap_seconds(start, end, period_start, period_end)
    return totals


def _joint_overtime(
    row: PersonRow, *, legal_entity_id: int, anchor: _LocationContext,
    groups: list[m.JointEmploymentGroup], contexts: list[_LocationContext],
    by_location: dict[int, list[tuple[datetime, datetime]]],
    shift_issues: dict[int, list[wt.ShiftIssue]], unlocated_intervals: list[tuple[datetime, datetime]],
) -> dict[int, float] | None:
    """Apply one threshold per confirmed group, attributing only this run's overtime."""
    if anchor.windows.weeks is None:
        return None
    overtime: dict[int, float] = {}
    workweeks: list[dict[str, str]] = []
    owned_ids = {ctx.location.id for ctx in contexts if ctx.legal_entity_id == legal_entity_id}
    timezone = ZoneInfo(anchor.location.timezone)
    for week_start, week_end in anchor.windows.weeks:
        first = week_start.astimezone(timezone).date()
        end = week_end.astimezone(timezone).date()
        relevant = [
            group for group in groups
            if group.effective_from < end and (group.effective_until is None or group.effective_until > first)
        ]
        if len(relevant) > 1 or any(
            group.effective_from > first or (group.effective_until is not None and group.effective_until < end)
            for group in relevant
        ):
            row.hours_reasons.append("Joint employment confirmation must cover the whole Workweek.")
            return None
        entities = {legal_entity_id}
        if relevant:
            entities = {member.legal_entity_id for member in relevant[0].members}
        participating = [ctx for ctx in contexts if ctx.legal_entity_id in entities]
        if relevant:
            required_end = min(week_end, anchor.period_end)
            missing_evidence = any(
                ctx.key != anchor.key
                or ctx.coverage.first_shift_start is None
                or ctx.coverage.first_shift_start > week_start
                or any(issue.started_at is None or week_start <= issue.started_at < required_end
                       for issue in shift_issues.get(ctx.location.id, []))
                for ctx in participating
            )
            unlocated = any(start < required_end and end > week_start for start, end in unlocated_intervals)
            if {ctx.legal_entity_id for ctx in participating} != entities or missing_evidence or unlocated:
                row.hours_reasons.append(
                    "Joint overtime unavailable: verify Workweek settings, Clover Shift coverage and Location "
                    "for all confirmed employers."
                )
                return None
        intervals = sorted(
            (max(start, week_start), min(end, week_end), ctx.location.id)
            for ctx in participating for start, end in by_location.get(ctx.location.id, [])
            if start < week_end and end > week_start
        )
        if any(start < previous_end for (_, previous_end, _), (start, _, _) in zip(intervals, intervals[1:])):
            row.hours_reasons.append("Joint overtime unavailable: Shifts overlap within the Workweek.")
            return None
        allocated = _overtime_at_locations(
            intervals, week_start=week_start, week_end=week_end,
            period_start=anchor.period_start, period_end=anchor.period_end,
        )
        for location_id, seconds in allocated.items():
            if location_id in owned_ids:
                overtime[location_id] = overtime.get(location_id, 0.0) + seconds
        worked = sum(wt.overlap_seconds(start, end, anchor.period_start, anchor.period_end)
                     for start, end, location_id in intervals if location_id in owned_ids)
        if worked:
            extra = sum(allocated.get(location_id, 0.0) for location_id in owned_ids)
            week_worked = wt.hours(worked)
            week_overtime = wt.hours(extra)
            workweeks.append({
                "workweek_start": first.isoformat(),
                "regular_hours": str(week_worked - week_overtime),
                "overtime_hours": str(week_overtime),
                "worked_seconds": str(worked),
                "overtime_seconds": str(extra),
            })
    row.joint_workweeks = workweeks
    return overtime


def build_run_hours(
    session: Session, run: m.CompensationPreparationRun, *, now: datetime | None = None, hours_only: bool = False, period_aligned: bool = True,
) -> RunHours:
    """Never raises for a data condition: every gap is stated on the result."""
    first, last = run_business_dates(run)
    result = RunHours(run.id, run.legal_entity_id, first, last)
    now = wt.aware_utc(now) or datetime.now(UTC)

    # Load the run's Locations and the Locations explicitly confirmed for joint employment.
    groups_by_employee: dict[int, list[m.JointEmploymentGroup]] = {}
    entity_ids = {run.legal_entity_id}
    margin = timedelta(days=0 if period_aligned else 6)
    for group in joint_employment.groups_in_window(session, first - margin, last + margin):
        members = {member.legal_entity_id for member in group.members}
        if run.legal_entity_id in members:
            groups_by_employee.setdefault(group.employee_id, []).append(group)
            entity_ids.update(members)
    restaurants = list(session.scalars(
        select(m.Restaurant).where(m.Restaurant.legal_entity_id.in_(entity_ids)).order_by(m.Restaurant.name)
    ))
    restaurants_by_id = {restaurant.id: restaurant for restaurant in restaurants}
    links = list(session.scalars(
        select(m.RestaurantLocation).where(m.RestaurantLocation.restaurant_id.in_(restaurants_by_id))
        .order_by(m.RestaurantLocation.id)
    ))
    own_restaurants = [restaurant for restaurant in restaurants if restaurant.legal_entity_id == run.legal_entity_id]
    if not own_restaurants:
        result.problems.append(
            "No Restaurant is linked to this Legal Entity (Restaurant.legal_entity_id), so no Shift can be "
            "attributed to it. Link the Restaurant to its Legal Entity; RF-One never guesses it."
        )
    incomplete_entities = set()
    for restaurant in restaurants:
        if not any(link.restaurant_id == restaurant.id for link in links):
            incomplete_entities.add(restaurant.legal_entity_id)
            if restaurant.legal_entity_id == run.legal_entity_id:
                result.problems.append(f"Restaurant {restaurant.name!r} has no Location: no Shift can be read for it.")

    contexts: list[_LocationContext] = []
    seen_locations: dict[int, int] = {}
    for link in links:
        entity_id = restaurants_by_id[link.restaurant_id].legal_entity_id
        if link.location_id in seen_locations:
            previous_entity = seen_locations[link.location_id]
            if previous_entity != entity_id:
                incomplete_entities.update((entity_id, previous_entity))
            continue
        seen_locations[link.location_id] = entity_id
        location = session.get(m.Location, link.location_id)
        owned = entity_id == run.legal_entity_id
        if owned:
            result.location_names.append(location.name)
        missing = [n for n, v in (("timezone", location.timezone),
                                  ("operating-day cutoff", location.operating_day_cutoff_time)) if not v]
        if missing:
            incomplete_entities.add(entity_id)
            if owned:
                result.problems.append(
                    f"Location {location.name!r} has no {' and no '.join(missing)} configured: its Shifts cannot "
                    "be turned into Business Dates and are not counted. No default is ever assumed."
                )
            continue
        period_start, period_end = business_date_window_utc(location, first, last)
        windows = wt.workweek_windows(
            session, restaurant_id=link.restaurant_id, location=location,
            first_business_date=first, last_business_date=last, period_start=period_start,
        )
        coverage = wt.coverage(
            session, location=location, window_start=windows.window_start,
            period_start=period_start, period_end=period_end, now=now,
        )
        if owned:
            result.provisional = result.provisional or coverage.period_open
            result.hours_warnings.extend(
                f"{location.name}: {w}" for w in coverage.messages if not w.startswith("The period has not ended yet")
            )
        contexts.append(_LocationContext(location, link.restaurant_id, entity_id, period_start, period_end,
                                         windows, coverage))

    # --- Hours that no Legal Entity can claim -------------------------------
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
    for location in session.scalars(select(m.Location).where(m.Location.id.not_in(linked_locations))).all():
        found = _unattributed(
            session, location=location, restaurant=None, reason="Location is linked to no Restaurant",
            first=first, last=last,
        )
        if found:
            result.unattributed.append(found)

    # --- Per Employee, per Location ----------------------------------------
    per_employee: dict[int, list[tuple[_LocationContext, list, list]]] = {}
    punches = {}
    for ctx in contexts:
        ordinary = ctx
        if period_aligned:
            ordinary = replace(ctx, windows=wt.period_weeks(ctx.location, first, last))
        by_employee: dict[int, list[m.Shift]] = {}
        for shift in wt.load_location_shifts(
            session, location_id=ctx.location.id, window_start=ctx.windows.window_start, window_end=ctx.period_end,
        ):
            if ctx.legal_entity_id == run.legal_entity_id or shift.employee_id in groups_by_employee:
                by_employee.setdefault(shift.employee_id, []).append(shift)
        for employee_id, shifts in by_employee.items():
            # Confirmed joint employers must use the same anchored workweek across their runs.
            site = ctx if employee_id in groups_by_employee else ordinary
            intervals, issues = wt.employee_intervals(
                shifts, window_start=site.windows.window_start, window_end=site.period_end,
            )
            if not hours_only and ctx.legal_entity_id == run.legal_entity_id:
                zone = ZoneInfo(ctx.location.timezone)
                for shift in wt.shifts_in_period(shifts, period_start=ctx.period_start, period_end=ctx.period_end):
                    start, end = wt.official_interval(shift)
                    if start:
                        punches.setdefault(employee_id, []).append((
                            start.astimezone(zone), end.astimezone(zone) if end else None,
                            ctx.location.name, bool(shift.override_in_time or shift.override_out_time),
                        ))
            per_employee.setdefault(employee_id, []).append((site, intervals, issues))

    unlocated_by_employee: dict[int, list[tuple[datetime, datetime]]] = {}
    own_contexts = [ctx for ctx in contexts if ctx.legal_entity_id == run.legal_entity_id]
    if groups_by_employee and own_contexts:
        start = min(ctx.windows.window_start for ctx in own_contexts)
        end = max(ctx.period_end for ctx in own_contexts)
        for shift in session.scalars(select(m.Shift).where(
            m.Shift.employee_id.in_(groups_by_employee), m.Shift.location_id.is_(None),
            func.coalesce(m.Shift.override_in_time, m.Shift.clock_in) < end,
            or_(func.coalesce(m.Shift.override_out_time, m.Shift.clock_out) > start,
                func.coalesce(m.Shift.override_out_time, m.Shift.clock_out).is_(None)),
        )):
            begins, ends = wt.official_interval(shift)
            if begins is not None and (ends is not None or begins >= start - timedelta(days=1)):
                unlocated_by_employee.setdefault(shift.employee_id, []).append((begins, ends or end))

    rows: dict[int, PersonRow] = {}
    for employee_id, parts in per_employee.items():
        own_parts = [part for part in parts if part[0].legal_entity_id == run.legal_entity_id]
        issues = [i for _, _, part_issues in own_parts for i in part_issues]
        worked_parts = []
        for ctx, intervals, _ in own_parts:
            worked, _ = wt.count_hours(
                intervals, period_start=ctx.period_start, period_end=ctx.period_end,
                weeks=None, threshold_seconds=_THRESHOLD_SECONDS,
            )
            worked_parts.append((ctx, intervals, worked))
        active = [p for p in worked_parts if p[2] > 0]
        if not active and not issues:
            continue  # only a week-context Shift before the period: not in the run

        row = PersonRow(employee_id=employee_id, display_name=None, hours_issues=issues)
        row.punches = sorted(punches.get(employee_id, []), key=lambda v: v[0])
        row.hours_reasons.extend(i.detail for i in issues)
        display_parts = active or worked_parts[:1]
        # An earlier-only Shift in a different Location still consumes the week's threshold.
        involved = [part for part in worked_parts if part[1]] or display_parts
        row.location_names = sorted({ctx.location.name for ctx, _, _ in display_parts})
        location_hours = {ctx.location.id: (ctx.location.name, wt.hours(worked)) for ctx, _, worked in active}

        anchor = involved[0][0]
        weeks = anchor.windows.weeks
        zone = ZoneInfo(anchor.location.timezone)
        first_week = weeks[0][0].astimezone(zone).date() if weeks else first
        end_week = weeks[-1][1].astimezone(zone).date() if weeks else last + timedelta(days=1)
        groups = [
            group for group in groups_by_employee.get(employee_id, [])
            if group.effective_from < end_week
            and (group.effective_until is None or group.effective_until > first_week)
        ]
        compatible = len({ctx.key for ctx, _, _ in involved}) == 1
        if compatible:
            ctx = anchor
            intervals, overlapped = _merge([iv for _, part, _ in involved for iv in part])
            if overlapped:
                row.hours_reasons.append(
                    "Shifts at two Locations overlap in time: the overlapping time is counted once."
                )
            worked, overtime = wt.count_hours(
                intervals, period_start=ctx.period_start, period_end=ctx.period_end,
                weeks=ctx.windows.weeks if overlapped and not groups else None, threshold_seconds=_THRESHOLD_SECONDS,
            )
            row.worked_seconds = worked
            if ctx.windows.weeks is None:
                row.overtime_seconds = None
                row.hours_reasons.append(f"Overtime hours not available: {ctx.windows.unavailable_reason}")
            elif not groups:
                row.overtime_seconds = overtime
                if not hours_only:
                    for start, end in ctx.windows.weeks:
                        lower, upper = max(start, ctx.period_start), min(end, ctx.period_end)
                        seconds, extra = wt.count_hours(
                            intervals, period_start=lower, period_end=upper,
                            weeks=[(start, end)], threshold_seconds=_THRESHOLD_SECONDS,
                        )
                        total, ot = wt.hours(seconds), wt.hours(extra)
                        row.weekly_hours.append((lower.astimezone(zone).date(),
                                                 upper.astimezone(zone).date() - timedelta(days=1),
                                                 total - ot, ot, total))
                if not overlapped:
                    row.overtime_by_location = {}
                    site_intervals = sorted((start, end, site.location.id)
                                            for site, intervals, _ in involved for start, end in intervals)
                    for week_start, week_end in ctx.windows.weeks:
                        for location_id, seconds in _overtime_at_locations(
                            site_intervals, week_start=week_start, week_end=week_end,
                            period_start=ctx.period_start, period_end=ctx.period_end,
                        ).items():
                            row.overtime_by_location[location_id] = row.overtime_by_location.get(location_id, 0.0) + seconds
                    row.overtime_seconds = sum(row.overtime_by_location.values())
        else:
            row.worked_seconds = sum(worked for _, _, worked in involved)
            row.overtime_seconds = None
            row.hours_reasons.append(
                "Overtime hours not available: this person worked at Locations of this Legal Entity with "
                "different Business Date or Workweek settings, so one Workweek cannot be applied."
            )
        # The acquired Shift history starts too late at a Location this person
        # worked at: real hours of theirs may be missing.
        for ctx, _, _ in involved:
            if ctx.coverage.history_starts_after_period:
                row.hours_reasons.append(
                    f"Shift history starts after the beginning of the period ({ctx.location.name})."
                )
            elif ctx.windows.window_start < ctx.period_start and ctx.coverage.history_starts_late:
                row.hours_reasons.append(
                    f"Shift history starts after the beginning of the period's first Workweek "
                    f"({ctx.location.name}): overtime hours may be understated."
                )
        if groups:
            row.joint_employment = True
            group_entities = {member.legal_entity_id for group in groups for member in group.members}
            if group_entities & incomplete_entities or not compatible:
                row.overtime_seconds = None
                row.overtime_by_location = None
                row.hours_reasons.append("Joint overtime unavailable: a Legal Entity or Workweek is unresolved.")
            else:
                row.overtime_by_location = _joint_overtime(
                    row, legal_entity_id=run.legal_entity_id, anchor=anchor,
                    groups=groups, contexts=contexts,
                    by_location={ctx.location.id: intervals for ctx, intervals, _ in parts},
                    shift_issues={ctx.location.id: issues for ctx, _, issues in parts if issues},
                    unlocated_intervals=unlocated_by_employee.get(employee_id, []),
                )
                row.overtime_seconds = (sum(row.overtime_by_location.values())
                                        if row.overtime_by_location is not None else None)
            for ctx, intervals, _ in parts:
                if ctx.legal_entity_id == run.legal_entity_id:
                    continue
                eligible = [group for group in groups if any(
                    member.legal_entity_id == ctx.legal_entity_id for member in group.members
                )]
                for group in eligible:
                    start = max(first, group.effective_from)
                    end = min(last + timedelta(days=1), group.effective_until or date.max)
                    if start >= end:
                        continue
                    lower, upper = business_date_window_utc(ctx.location, start, end - timedelta(days=1))
                    seconds = sum(wt.overlap_seconds(s, e, lower, upper) for s, e in intervals)
                    if seconds > 0:
                        name, hours = location_hours.get(ctx.location.id, (ctx.location.name, Decimal("0")))
                        location_hours[ctx.location.id] = (name, hours + wt.hours(seconds))
        row.hours_by_location = sorted(location_hours.values())
        rows[employee_id] = row

    if hours_only:
        result.rows = list(rows.values())
        return result

    # --- Names --------------------------------------------------------------
    if rows:
        for employee in session.scalars(select(m.Employee).where(m.Employee.id.in_(list(rows)))).all():
            rows[employee.id].display_name = employee.display_name

    # --- Compensation data: wage, bonus, tips --------------------------------
    employee_ids = list(rows)
    if employee_ids:
        for term in effective_terms(session, run, compensation_basis=compensation_helpers.HOURLY,
                                    employee_ids=employee_ids):
            rows[term.employee_id].hourly_terms.append(term)
    # SALARIED: listed from the Compensation Term, with or without Shifts,
    # separately from the hourly logic. A person holding only SALARIED terms
    # is not an hourly row; Shift hours, if any, are informational.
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

    _resolve_tips(session, result, own_contexts, rows)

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
        if not result.tips_available:
            row.data_reasons.append(f"Tips not available: {result.tips_unavailable_reason}")

    result.rows = sorted(
        rows.values(),
        key=lambda r: ((r.display_name or "").split()[1:] or [""], r.display_name or "", r.employee_id),
    )
    return result


def _resolve_tips(
    session: Session, result: RunHours, contexts: list[_LocationContext], rows: dict[int, PersonRow],
) -> None:
    """FINAL Tips per Restaurant of this Legal Entity, through the Period
    Summary's own rule. Missing dates contribute zero and only inform the UI."""
    if not contexts:
        result.tips_unavailable_reason = "no configured Location of this Legal Entity to read them for."
        return
    payable: dict[int, int] = {}
    seen_restaurants: set[int] = set()
    for ctx in contexts:
        if ctx.restaurant_id in seen_restaurants:
            continue
        seen_restaurants.add(ctx.restaurant_id)
        stub = period_summary_service.PeriodSummary(
            location_id=ctx.location.id, location_name=ctx.location.name, restaurant_id=ctx.restaurant_id,
            first_business_date=result.first_business_date, last_business_date=result.last_business_date,
        )
        amounts = period_summary_service.resolve_finalized_tips(session, stub, ctx.location)
        result.tip_gaps.extend(stub.tip_gaps)
        result.hours_warnings.extend(f"{ctx.location.name}: {w}" for w in stub.hours_warnings)
        if stub.tips_status != period_summary_service.TIPS_AVAILABLE:
            result.tips_unavailable_reason = f"{ctx.location.name}: {stub.tips_unavailable_reason}"
            return
        for employee_id, amount in amounts.items():
            payable[employee_id] = payable.get(employee_id, 0) + amount
    result.tips_available = True
    for row in rows.values():
        row.tips = (Decimal(payable.get(row.employee_id, 0)) / 100).quantize(Decimal("0.01"))
