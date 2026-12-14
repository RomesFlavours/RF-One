"""Synthetic fixtures shared by the Compensation validation suites
(COMPENSATION_PER_LOCATION_001).

A Compensation run is now for ONE Location, and it is approved only when its
own hours prove it complete: every person with Shifts at the Location
calculated, saved Regular/Overtime Hours and Tips equal to the hours, FINAL
Tips available, the period ended, an expected pay date entered. These helpers
build exactly that, with explicit fixtures (never real data):

  * `ensure_site` — a configured Location (timezone, cutoff, Workweek,
    acquired Shift history) linked to the Legal Entity's Restaurant;
  * `add_worked_hours` — Shifts carrying that Location, in one Workweek;
  * `add_final_tips` — one FINAL Tips run covering the period exactly;
  * `ready_run` / `calculate_all` — the run, calculated from its own hours.

Test-only. Every caller runs inside a disposable database and rolls back."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as m
from .payroll_calculation import approval, engine
from .payroll_calculation import compensation_period as cp
from .payroll_calculation import workweek as ww

UTC = timezone.utc
NY = ZoneInfo("America/New_York")

# The period the legacy V1 suites already used (1-14 September 2026).
PERIOD_FIRST = date(2026, 9, 1)
PERIOD_LAST = date(2026, 9, 14)


@dataclass
class Site:
    location: m.Location
    restaurant: m.Restaurant
    legal_entity_id: int


def local(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY).astimezone(UTC)


def ensure_site(session: Session, legal_entity_id: int, *, name: str | None = None,
                workweek: bool = True) -> Site:
    """The Legal Entity's one configured Location, created when missing. An
    existing Restaurant of the Legal Entity without Location is reused and
    linked; a second Location is never created for the same Legal Entity
    here (one LLC, one Location, as in the Product Owner's decision)."""
    locations = engine.locations_of_legal_entity(session, legal_entity_id)
    if len(locations) == 1:
        location = locations[0]
        _le, restaurant_id = engine.legal_entity_for_location(session, location.id)
        return Site(location, session.get(m.Restaurant, restaurant_id), legal_entity_id)
    if locations:
        raise AssertionError("ensure_site: the Legal Entity already has more than one Location")

    label = name or f"LE{legal_entity_id}"
    restaurant = session.scalars(
        select(m.Restaurant).where(m.Restaurant.legal_entity_id == legal_entity_id).order_by(m.Restaurant.id)
    ).first()
    if restaurant is None:
        restaurant = m.Restaurant(name=f"{label} Restaurant", legal_entity_id=legal_entity_id)
        session.add(restaurant)
        session.flush()
    merchant = m.Merchant(name=f"{label} Merchant")
    session.add(merchant)
    session.flush()
    location = m.Location(
        merchant_id=merchant.id, name=f"{label} Location",
        timezone="America/New_York", operating_day_cutoff_time=time(4, 0),
    )
    session.add(location)
    session.flush()
    session.add(m.RestaurantLocation(restaurant_id=restaurant.id, location_id=location.id, is_primary=True))
    if workweek:
        ww.set_workweek_start(
            session, restaurant_id=restaurant.id, start_weekday=0,
            effective_from=datetime(2000, 1, 1, tzinfo=UTC),
        )
    # Acquired Shift history at this Location well before and after the period.
    anchor = m.Employee(location_id=location.id, display_name=f"{label} History Anchor")
    session.add(anchor)
    session.flush()
    for day in (date(2026, 8, 3), date(2026, 12, 1)):
        start = local(day, 10)
        session.add(m.Shift(employee_id=anchor.id, location_id=location.id, clock_in=start,
                            clock_out=start + timedelta(hours=1)))
    session.flush()
    return Site(location, restaurant, legal_entity_id)


def add_worked_hours(session: Session, site: Site, employee_id: int, hours: Decimal,
                     *, first_day: date = PERIOD_FIRST, start_hour: int = 10,
                     max_daily: Decimal = Decimal("10")) -> None:
    """Shifts at the site's Location totalling `hours`, one per day from
    `first_day`, at most `max_daily` each."""
    remaining = Decimal(hours)
    day = first_day
    while remaining > 0:
        piece = min(remaining, max_daily)
        start = local(day, start_hour)
        session.add(m.Shift(employee_id=employee_id, location_id=site.location.id, clock_in=start,
                            clock_out=start + timedelta(seconds=float(piece) * 3600)))
        remaining -= piece
        day += timedelta(days=1)
    session.flush()


def add_final_tips(session: Session, site: Site, payable: dict[int, Decimal], *,
                   first: date = PERIOD_FIRST, last: date = PERIOD_LAST) -> m.TipDistributionCalculationRun:
    """One FINAL Tips run of the site's Restaurant covering exactly the
    period; reused (entitlements added) when it already exists."""
    run = session.scalars(select(m.TipDistributionCalculationRun).where(
        m.TipDistributionCalculationRun.restaurant_id == site.restaurant.id,
        m.TipDistributionCalculationRun.state == m.TIPS_RUN_STATE_FINAL,
        m.TipDistributionCalculationRun.first_business_date == first,
        m.TipDistributionCalculationRun.last_business_date == last,
    )).first()
    if run is None:
        run = m.TipDistributionCalculationRun(
            restaurant_id=site.restaurant.id, period_start=local(first, 4),
            period_end=local(last + timedelta(days=1), 4), status="COMPLETE", state=m.TIPS_RUN_STATE_FINAL,
            first_business_date=first, last_business_date=last, timezone_name="America/New_York",
            operating_day_cutoff_time=time(4, 0), control_difference_minor=0, finalized_at=datetime.now(UTC),
        )
        session.add(run)
        session.flush()
    for employee_id, amount in payable.items():
        minor = int((Decimal(amount) * 100).quantize(Decimal("1")))
        session.add(m.TipEntitlement(
            calculation_run_id=run.id, restaurant_id=site.restaurant.id, employee_id=employee_id,
            gross_amount_minor=minor, outbound_amount_minor=0, inbound_amount_minor=0,
            payable_amount_minor=minor,
        ))
    session.flush()
    return run


def ready_run(
    session: Session, *, legal_entity_id: int, entries: list[tuple[int, Decimal, Decimal]],
    first: date = PERIOD_FIRST, last: date = PERIOD_LAST, expected_pay_date: date | None = None,
) -> m.CompensationPreparationRun:
    """An OPEN run of the Legal Entity's Location, with Shifts and FINAL
    Tips for each (employee_id, hours, tips) entry — not yet calculated."""
    site = ensure_site(session, legal_entity_id)
    for employee_id, hours, _tips in entries:
        add_worked_hours(session, site, employee_id, hours, first_day=first)
    add_final_tips(session, site, {employee_id: tips for employee_id, _h, tips in entries}, first=first, last=last)
    return engine.create_calculation_run(
        session, location_id=site.location.id,
        period_start=datetime(first.year, first.month, first.day, tzinfo=UTC),
        period_end=datetime(last.year, last.month, last.day, tzinfo=UTC),
        expected_pay_date=expected_pay_date or last + timedelta(days=4),
    )


def calculate_all(session: Session, run: m.CompensationPreparationRun, *,
                  tip_credit_makeup: dict[int, Decimal] | None = None) -> m.CompensationPreparationRun:
    """Every person of the run calculated from the hours; status CALCULATED."""
    hours = cp.build_run_hours(session, run)
    for row in hours.rows:
        cp.calculate_from_hours(
            session, run, employee_id=row.employee_id, run_hours=hours,
            tip_credit_makeup_amount=(tip_credit_makeup or {}).get(row.employee_id),
        )
    run.status = approval.STATUS_CALCULATED
    session.flush()
    return run


def calculated_run(session: Session, *, legal_entity_id: int,
                   entries: list[tuple[int, Decimal, Decimal]], **kwargs) -> m.CompensationPreparationRun:
    return calculate_all(session, ready_run(session, legal_entity_id=legal_entity_id, entries=entries, **kwargs))
