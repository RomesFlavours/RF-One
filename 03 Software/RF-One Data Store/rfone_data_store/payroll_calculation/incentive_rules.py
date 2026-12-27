"""Version-effective incentive pools and individually named participation rules.
The computation is a read-only payroll preview; no recognized/payable earnings are created.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import (Column, Integer, Date, DateTime, Numeric, ForeignKey, String,
                        Boolean, UniqueConstraint, select, or_, func)
from .. import models as m
from . import management_bonus as old

TYPES = {'POOL_WEIGHT':'Pool participation', 'NET_SALES_PERCENT':'Percentage of net sales', 'FIXED':'Fixed amount per payroll period'}

class IncentivePool(m.Base):
    __tablename__='incentive_pools'
    id=Column(Integer,primary_key=True)
    title=Column(String(180),nullable=False)
    location_id=Column(ForeignKey('locations.id'),nullable=False,index=True)
    percentage=Column(Numeric(9,4),nullable=False)
    valid_from=Column(Date,nullable=False)
    valid_to=Column(Date)
    enabled=Column(Boolean,nullable=False,default=True)
    legacy_id=Column(Integer,unique=True)
    updated_by=Column(ForeignKey('rfone_accounts.id'),nullable=False)
    updated_at=Column(DateTime(timezone=True),nullable=False,server_default=func.now())

class IncentiveRule(m.Base):
    __tablename__='incentive_rules'
    __table_args__=(UniqueConstraint('legacy_id','employee_id',name='uq_incentive_rule_legacy_person'),)
    id=Column(Integer,primary_key=True)
    title=Column(String(180),nullable=False)
    employee_id=Column(ForeignKey('employees.id'),nullable=False,index=True)
    location_id=Column(ForeignKey('locations.id'),nullable=False,index=True)
    pool_id=Column(ForeignKey('incentive_pools.id'),index=True)
    kind=Column(String(32),nullable=False)
    value=Column(Numeric(16,4),nullable=False)
    valid_from=Column(Date,nullable=False)
    valid_to=Column(Date)
    enabled=Column(Boolean,nullable=False,default=True)
    legacy_id=Column(Integer)
    updated_by=Column(ForeignKey('rfone_accounts.id'),nullable=False)
    updated_at=Column(DateTime(timezone=True),nullable=False,server_default=func.now())

def status(row, day):
    if not row.enabled: return 'Disabled'
    if row.valid_from>day: return 'Scheduled'
    if row.valid_to and row.valid_to<day: return 'Expired'
    return 'Active'

def valid_dates(first,last):
    if not first or (last and last<first): raise ValueError('Enter a valid effective date range.')

def title(value):
    value=(value or '').strip()
    if not value or len(value)>180: raise ValueError('Enter a rule name (up to 180 characters).')
    return value

def location_lock(db,location_id):
    # Serialize overlapping-rule edits per location, including concurrent inserts.
    location=db.scalar(select(m.Location).where(m.Location.id==location_id).with_for_update())
    if not location or location_id not in {loc.id for _,loc in old.sites(db)}:
        raise ValueError('Select an active location.')
    return location

def overlaps(cls,first,last):
    return [cls.valid_from <= (last or date.max),or_(cls.valid_to.is_(None),cls.valid_to>=first)]

def contains(row,first,last):
    return row.valid_from<=first and (row.valid_to is None or (last is not None and last<=row.valid_to))

def save_pool(db,*,row_id=None,name,location_id,percentage,first,last,enabled,actor):
    name=title(name); valid_dates(first,last); location_lock(db,location_id)
    rate=old.decimal(percentage,maximum=100,label='Pool percentage')
    row=db.get(IncentivePool,row_id,with_for_update=True) if row_id else None
    if row_id and not row: raise ValueError('Pool no longer exists.')
    if row and row.location_id!=location_id: raise ValueError('A saved pool cannot change location.')
    if enabled:
        query=select(IncentivePool.id).where(IncentivePool.location_id==location_id,
              func.lower(IncentivePool.title)==name.lower(),IncentivePool.enabled.is_(True),
              *overlaps(IncentivePool,first,last))
        if row_id: query=query.where(IncentivePool.id!=row_id)
        if db.scalar(query.limit(1)): raise ValueError('An enabled version of this pool already overlaps these dates.')
    if row:
        linked=db.scalars(select(IncentiveRule).where(IncentiveRule.pool_id==row.id)).all()
        if any(r.valid_from<first or (last and (r.valid_to is None or r.valid_to>last)) for r in linked):
            raise ValueError('Adjust the linked rule dates before shortening this pool.')
    else:
        row=IncentivePool(location_id=location_id);db.add(row)
    row.title=name;row.percentage=rate;row.valid_from=first;row.valid_to=last
    row.enabled=enabled;row.updated_by=actor;row.updated_at=datetime.now(timezone.utc)
    db.flush();return row

def save_rule(db,*,row_id=None,name,employee_id,location_id,pool_id,kind,value,first,last,enabled,actor):
    name=title(name);valid_dates(first,last);location_lock(db,location_id)
    if kind not in TYPES: raise ValueError('Choose an available incentive type.')
    row=db.get(IncentiveRule,row_id,with_for_update=True) if row_id else None
    if row_id and not row: raise ValueError('Rule no longer exists.')
    if row and row.location_id!=location_id: raise ValueError('A saved rule cannot change location.')
    if employee_id not in {p.id for p in old.managers(db,None,first)}:
        raise ValueError('Select a manager with an effective role in Registry on the rule start date.')
    amount=old.decimal(value,maximum=100 if kind=='NET_SALES_PERCENT' else 100000 if kind=='POOL_WEIGHT' else 1000000,label=TYPES[kind])
    if amount<=0: raise ValueError('Enter a positive value, or disable the rule.')
    if kind=='POOL_WEIGHT':
        pool=db.get(IncentivePool,pool_id) if pool_id else None
        if not pool or pool.location_id!=location_id or not contains(pool,first,last):
            raise ValueError('Select a pool at this location whose dates cover the rule.')
        same=IncentiveRule.pool_id==pool.id
    else:
        pool_id=None
        same=(func.lower(IncentiveRule.title)==name.lower())
    if enabled:
        query=select(IncentiveRule.id).where(IncentiveRule.employee_id==employee_id,
              IncentiveRule.location_id==location_id,IncentiveRule.kind==kind,IncentiveRule.enabled.is_(True),
              same,*overlaps(IncentiveRule,first,last))
        if row_id: query=query.where(IncentiveRule.id!=row_id)
        if db.scalar(query.limit(1)): raise ValueError('An enabled rule already overlaps this manager, incentive and period.')
    if not row: row=IncentiveRule(location_id=location_id);db.add(row)
    row.title=name;row.employee_id=employee_id;row.pool_id=pool_id;row.kind=kind;row.value=amount
    row.valid_from=first;row.valid_to=last;row.enabled=enabled;row.updated_by=actor;row.updated_at=datetime.now(timezone.utc)
    db.flush();return row

def migrate_legacy(db):
    """Preserve every dated legacy configuration, including historic zero rates.
    Legacy identifiers make repeat migration safe; the old rows are not modified.
    """
    rows=db.scalars(select(old.ManagementBonusRule).order_by(old.ManagementBonusRule.location_id,old.ManagementBonusRule.effective_on)).all()
    count=0
    for i,source in enumerate(rows):
        if db.scalar(select(IncentivePool.id).where(IncentivePool.legacy_id==source.id)): continue
        end=rows[i+1].effective_on-timedelta(days=1) if i+1<len(rows) and rows[i+1].location_id==source.location_id else None
        pool=IncentivePool(title='Management Bonus',location_id=source.location_id,percentage=source.percentage,
                 valid_from=source.effective_on,valid_to=end,enabled=True,legacy_id=source.id,
                 updated_by=source.updated_by,updated_at=source.updated_at)
        db.add(pool);db.flush()
        for employee,weight in source.weights.items():
            if Decimal(weight)<=0:continue
            db.add(IncentiveRule(title='Management Bonus participation',employee_id=int(employee),
                   location_id=source.location_id,pool_id=pool.id,kind='POOL_WEIGHT',value=Decimal(weight),
                   valid_from=source.effective_on,valid_to=end,enabled=True,legacy_id=source.id,
                   updated_by=source.updated_by,updated_at=source.updated_at))
        count+=1
    db.flush();return count

def amounts(net_cents,pools,rules):
    result=[]; funds=[]
    for pool in pools:
        fund=old.pool_amount(net_cents,pool.percentage)
        members=[r for r in rules if r.kind=='POOL_WEIGHT' and r.pool_id==pool.id]
        weights={str(r.employee_id):r.value for r in members}
        if len(weights)!=len(members): raise ValueError('Overlapping pool participation rules.')
        if fund and not weights: raise ValueError(f'Pool "{pool.title}" has no eligible manager weights.')
        shares=old.allocate(fund,weights)
        funds.append(dict(name=pool.title,cents=fund,percentage=pool.percentage))
        for r in members: result.append(dict(rule=r.title,employee_id=r.employee_id,pool=pool.title,cents=shares[r.employee_id]))
    for r in rules:
        if r.kind=='POOL_WEIGHT':continue
        if r.kind=='NET_SALES_PERCENT': cents=old.pool_amount(net_cents,r.value)
        elif r.kind=='FIXED': cents=int((Decimal(r.value)*100).quantize(Decimal(1),rounding=ROUND_HALF_UP))
        else:raise ValueError('Unsupported incentive type.')
        result.append(dict(rule=r.title,employee_id=r.employee_id,pool=None,cents=cents))
    return funds,result

def preview(db,location,first,last):
    valid_dates(first,last)
    pools=db.scalars(select(IncentivePool).where(IncentivePool.location_id==location.id,IncentivePool.enabled.is_(True),*overlaps(IncentivePool,first,last))).all()
    rules=db.scalars(select(IncentiveRule).where(IncentiveRule.location_id==location.id,IncentiveRule.enabled.is_(True),*overlaps(IncentiveRule,first,last))).all()
    pool_ids={p.id for p in pools}
    rules=[r for r in rules if r.kind!='POOL_WEIGHT' or r.pool_id in pool_ids]
    if not pools and not rules:raise ValueError('No active incentives for this location and payroll period.')
    if any(not contains(r,first,last) for r in [*pools,*rules]):
        raise ValueError('A rule or pool changes during this payroll period. Align effective dates with the payroll period before calculating.')
    people={p.id:p.display_name for p in old.managers(db,None,first)}
    if any(r.employee_id not in people for r in rules):
        raise ValueError('An active rule references a manager who is not eligible in Registry for this period.')
    sales=old.sales_for_period(db,location,first,last)
    funds,rows=amounts(sales['net_cents'],pools,rules)
    return dict(**sales,funds=funds,rows=[dict(**r,name=people[r['employee_id']]) for r in rows],total=sum(r['cents'] for r in rows))
