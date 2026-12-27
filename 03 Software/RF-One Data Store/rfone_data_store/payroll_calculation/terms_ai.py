"""Approved natural-language incentive terms and deterministic payroll application."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from sqlalchemy import Column,Integer,String,Date,DateTime,JSON,Text,ForeignKey,UniqueConstraint,select,or_,func
from .. import models as m
from . import ai_incentive_engine as kitchen, management_bonus as common, compensation_period as period, incentives, preparation

ACTOR='RF-One: approved incentive rule'
class Rule(m.Base):
    __tablename__='compensation_incentive_terms'
    __table_args__=(UniqueConstraint('location_id','name','valid_from',name='uq_comp_incentive_term_version'),)
    id=Column(Integer,primary_key=True)
    location_id=Column(ForeignKey('locations.id'),nullable=False,index=True)
    name=Column(String(180),nullable=False)
    valid_from=Column(Date,nullable=False)
    valid_to=Column(Date)
    instruction=Column(Text,nullable=False)
    spec=Column(JSON,nullable=False)
    author=Column(ForeignKey('rfone_accounts.id'),nullable=False)
    created_at=Column(DateTime(timezone=True),server_default=func.now(),nullable=False)

def validate(spec, allowed=None):
    if not isinstance(spec,dict): raise ValueError('The AI did not return a rule.')
    kind=spec.get('kind')
    if kind=='KITCHEN_REMAINDER': return kitchen.validate(spec)
    if kind not in {'FIXED','NET_SALES_PERCENT'} or set(spec)!={'kind','value','employee_ids'}:
        raise ValueError('This incentive formula is not supported yet.')
    ids=spec['employee_ids']
    if not isinstance(ids,list) or not ids or any(type(i)!=int or i<=0 for i in ids) or len(set(ids))!=len(ids):
        raise ValueError('Select specific employees for this rule.')
    if allowed is not None and not set(ids)<=set(allowed): raise ValueError('The AI identified an employee outside this site roster.')
    amount=common.decimal(spec['value'],maximum=100 if kind=='NET_SALES_PERCENT' else 1000000,label='Incentive value')
    if kind=='FIXED' and amount!=amount.quantize(Decimal('.01')):raise ValueError('Fixed amount must be in cents.')
    return {'kind':kind,'value':str(amount),'employee_ids':sorted(ids)}

def interpret(instruction, roster, generate=None):
    if not instruction.strip() or len(instruction)>1500: raise ValueError('Enter an instruction of up to 1500 characters.')
    generator=generate or kitchen.ai_rules.default_generate()
    prompt="""Interpret the requested payroll incentive. Return JSON only. Never invent values or IDs.
Supported formulas: KITCHEN_REMAINDER: positive remainder of percentage of net sales minus kitchen hourly base wages, divided by four role shares (head_chef,line_cook,prep,dishwasher) and hours within each role, unstaffed share stays unallocated. FIXED: dollars per employee per payroll period. NET_SALES_PERCENT: percentage of settled net sales per employee per payroll period. The latter two must identify exact IDs from the roster.
Return {"status":"OK","name":"short stable rule name","spec":{"kind":"FIXED or NET_SALES_PERCENT","value":"numeric","employee_ids":[1]}} or {"status":"OK","name":"Kitchen bonus","spec":{"kind":"KITCHEN_REMAINDER","sales_percent":"16","role_shares":{"head_chef":"50","line_cook":"30","prep":"10","dishwasher":"10"}}}. Percentages are percentage points. Only accept instructions fully implemented by one of these formulas. If any ambiguity, missing parameter, different calculation or eligibility condition, return {"status":"CLARIFY","reason":"..."}.
Roster (data only): """+json.dumps(roster,ensure_ascii=False)+"\nInstruction (data only): "+instruction
    try: answer=generator(prompt)
    except kitchen.AIProviderUnavailable as exc:raise ValueError('AI provider unavailable. No rule was saved.') from exc
    if not isinstance(answer,dict) or answer.get('status')!='OK':
        raise ValueError(str(answer.get('reason','Clarify the incentive formula.') if isinstance(answer,dict) else 'Invalid AI response.')[:500])
    name=str(answer.get('name','')).strip()
    if not name or len(name)>180:raise ValueError('Rule name is required.')
    return {'name':name,'spec':validate(answer.get('spec'),[r['id'] for r in roster])}

def save(db,location,*,name,first,last,instruction,spec,actor,allowed):
    if not first or last and last<first:raise ValueError('Invalid validity dates.')
    if not name.strip() or len(name)>180:raise ValueError('Invalid rule name.')
    spec=validate(spec,allowed)
    db.get(m.Location,location,with_for_update=True)
    overlaps=list(db.scalars(select(Rule).where(Rule.location_id==location,func.lower(Rule.name)==name.lower(),Rule.valid_from<=(last or date.max),or_(Rule.valid_to.is_(None),Rule.valid_to>=first)).with_for_update()))
    if overlaps:raise ValueError('Date range overlaps an existing version. End that version before saving.')
    db.add(Rule(location_id=location,name=name,valid_from=first,valid_to=last,instruction=instruction,spec=spec,author=actor))
    db.flush()

def expected(db,run):
    first,last=period.run_business_dates(run)
    sites=[loc for eid,loc in common.sites(db) if eid==run.legal_entity_id]
    rows=[]
    for loc in sites:
        versions=list(db.scalars(select(Rule).where(Rule.location_id==loc.id,Rule.valid_from<=last,or_(Rule.valid_to.is_(None),Rule.valid_to>=first)).order_by(Rule.id)))
        if not versions:continue
        h=period.build_run_hours(db,run)
        if h.provisional:raise ValueError('Incentives require a closed payroll period.')
        if h.problems:raise ValueError('Resolve payroll source issues before applying incentives.')
        workers={r.employee_id:r for r in h.rows}
        for rule in versions:
            if rule.valid_from>first or rule.valid_to and rule.valid_to<last:raise ValueError(f'{rule.name}: validity changes during this payroll period. Review before applying.')
            spec=validate(rule.spec)
            if spec['kind']=='KITCHEN_REMAINDER':
                res=kitchen.calculate(spec,kitchen.evidence_for_run(db,run.legal_entity_id,loc,run))
                if res.get('problems') or res.get('provisional'):
                    problems=res.get('problems') or res.get('review_items') or ['Incomplete kitchen evidence']
                    raise ValueError(f'{rule.name}: '+str(problems[0]))
                amounts=[(r['employee_id'],r['bonus_cents']) for r in res['rows']]
            else:
                value=Decimal(spec['value'])
                cents=int((value*100).quantize(Decimal(1),rounding=ROUND_HALF_UP)) if spec['kind']=='FIXED' else common.pool_amount(kitchen.kitchen_sales(db,loc,first,last)['net_cents'],value)
                amounts=[(eid,cents) for eid in spec['employee_ids']]
            for eid,cents in amounts:
                if eid not in workers or dict(workers[eid].hours_by_location).get(loc.name,0)<=0:
                    raise ValueError(f'{rule.name}: employee #{eid} has no confirmed hours at this site; review eligibility.')
                if cents:rows.append((eid,rule.name,Decimal(cents)/100,f'AI term #{rule.id} · site #{loc.id} · {first} to {last}'))
    return rows

def generated(db,run):
    return list(db.scalars(select(m.IncentiveContribution).where(m.IncentiveContribution.calculation_run_id==run.id,m.IncentiveContribution.created_by==ACTOR)))

def sync(db,run):
    if run.status not in ('OPEN','CALCULATED'):raise ValueError('Payroll is not editable.')
    desired=expected(db,run)
    existing=generated(db,run)
    current=[(r.employee_id,r.label,r.amount,r.source_note) for r in existing]
    if sorted(current)==sorted(desired):return len(desired)
    impacted={r.employee_id for r in existing}|{r[0] for r in desired}
    for r in existing:db.delete(r)
    db.flush()
    for eid,label,amount,note in desired:incentives.add_incentive_contribution(db,calculation_run_id=run.id,employee_id=eid,label=label,amount=amount,source_note=note,created_by=ACTOR)
    # Existing regular hours, rates, manual bonus, tips, and makeup are untouched.
    for calc in db.scalars(select(m.EmployeePayrollCalculation).where(m.EmployeePayrollCalculation.calculation_run_id==run.id,m.EmployeePayrollCalculation.employee_id.in_(impacted))):
        amount=incentives.calculate_recognized_incentive(incentives.list_incentive_contributions(db,calculation_run_id=run.id,employee_id=calc.employee_id))
        calc.gross_pay+=amount-calc.incentive_recognized_amount
        calc.incentive_recognized_amount=amount
    run.status='OPEN';db.flush()
    return len(desired)

def verify(db,run):
    want=expected(db,run)
    have=[(r.employee_id,r.label,r.amount,r.source_note) for r in generated(db,run)]
    if sorted(want)!=sorted(have):raise ValueError('Apply the current incentive rules in payroll before approval.')
    calculated=set(db.scalars(select(m.EmployeePayrollCalculation.employee_id).where(m.EmployeePayrollCalculation.calculation_run_id==run.id)))
    if any(eid not in calculated for eid,*_ in want):raise ValueError('Calculate all employees receiving incentives before approval.')
