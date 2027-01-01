"""Staging-only Tips payment batches. No network or provider credentials."""
import os
from uuid import uuid4
from datetime import date, timedelta
from sqlalchemy import text

def enabled():
    return (os.getenv("RFONE_TREASURY_ENABLED")=="1" and
            bool(os.getenv("RFONE_STAGING_MODE")) and bool(os.getenv("RFONE_STAGING_DB_HOST")))

def prepare(db):
    if not enabled() or db.get_bind().url.host!=os.getenv("RFONE_STAGING_DB_HOST"):
        raise RuntimeError("Tips batch service requires the isolated staging database")
    if db.scalar(text("select to_regclass('rf_tip_batches')")) is not None:
        return
    db.execute(text("select pg_advisory_xact_lock(79261734)"))
    db.execute(text("""
    CREATE TABLE IF NOT EXISTS rf_tip_batches(
      id uuid primary key, entity text not null, company text not null,
      first_day date not null,last_day date not null, revision int not null,
      source_run integer, validator integer, demo boolean not null,
      status text not null default 'PENDING', created_at timestamptz default now(),
      unique(entity,first_day,last_day,revision), check(last_day>=first_day));
    CREATE TABLE IF NOT EXISTS rf_tip_lines(
      id uuid primary key, batch uuid references rf_tip_batches not null,
      employee integer not null, label text not null, cents bigint not null check(cents>0),
      status text not null default 'READY', attempts int not null default 0,
      receipt text unique, unique(batch,employee));
    CREATE TABLE IF NOT EXISTS rf_tip_events(
      id bigserial primary key,batch uuid references rf_tip_batches not null,
      actor integer,action text not null, reason text not null,created_at timestamptz default now());
    CREATE UNIQUE INDEX IF NOT EXISTS rf_tip_active_run ON rf_tip_batches(source_run)
      WHERE source_run IS NOT NULL AND status<>'REJECTED'
    """))

def event(db,b,actor,action,reason=""):
    db.execute(text("""insert into rf_tip_events(batch,actor,action,reason)
        values(:b,:a,:s,:r)"""),dict(b=b,a=actor,s=action,r=reason[:500]))

def issue(db,entity,company,first,last,rows,run=None,actor=None,replace=None):
    if not rows:
        return
    db.execute(text("select pg_advisory_xact_lock(hashtext(:k))"),dict(k="tip-batch:"+entity))
    args=dict(e=entity,f=first,l=last)
    prev=db.execute(text("""select * from rf_tip_batches where entity=:e
        and first_day<=:l and last_day>=:f order by revision desc limit 1 for update"""),args).mappings().first()
    if prev:
        if prev.source_run==run and not replace and prev.first_day==first and prev.last_day==last:
            return prev.id
        if (str(prev.id)!=str(replace) or prev.status!='REJECTED' or prev.first_day!=first
                or prev.last_day!=last or prev.source_run!=run):
            raise ValueError("An overlapping company batch already exists.")
    elif replace:
        raise ValueError("Batch not found")
    bid=str(uuid4())
    db.execute(text("""insert into rf_tip_batches(id,entity,company,first_day,last_day,
        revision,source_run,validator,demo) values(:b,:e,:c,:f,:l,:v,:run,:a,:demo)"""),
        dict(args,b=bid,c=company,v=prev.revision+1 if prev else 1,run=run,a=actor,demo=run is None))
    db.execute(text("""insert into rf_tip_lines(id,batch,employee,label,cents)
        values(:id,:b,:emp,:name,:amt)"""),[dict(id=str(uuid4()),b=bid,emp=i,name=n or f"Employee #{i}",amt=int(x)) for i,n,x in rows])
    event(db,bid,actor,"SENT BY TIPS","Replaces "+str(replace) if replace else "")
    return bid

def source(db,rid):
    r=db.execute(text("""select t.*,l.legal_name,l.id entity from tip_distribution_calculation_runs t
        join restaurants r on r.id=t.restaurant_id join legal_entities l on l.id=r.legal_entity_id
        where t.id=:r and t.state='FINAL' and t.control_difference_minor=0 and l.status='ACTIVE'
        and coalesce(r.default_currency,'USD')='USD' for update of t"""),dict(r=rid)).mappings().one_or_none()
    if not r or not r.first_business_date or not r.last_business_date:
        raise ValueError("A balanced FINAL period with a paying company is required.")
    entries=db.execute(text("""select e.employee_id, p.display_name, e.payable_amount_minor,
        e.tip_payment_instruction_id,e.restaurant_id from tip_entitlements e
        left join employees p on p.id=e.employee_id where e.calculation_run_id=:r
        order by e.employee_id for update of e"""),dict(r=rid)).all()
    sums={}
    for emp,name,cents,instruction,site in entries:
        if instruction is not None or site!=r.restaurant_id or cents<0:
            raise ValueError("Check existing payment instructions and adjustments in Tips.")
        if cents:
            sums[emp,name]=sums.get((emp,name),0)+cents
    if sum(sums.values())!=(r.service_owner_entitlements_minor or 0)+(r.other_recipient_entitlements_minor or 0):
        raise ValueError("Tips and Treasury totals differ.")
    return r,[(emp,name,x) for (emp,name),x in sums.items()]

def finalized(db,rid,replace=None,actor=None):
    if not enabled():
        return
    prepare(db)
    r,rows=source(db,rid)
    return issue(db,"LE:"+str(r.entity),r.legal_name,r.first_business_date,r.last_business_date,
        rows,rid,actor or r.finalized_by_account_id,replace)

def examples(db,token):
    prepare(db)
    # A single example per test session and company, even on repeated submit.
    last=date.today()-timedelta(days=date.today().weekday()+1)
    for site,rows in [('WP',[(1,'Demo Alba',11235),(2,'Demo Ben',8730),(3,'Demo Carlo',20100)]),
                      ('MD',[(1,'Demo Alba',9050),(4,'Demo Diana',18340),(5,'Demo Enzo',13225)])]:
        issue(db,'TEST:'+site+':'+token,site+' · Test',last-timedelta(days=6),last,rows)

def view(db,rid=None):
    prepare(db)
    batches=db.execute(text("""select b.*,exists(select 1 from rf_tip_batches n where n.entity=b.entity and
        n.first_day=b.first_day and n.last_day=b.last_day and n.revision>b.revision) replaced from rf_tip_batches b where
        cast(:rid as int) is null or source_run=:rid order by created_at desc,company limit 100"""),
        dict(rid=rid)).mappings().all()
    grouped={r.id:dict(r,lines=[],events=[],total=0) for r in batches}
    if grouped:
        for row in db.execute(text("select * from rf_tip_lines where batch=any(:ids) order by label"),dict(ids=list(grouped))).mappings():
            grouped[row.batch]['lines'].append(row)
            grouped[row.batch]['total']+=row.cents
        for row in db.execute(text("select * from rf_tip_events where batch=any(:ids) order by id"),dict(ids=list(grouped))).mappings():
            grouped[row.batch]['events'].append(row)
    return list(grouped.values())

def decide(db,bid,actor,action,reason="",fail=False):
    prepare(db)
    b=db.execute(text("select * from rf_tip_batches where id=:id for update"),dict(id=bid)).mappings().one_or_none()
    if not b or action not in {'APPROVE','SUSPEND','REJECT','RETRY','RESUBMIT'}:
        raise ValueError("Unknown batch or decision")
    lines=db.execute(text("select * from rf_tip_lines where batch=:id order by employee for update"),dict(id=bid)).mappings().all()
    if action=='RESUBMIT':
        if b.status!='REJECTED':
            raise ValueError("Only rejected batches may be replaced")
        if b.demo:
            return issue(db,b.entity,b.company,b.first_day,b.last_day,
                [(x.employee,x.label,x.cents) for x in lines],replace=bid)
        return finalized(db,b.source_run,bid,actor)
    if b.validator==actor:
        raise PermissionError("A different Owner must decide")
    if b.status not in ({'PARTIAL'} if action=='RETRY' else {'PENDING','SUSPENDED'}):
        raise ValueError("Decision already recorded")
    if action=='REJECT' and not reason.strip():
        raise ValueError("Enter a rejection reason")
    if action in ('SUSPEND','REJECT'):
        status='SUSPENDED' if action=='SUSPEND' else 'REJECTED'
        if b.status==status:
            raise ValueError("Already suspended")
    else:
        if not b.demo:
            run,rows=source(db,b.source_run)
            if ('LE:'+str(run.entity)!=b.entity or run.first_business_date!=b.first_day or
                run.last_business_date!=b.last_day or [(i,x) for i,n,x in rows]!=[(l.employee,l.cents) for l in lines]):
                raise ValueError("Source changed. Return batch to Tips.")
        status='SIMULATED'
        for line in lines:
            if line.status=='SIMULATED':
                continue
            failed=fail and b.demo and action=='APPROVE' and line==lines[-1]
            if failed:
                status='PARTIAL'
            db.execute(text("""update rf_tip_lines set attempts=attempts+1,status=:s,receipt=:r
                where id=:id and receipt is null"""),dict(id=line.id,s='FAILED' if failed else 'SIMULATED',
                r=None if failed else 'SIM-'+str(line.id)))
            event(db,bid,actor,"FAILED" if failed else "SIMULATED",str(line.id))
    db.execute(text("update rf_tip_batches set status=:s where id=:id"),dict(id=bid,s=status))
    event(db,bid,actor,action,reason)
