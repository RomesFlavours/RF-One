"""Management bonus: versioned location rules, actual Sales facts and exact cent allocation.
No payroll or external writes. Approval/handoff is deliberately separate from preview.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, ROUND_DOWN
from sqlalchemy import Column, Integer, Date, DateTime, Numeric, JSON, ForeignKey, String, UniqueConstraint, select, func, or_, exists
from .. import models as m, employee_directory as directory
from ..access_profiles import CompanyContext, CompanyMembership, RoleProfileAssignment
from ..business_date import derive_business_date
from ..tips.distribution_engine import business_date_window_utc
from ..technical.connectors.clover.freshness import _is_range_covered

class ManagementBonusRule(m.Base):
    __tablename__ = 'management_bonus_rules'
    __table_args__ = (UniqueConstraint('location_id','effective_on',name='uq_management_bonus_rule_date'),)
    id = Column(Integer, primary_key=True)
    location_id = Column(ForeignKey('locations.id'), nullable=False)
    effective_on = Column(Date, nullable=False)
    percentage = Column(Numeric(9,4), nullable=False)
    weights = Column(JSON, nullable=False)
    updated_by = Column(ForeignKey('rfone_accounts.id'), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

def decimal(value, *, maximum, label):
    try:
        x = Decimal(str(value))
        if not x.is_finite() or x < 0 or x > maximum or x != x.quantize(Decimal('0.0001')):
            raise ValueError()
        return x
    except (InvalidOperation, ValueError):
        raise ValueError(f'{label}: enter a non-negative number with up to four decimals (maximum {maximum}).')

def sites(db):
    return db.execute(select(m.Restaurant.legal_entity_id, m.Location).select_from(m.Restaurant)
        .join(m.RestaurantLocation, m.RestaurantLocation.restaurant_id == m.Restaurant.id)
        .join(m.Location, m.Location.id == m.RestaurantLocation.location_id)
        .where(m.Restaurant.legal_entity_id.is_not(None), m.RestaurantLocation.valid_to.is_(None),
               m.Location.active.is_(True))
        .order_by(m.Location.name)).unique().all()

def managers(db, entity_id, as_of):
    # A manager can participate in any site fund by explicitly assigning a weight.
    # This never creates a company membership or changes the employing legal entity.
    # Identity and effective Management roles come only from Registry, never Clover.
    at = datetime.combine(as_of, datetime.min.time(), tzinfo=timezone.utc)
    ids = select(CompanyMembership.employee_id).join(CompanyContext, CompanyContext.id == CompanyMembership.company_id
        ).join(RoleProfileAssignment, RoleProfileAssignment.membership_id == CompanyMembership.id
        ).join(m.OperationalArea, m.OperationalArea.id == RoleProfileAssignment.area_id
        ).join(m.RestaurantRole, m.RestaurantRole.id == RoleProfileAssignment.role_id
        ).where(CompanyContext.active.is_(True),
                CompanyMembership.valid_from <= at, or_(CompanyMembership.valid_to.is_(None), CompanyMembership.valid_to > at),
                RoleProfileAssignment.valid_from <= at, or_(RoleProfileAssignment.valid_to.is_(None), RoleProfileAssignment.valid_to > at),
                or_(func.lower(m.OperationalArea.name) == 'management',
                    func.lower(m.OperationalArea.code) == 'management',
                    func.lower(m.RestaurantRole.name).like('%manager%')))
    return list(db.scalars(directory.canonical_employees().where(m.Employee.id.in_(ids))
                           .order_by(m.Employee.display_name, m.Employee.id)))

def rule_for(db, location_id, day):
    return db.scalar(select(ManagementBonusRule).where(ManagementBonusRule.location_id == location_id,
                   ManagementBonusRule.effective_on <= day).order_by(ManagementBonusRule.effective_on.desc()).limit(1))

def save_rule(db, *, location_id, entity_id, effective, percentage, weights, actor):
    rate = decimal(percentage, maximum=100, label='Bonus percentage')
    allowed = {str(p.id) for p in managers(db, entity_id, effective)}
    normalized = {}
    for key, value in weights.items():
        if str(key) not in allowed:
            raise ValueError('Participants must have an effective Management role in Registry on this date.')
        if value is None or str(value).strip() == '':
            continue
        weight = decimal(value, maximum=100000, label='Participation weight')
        if weight:
            normalized[str(key)] = str(weight)
    if rate > 0 and not normalized:
        raise ValueError('Enter at least one positive weight for a non-zero bonus percentage.')
    row = db.scalar(select(ManagementBonusRule).where(ManagementBonusRule.location_id == location_id,
                    ManagementBonusRule.effective_on == effective).with_for_update())
    if row is None:
        row = ManagementBonusRule(location_id=location_id, effective_on=effective)
        db.add(row)
    row.percentage, row.weights, row.updated_by = rate, normalized, actor
    row.updated_at = datetime.now(timezone.utc)
    db.flush()
    return row

def allocate(pool_cents, weights):
    """Largest remainder: total shares equal the pool exactly, even for odd cents."""
    positive = {int(i): Decimal(w) for i,w in weights.items() if Decimal(w)>0}
    if not positive:
        if pool_cents:
            raise ValueError('No manager has a positive participation weight.')
        return {}
    total = sum(positive.values())
    raw = {i: Decimal(pool_cents)*w/total for i,w in positive.items()}
    amounts = {i:int(x.to_integral_value(rounding=ROUND_DOWN)) for i,x in raw.items()}
    remaining = pool_cents - sum(amounts.values())
    for i in sorted(raw, key=lambda i: (-(raw[i]-amounts[i]), i))[:remaining]:
        amounts[i] += 1
    return amounts

def pool_amount(net_cents, percentage):
    return int((Decimal(max(0,net_cents))*Decimal(percentage)/100).quantize(Decimal(1),rounding=ROUND_HALF_UP))

def sales_for_period(db, location, first, last):
    """Use settled Clover order totals, excluding tax and service-charge fees.
    Refunds are assigned to their own operating date, not the original order date.
    Only return usable amounts with explicit coverage/evidence.
    """
    if not location.timezone or location.operating_day_cutoff_time is None or not location.source_system_id:
        raise ValueError('Location is missing its Clover operating-day configuration.')
    start,end = business_date_window_utc(location,first,last)
    if end > datetime.now(timezone.utc):
        raise ValueError('Payroll period is not closed yet.')
    if not _is_range_covered(db,location_id=location.id,source_system_id=location.source_system_id,
                             period_start=start,period_end=end):
        raise ValueError('Clover download coverage is incomplete for these business dates.')
    O,P,F,R = m.Order,m.Payment,m.OrderFee,m.Refund
    settled = exists(select(P.id).where(P.order_id==O.id,P.result=='SUCCESS'))
    orders = db.execute(select(O.id,O.total,O.tax_total,O.currency,
            select(func.coalesce(func.sum(F.amount),0)).where(F.order_id==O.id).scalar_subquery())
        .where(O.location_id==location.id,O.source_system_id==location.source_system_id,
               O.business_date.between(first,last),O.test_mode.is_not(True),settled)).all()
    if any(total is None or tax is None or currency not in (None,'USD') for _,total,tax,currency,_ in orders):
        raise ValueError('Some settled Clover orders have missing totals, tax or incompatible currency.')
    gross = sum(total-tax-fee for _,total,tax,_,fee in orders)
    # Missing canonical operating dates cannot be silently counted as zero.
    unresolved = db.scalar(select(func.count()).select_from(O).where(O.location_id==location.id,
             O.source_system_id==location.source_system_id,O.business_date.is_(None),O.test_mode.is_not(True),
             exists(select(P.id).where(P.order_id==O.id,P.result=='SUCCESS',P.created_at>=start,P.created_at<end))))
    if unresolved:
        raise ValueError('Some settled Clover orders have no canonical Business Date.')
    order_ref = func.coalesce(R.order_id, P.order_id)
    refunds = db.execute(select(R.amount,R.tax_amount,R.tip_amount,R.status,R.voided)
        .select_from(R).outerjoin(P,P.id==R.payment_id).join(O,O.id==order_ref)
        .where(O.location_id==location.id,R.source_system_id==location.source_system_id,
               O.test_mode.is_not(True),R.created_at>=start,R.created_at<end,R.voided.is_not(True))).all()
    refund_total=0
    for amount,tax,tip,status,voided in refunds:
        if (status or '').upper() in ('FAILED','VOIDED','CANCELED','CANCELLED'):
            continue
        if (status or '').upper() not in ('SUCCESS','SUCCEEDED','COMPLETED','') or tax is None:
            raise ValueError('Review refund status/tax evidence before calculating the bonus.')
        refund_total += abs(amount)-abs(tax)-abs(tip or 0)
    return {'net_cents':gross-refund_total,'sales_cents':gross,'refund_cents':refund_total,'orders':len(orders)}

def calculate(db, *, entity_id, location, first, last):
    if first>last:
        raise ValueError('Choose a valid payroll period.')
    rule = rule_for(db,location.id,first)
    if not rule:
        raise ValueError('No bonus rule has been configured for the start of this payroll period.')
    if db.scalar(select(ManagementBonusRule.id).where(ManagementBonusRule.location_id==location.id,
                  ManagementBonusRule.effective_on>first,ManagementBonusRule.effective_on<=last).limit(1)):
        raise ValueError('A bonus rule changes within this period. Align the rule with the payroll period start.')
    people = {str(p.id):p for p in managers(db,entity_id,first)}
    if set(rule.weights)-set(people):
        raise ValueError('A configured participant no longer matches Registry at the start of this period.')
    source = sales_for_period(db,location,first,last)
    pool = pool_amount(source['net_cents'], rule.percentage)
    shares=allocate(pool,rule.weights)
    return dict(**source,pool_cents=pool,percentage=rule.percentage,effective=rule.effective_on,
                rows=[dict(name=people[str(i)].display_name, id=i, weight=rule.weights[str(i)],cents=amount)
                      for i,amount in shares.items()])
