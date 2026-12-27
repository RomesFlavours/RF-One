"""Import the private read-only evidence into staging. No payroll records are created."""
import sys,os,json,urllib.request,re
sys.path[:0]=['/app/RF-One Web','/app/RF-One Data Store']
from staging_guard import validate_environment
validate_environment()
from db import SessionFactory
from sqlalchemy import text,select
from datetime import date,datetime
from rfone_data_store.payroll_calculation import ai_incentive_engine as s,management_bonus as old
from rfone_data_store import models as m
with urllib.request.urlopen(os.environ['KITCHEN_SNAPSHOT_GET'],timeout=30) as r:data=json.load(r)
assert data and {x['site'].rsplit(' - ',1)[-1] for x in data}=={'MD','WP'}
verified=[]
with SessionFactory() as db:
    database,user=db.execute(text('select current_database(),current_user')).one()
    assert database.startswith('rfone_staging_') and user.startswith('rfone_staging_')
    sites={l.name:l.id for _,l in old.sites(db)}
    for item in data:
        loc=sites[item['site']];first=date.fromisoformat(item['first']);last=date.fromisoformat(item['last'])
        payload=item['payload']
        for a in payload.get('clover_shift_audit',[]):
            if a['status']!='reconciled':continue
            duration=(datetime.fromisoformat(a['clock_out'])-datetime.fromisoformat(a['clock_in'])).total_seconds()/3600
            if duration>16:
                for person in payload['rows']:
                    if person['employee_id']==a['employee_id']:
                        note=f"Clover-confirmed shift {a['shift_id']} lasts {duration:.2f} hours; verify unusually long shift."
                        person.setdefault('notes',[]).append(note)
                        payload.setdefault('review_items',[]).append(f"{person['name']}: {note}")
        row=db.scalar(select(s.KitchenEvidence).where(s.KitchenEvidence.location_id==loc,s.KitchenEvidence.first==first,s.KitchenEvidence.last==last))
        if not row:row=s.KitchenEvidence(location_id=loc,first=first,last=last);db.add(row)
        row.payload=payload
        rule=db.scalar(select(s.AIIncentiveRule).where(s.AIIncentiveRule.location_id==loc,s.AIIncentiveRule.valid_from<=first).order_by(s.AIIncentiveRule.valid_from.desc()).limit(1))
        assert rule is not None
        result=s.calculate(rule.spec,payload)
        assert not result['problems'] and result['rows'], (item['site'],result['problems'])
        allocated=sum(x['bonus_cents'] for x in result['rows'])
        assert allocated+result['unallocated_cents']==result['pool_cents']
        print('VERIFIED_STAGING_EVIDENCE',item['site'],str(first),str(last),'net_cents',result['net_cents'],'wage_cents',result['wage_cents'],'budget_cents',result['budget_cents'],'pool_cents',result['pool_cents'],'allocated_cents',allocated,'unallocated_cents',result['unallocated_cents'],'rows',len(result['rows']),'excluded',len(result.get('excluded',[])),'review',len(result.get('review_items',[])),'provisional',result['provisional'],'clover_reconciled',sum(a['status']=='reconciled' for a in payload.get('clover_shift_audit',[])),flush=True)
        verified.append((loc,first,last,len(result['rows']),result['provisional']))
    db.commit()
from staging_wsgi import app
assert app.config['RFONE_STAGING']
c=app.test_client();base='https://stage.invalid'
r=c.get('/login',base_url=base)
csrf=re.search(rb'name="csrf_token" value="([^"]+)"',r.data).group(1).decode()
r=c.post('/login',base_url=base,data={'username':'stage-view-owner','password':os.environ['STAGE_UAT_PASSWORD'],'csrf_token':csrf})
assert r.status_code==302,r.status_code
for loc,first,last,count,provisional in verified:
    r=c.get(f'/compensation/ai-rules?location_id={loc}&period={first}:{last}',base_url=base)
    assert r.status_code==200 and b'Bonus pool' in r.data and b'Hourly kitchen wages' in r.data
    if provisional:assert b'Provisional estimate' in r.data
    print('STAGING_NOMINATIVE_HTTP_PASS',loc,str(first),str(last),count,flush=True)
print('REAL_CLOVER_EVIDENCE_AND_HTTP_PASS',len(data),flush=True)
