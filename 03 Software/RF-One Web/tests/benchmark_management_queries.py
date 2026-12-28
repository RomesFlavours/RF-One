import os, sys
os.environ['RFONE_REGISTRY_DUPLICATE_WATCH']='0'
os.environ['RFONE_MANAGEMENT_TEST_POSTGRES_URL']=''
root=os.environ.get('RF_AUDIT_ROOT',str(__import__('pathlib').Path(__file__).resolve().parents[2]))
sys.path.insert(0,root+'/RF-One Web/tests')
from test_projects_http import web_app, SessionFactory, m, account_service, csrf_of, select
from rfone_data_store import employee_directory as directory, management_service as mg
from datetime import datetime, UTC, timedelta
from sqlalchemy import event
web_app.app.config.update(RFONE_MYRF_RELEASE_MODE='operational',RFONE_STAGING=False)
password='AuditBenchmark123!'
with SessionFactory() as db:
    root_position=None
    for idx in range(29):
        user='benchmark'+str(idx)
        a=account_service.create_account(db,username=user,display_name=user,password=password,status='ACTIVE')
        if idx==0: a.is_admin=True
        p=directory.create_person(db,display_name=user)
        identity=m.ActingIdentity(kind='HUMAN_USER',display_name=user);db.add(identity);db.flush()
        directory.link_context(db,employee_id=p.id,kind='RFONE_ACCOUNT',target_id=a.id)
        directory.link_context(db,employee_id=p.id,kind='ACTING_IDENTITY',target_id=identity.id)
        account_service.set_domain_access(db,account_id=a.id,domain_code='MANAGEMENT',enabled=True,role_code='Admin' if idx==0 else None,scope='SELECTED',item_codes=['personal','directory','team','control'] if idx==0 else ['personal'])
        pos=m.Position(name='Benchmark Position '+str(idx),parent_position_id=root_position)
        db.add(pos);db.flush()
        if idx==0: root_position=pos.id
        db.add(m.PositionAssignment(position_id=pos.id,acting_identity_id=identity.id,valid_from=datetime.now(UTC)-timedelta(days=1)))
        db.add(m.ManagementActivity(owner_employee_id=p.id,title='Benchmark work '+str(idx),expected_result='complete',verification='result',priority='NORMAL',due_date=mg.today(),status='ASSIGNED',next_action='start'))
    db.commit()
    engine=db.get_bind()
c=web_app.app.test_client()
r=c.post('/login',data={'username':'benchmark0','password':password,'csrf_token':csrf_of(c.get('/login').data)})
assert r.status_code==302,r.status_code
queries=[]
def before(conn,cursor,statement,parameters,context,executemany):
    queries.append(statement)
event.listen(engine,'before_cursor_execute',before)
for path in ('/','/management/control'):
    queries.clear()
    res=c.get(path,follow_redirects=True)
    assert res.status_code==200,(path,res.status_code)
    print('BENCHMARK',root,path,'queries',len(queries),'writes',sum(s.lstrip().upper().startswith(('INSERT','UPDATE','DELETE')) for s in queries),flush=True)
event.remove(engine,'before_cursor_execute',before)
