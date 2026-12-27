"""Read-only production evidence + current Clover GET for known open shifts.
Only the staging snapshot contains the reconciled data. No production flush or commit.
"""
import sys, os, json, urllib.request, urllib.error, time
from datetime import date, datetime, timezone
sys.path[:0]=['/app/RF-One Web','/app/RF-One Data Store']
from sqlalchemy import create_engine,select,text
from sqlalchemy.orm import Session
from rfone_data_store import models as m
from rfone_data_store.payroll_calculation import ai_incentive_engine as s,management_bonus as old
from rfone_data_store.payroll_calculation.compensation_period import run_business_dates
from rfone_data_store.technical.connectors.clover.mapping import map_shift
from rfone_data_store.payroll_calculation.worked_time import official_interval
engine=create_engine(os.environ['RFONE_DATABASE_URL'])
assert 'staging' not in str(engine.url.host).lower()
data=[]; audit=[]
with Session(engine,autoflush=False) as db:
    db.execute(text('SET TRANSACTION READ ONLY'))
    assert db.execute(text('SHOW transaction_read_only')).scalar()=='on'
    targets=db.scalars(select(m.Shift).where(m.Shift.id.in_([4142,4143,4257,4327,4467,4483]))).all()
    assert len(targets)==6
    for shift in targets:
        loc=db.get(m.Location,shift.location_id)
        merchant=loc.source_location_id
        token=os.environ.get('RFONE_CLOVER_TOKEN__'+merchant)
        rec={'shift_id':shift.id,'employee_id':shift.employee_id,'location_id':loc.id,'status':'unverified'}
        try:
            if not token or not shift.source_shift_id:raise ValueError('Missing authorized merchant credential or source shift identity')
            links=db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.employee_id==shift.employee_id,m.EmployeeCloverLink.merchant_id==merchant)).all()
            expected={link.external_employee_id for link in links}
            if not expected:
                person=db.get(m.Employee,shift.employee_id)
                if person.location_id==loc.id and person.source_employee_id:expected.add(person.source_employee_id)
            url='https://api.clover.com/v3/merchants/'+merchant+'/shifts/'+shift.source_shift_id
            raw=None
            for attempt in range(4):
                req=urllib.request.Request(url,headers={'Authorization':'Bearer '+token,'Accept':'application/json'},method='GET')
                try:
                    with urllib.request.urlopen(req,timeout=20) as r:raw=json.load(r)
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code!=429 or attempt==3:raise
                    time.sleep(15*(attempt+1))
            mapped=map_shift(raw)
            if mapped['source_shift_id']!=shift.source_shift_id or mapped['employee_source_id'] not in expected:
                raise ValueError('Shift/employee identity mismatch')
            st=mapped['override_in_time'] or mapped['clock_in']
            en=mapped['override_out_time'] or mapped['clock_out']
            if st is None or en is None or en<=st: raise ValueError('Clover still has no valid closed interval')
            before=official_interval(shift)
            # ORM identity map only; autoflush is off, the transaction is read-only
            # and always rolls back. Actual source values are used in memory.
            for key in ('clock_in','clock_out','override_in_time','override_out_time'):
                setattr(shift,key,mapped[key])
            rec.update(status='reconciled',clock_in=st.isoformat(),clock_out=en.isoformat(),previous_clock_out=before[1].isoformat() if before[1] else None,acquired_at=datetime.now(timezone.utc).isoformat())
        except urllib.error.HTTPError as exc:rec['reason']='Clover HTTP '+str(exc.code)
        except Exception as exc:rec['reason']=str(exc) if isinstance(exc,ValueError) else type(exc).__name__
        audit.append(rec)
        print('CLOVER_SHIFT_EVIDENCE',shift.id,rec['status'],rec.get('reason',''),flush=True)
        time.sleep(6)
    for entity,loc in old.sites(db):
        runs=db.scalars(select(m.CompensationPreparationRun).where(m.CompensationPreparationRun.legal_entity_id==entity,m.CompensationPreparationRun.period_start>=date(2026,11,23)).order_by(m.CompensationPreparationRun.period_start.desc())).all()
        seen=set()
        for run in runs:
            first,last=run_business_dates(run)
            if (first,last) in seen:continue
            seen.add((first,last))
            if last>=date.today():continue
            evidence=s.evidence_for_run(db,entity,loc,run)
            relevant=[x for x in audit if x['location_id']==loc.id]
            evidence['clover_shift_audit']=relevant
            fixed=sum(x['status']=='reconciled' for x in relevant)
            if fixed:evidence.setdefault('warnings',[]).append(f'{fixed} previously open RF-One shifts reconciled from a fresh Clover read; no operational data was modified.')
            data.append({'site':loc.name,'first':str(first),'last':str(last),'payload':evidence})
            result=s.calculate(s.INITIAL,evidence)
            print('CALCULATED',loc.name, 'rows',len(result.get('rows',[])), 'review',len(result.get('review_items',[])), 'hard',len(result['problems']), 'net',result.get('net_cents'), 'pool',result.get('pool_cents'), 'provisional',result.get('provisional'),flush=True)
    db.rollback()
assert data
req=urllib.request.Request(os.environ['KITCHEN_SNAPSHOT_PUT'],data=json.dumps(data).encode(),method='PUT')
with urllib.request.urlopen(req,timeout=30) as r:assert r.status in (200,204)
print('CLOVER_RECONCILED_STAGING_SNAPSHOT_EXPORTED',len(data),flush=True)
