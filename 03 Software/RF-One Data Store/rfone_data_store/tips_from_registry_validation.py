"""Tips reads roles from Registry (TIPS_FROM_REGISTRY_001).

Pino's Mount Dora rule: 12% of the voluntary tip of the Server who owns the order, split
equally among the Bartenders on shift at settlement; one Bartender takes it all; with no
Bartender the Server keeps it. Here the roles exist ONLY in Registry (company membership +
role assignment), as at Mount Dora today. Synthetic data in a disposable database, rolled back.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal

from . import access_profiles as profiles
from . import models as m
from .tips import distribution_engine as engine
from .tips import distribution_rule_service as rule_svc


@dataclass
class ValidationResult:
    success: bool = True
    checks_passed: list[str] = field(default_factory=list)
    checks_failed: list[str] = field(default_factory=list)

    def check(self, description: str, condition: bool) -> None:
        (self.checks_passed if condition else self.checks_failed).append(description)
        self.success = self.success and bool(condition)


UTC = timezone.utc
T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _at(day: float, hour: float = 0) -> datetime:
    return T0 + timedelta(days=day, hours=hour)


def run_validation(session_factory) -> ValidationResult:
    result = ValidationResult()
    with session_factory() as session:
        try:
            _run(session, result)
        finally:
            session.rollback()
    return result


def _run(session, result):
    clover = m.SourceSystem(code="CLOVER", name="Clover", active=True)
    session.add(clover); session.flush()
    merchant = m.Merchant(source_system_id=clover.id, source_merchant_id="MDTEST", name="MD Test")
    session.add(merchant); session.flush()
    location = m.Location(merchant_id=merchant.id, source_system_id=clover.id, source_location_id="MDTEST",
                          name="MD Test", currency="USD", timezone="America/New_York",
                          operating_day_cutoff_time=time(2, 0))
    session.add(location); session.flush()
    entity, other_entity = m.LegalEntity(legal_name="MD Test LLC", status="ACTIVE"), \
        m.LegalEntity(legal_name="Other LLC", status="ACTIVE")
    session.add_all([entity, other_entity]); session.flush()
    restaurant = m.Restaurant(name="MD Test", default_currency="USD", legal_entity_id=entity.id)
    session.add(restaurant); session.flush()
    session.add(m.RestaurantLocation(restaurant_id=restaurant.id, location_id=location.id, is_primary=True))
    company = profiles.CompanyContext(name="MD Test LLC", kind="COMPANY", legal_entity_id=entity.id)
    other = profiles.CompanyContext(name="Other LLC", kind="COMPANY", legal_entity_id=other_entity.id)
    session.add_all([company, other]); session.flush()

    # Shared Registry roles (restaurant_id NULL), like live.
    area = m.OperationalArea(restaurant_id=None, name="Dining", code="DINING", active=True)
    server = m.RestaurantRole(restaurant_id=None, name="Server", code="SERVER", active=True)
    bartender = m.RestaurantRole(restaurant_id=None, name="Bartender", code="BARTENDER", active=True)
    host = m.RestaurantRole(restaurant_id=None, name="Host", code="HOST", active=True)
    session.add_all([area, server, bartender, host]); session.flush()

    def person(name):
        row = m.Employee(location_id=location.id, source_system_id=clover.id,
                         source_employee_id=f"E-{name}", display_name=name)
        session.add(row); session.flush()
        return row

    def registry_role(employee, role, start, end=None, company_row=company):
        member = profiles.CompanyMembership(employee_id=employee.id, company_id=company_row.id, valid_from=start)
        session.add(member); session.flush()
        session.add(profiles.RoleProfileAssignment(membership_id=member.id, role_id=role.id, area_id=area.id,
                                                   valid_from=start, valid_to=end))
        session.flush()

    def shift(employee, start, end):
        session.add(m.Shift(employee_id=employee.id, source_system_id=clover.id,
                            source_shift_id=f"S-{employee.id}-{start.isoformat()}", location_id=location.id,
                            clock_in=start, clock_out=end))

    owner = person("Server Owner")
    bar_a, bar_b = person("Bartender A"), person("Bartender B")
    outsider = person("Other Company Bartender")
    switcher = person("Host then Bartender")
    registry_role(owner, server, _at(-30))
    registry_role(bar_a, bartender, _at(-30))
    registry_role(bar_b, bartender, _at(-30))
    registry_role(outsider, bartender, _at(-30), company_row=other)
    # Legacy Tips row says Host; Registry says Bartender from day 5 on.
    session.add(m.EmployeeAssignment(employee_id=switcher.id, restaurant_id=restaurant.id, operational_area_id=area.id,
                                     restaurant_role_id=host.id, location_id=location.id, valid_from=_at(-30),
                                     valid_to=None, assignment_source="MANUAL"))
    registry_role(switcher, bartender, _at(5))

    # Day 1: A and B on shift. Day 2: only A. Day 3: nobody. Day 4: switcher (Registry
    # role not yet started). Day 6: switcher only (now a Registry Bartender).
    for d, people in ((1, (bar_a, bar_b, outsider)), (2, (bar_a, outsider)), (3, (outsider,)),
                      (4, (switcher,)), (6, (switcher,))):
        for p in people:
            shift(p, _at(d, 16), _at(d, 23))
        shift(owner, _at(d, 16), _at(d, 23))
    session.flush()

    rule = rule_svc.create_rule(
        session, restaurant_id=restaurant.id, recipient_role_id=bartender.id,
        calculation_base=m.CALC_BASE_VOLUNTARY_TIP, rate=Decimal("12.0000"), effective_from=_at(-1),
        source_semantics=m.TIP_SOURCE_SEMANTICS_ROLE, source_role_id=server.id)
    session.flush()

    def order(day, tip):
        o = m.Order(location_id=location.id, source_system_id=clover.id, source_order_id=f"O-{day}",
                    employee_id=owner.id, source_employee_id=owner.source_employee_id, created_at=_at(day, 19),
                    state="locked", payment_state="PAID", currency="USD", total=10000)
        session.add(o); session.flush()
        p = m.Payment(order_id=o.id, source_system_id=clover.id, source_payment_id=f"P-{day}",
                      employee_id=owner.id, source_employee_id=owner.source_employee_id, created_at=_at(day, 20),
                      amount=10000, result="SUCCESS", currency="USD")
        session.add(p); session.flush()
        session.add(m.PaymentTip(payment_id=p.id, amount=tip, source_present=True)); session.flush()
        return o

    orders = {d: order(d, 1000) for d in (1, 2, 3, 4, 6)}
    session.commit(); session.expire_all()

    calc = engine.calculate_tips(session, restaurant_id=restaurant.id, period_start=_at(0), period_end=_at(8))
    result.check("calculation runs with roles only in Registry", calc.blocked_reason is None)

    def paid(day):
        return {line.recipient_employee_id: line.allocated_amount_minor for line in calc.lines
                if line.order_id == orders[day].id and line.recipient_employee_id is not None}

    result.check("the order owner is recognized as Server from Registry (rule applies)",
                 any(line.order_id == orders[1].id for line in calc.lines))
    result.check("two Bartenders on shift split the 12% equally ($1.20 -> $0.60 each)",
                 paid(1) == {bar_a.id: 60, bar_b.id: 60})
    result.check("a Bartender of another company is never counted", outsider.id not in paid(1) and outsider.id not in paid(2))
    result.check("one Bartender on shift takes the full 12%", paid(2) == {bar_a.id: 120})
    no_one = [line for line in calc.lines if line.order_id == orders[3].id]
    result.check("no Bartender on shift: nothing is moved, the Server keeps it",
                 paid(3) == {} and all(line.no_eligible_recipient for line in no_one))
    result.check("before the Registry role starts, the older Tips role (Host) still applies", paid(4) == {})
    result.check("from the Registry start, Registry wins over the older Tips role", paid(6) == {switcher.id: 120})

    # Withdrawn in Registry: no longer a Bartender afterwards.
    row = session.query(profiles.RoleProfileAssignment).join(
        profiles.CompanyMembership, profiles.CompanyMembership.id == profiles.RoleProfileAssignment.membership_id
    ).filter(profiles.CompanyMembership.employee_id == bar_b.id).one()
    row.valid_to = _at(0, 12)
    session.commit(); session.expire_all()
    calc = engine.calculate_tips(session, restaurant_id=restaurant.id, period_start=_at(0), period_end=_at(8))
    result.check("a role withdrawn in Registry stops counting", paid(1) == {bar_a.id: 120})
