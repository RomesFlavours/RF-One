from pathlib import Path
import os,sys,tempfile,importlib.util,json
root=Path.cwd();service=sys.argv[1];folder=Path(sys.argv[2]).resolve();base=folder/'03 Software' if (folder/'03 Software').exists() else folder
temp=tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()),prefix='release-policy-',ignore_cleanup_errors=True);os.environ.update(RFONE_DATABASE_URL='sqlite:///'+str(Path(temp.name)/'db.sqlite').replace('\\','/'),RFONE_FLASK_SECRET_KEY='disposable-release-test',RFONE_SELECTION_REQUIRE_RFONE_LOGIN='1',RFONE_WEB_BASE_URL='http://localhost:5000',RFONE_PUBLIC_BASE_URL='http://localhost:5000',AWS_EC2_METADATA_DISABLED='true');sys.path[:0]=[str(base/'RF-One Data Store'),str(base/('Tips' if service=='tips' else 'Selection' if service=='selection' else 'RF-One Web'))]
from rfone_data_store import models as m,access_profiles as p,rfone_account_service as accounts
from rfone_data_store import kitchen  # Register kitchen_recipes before creating the disposable schema.
from rfone_data_store.database import create_configured_engine,create_session_factory
engine=create_configured_engine(os.environ['RFONE_DATABASE_URL'])
if service=='selection':
 from workspace import schema
m.Base.metadata.create_all(engine)
from sqlalchemy import text
with engine.begin() as conn:
 conn.execute(text('CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) PRIMARY KEY)'))
 conn.execute(text("INSERT INTO alembic_version VALUES ('t9a120261110')"))
factory=create_session_factory(engine)
appfile=base/('Tips/app.py' if service=='tips' else 'Selection/app.py' if service=='selection' else 'RF-One Web/training_cloud.py' if service=='training' else 'RF-One Web/kitchen_cloud.py' if service=='kitchen' else 'RF-One Web/app.py')
spec=importlib.util.spec_from_file_location('release_'+service,appfile);module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module);module.app.config['TESTING']=True;m.Base.metadata.create_all(engine)
with factory() as db:
 user=m.RFOneAccount(username='release-test',display_name='Release policy test',password_hash='!',status='ACTIVE',is_admin=False,is_owner=False,session_version=1);wp=p.CompanyContext(name='WP',kind='COMPANY');md=p.CompanyContext(name='MD',kind='COMPANY');db.add_all([user,wp,md]);db.flush();uid,wpid,mdid=user.id,wp.id,md.id
 area=p.save_area(db,name='Operations');role=p.save_role(db,name='Test role',area_ids=[area.id]);member=p.membership(db,f'account:{uid}',wpid);p.membership(db,f'account:{uid}',mdid);p.assign_role(db,membership_id=member.id,role_id=role.id,area_id=area.id);rid=role.id
 if service=='training':
  from rfone_data_store.training import service as training
  identity=training.create_account(db,display_name='Release policy test',username='release-test-training',password='Unused123!',role='student');db.add(m.RFOneTrainingIdentityLink(rfone_account_id=uid,training_account_id=identity.id));trainingid=identity.id
 db.commit()
c=module.app.test_client()
with c.session_transaction() as browser:browser['rfone_account_id']=uid;browser['rfone_session_version']=1
paths={'web':('/bank','/projects'), 'tips':('/','/roles'), 'selection':('/','/requirements'), 'kitchen':('/kitchen/dashboard',), 'training':('/training/manage/students','/training/manage/content')}[service];code={'web':'BANK'}.get(service,service.upper());checks=[]
def verify(label,expected):
 for path in paths:
  if service=='web' and path=='/projects':continue
  response=c.get(path,follow_redirects=False);assert response.status_code in expected,(service,label,path,response.status_code);checks.append(label+' '+path)
verify('No grant denied',{403,302})
with factory() as db:db.add(p.RolePermission(role_id=rid,domain_code=code,scope='ALL',role_code='trainer' if service=='training' else None,items=[]));db.commit()
if service == 'web':
 verify('Unfiltered Bank denied to single-site role',{403,302})
else:
 verify('Company role opens',{200,302})
with factory() as db:
 assert code in p.effective_permissions(db,uid,company_id=wpid)
 assert code not in p.effective_permissions(db,uid,company_id=mdid)
with factory() as db:db.delete(db.query(p.RolePermission).filter_by(role_id=rid,domain_code=code).one());db.commit()
verify('Role revoked in open session',{403,302})
if service=='training':
 with factory() as db:
  assert db.get(m.TrainingAccount,trainingid).role=='student'
  db.add(p.RolePermission(role_id=rid,domain_code=code,scope='ALL',role_code='student',items=[]));db.commit()
 verify('Trainer downgrade denied',{403})
 assert c.get('/training').status_code==200
 checks.extend(['Stored Training identity role unchanged','Student page opens'])
if service == 'training':
    # Same signed-in browser, real Registry grants, disposable SQLite only.
    from training_integration import check_training_authorization
    def assert_student(label):
        with factory() as db:
            actor = db.get(m.RFOneAccount, uid)
            assert check_training_authorization(db, actor).training_account.role == 'student'
            assert db.get(m.TrainingAccount, trainingid).role == 'trainer'
        with c.session_transaction() as browser:
            browser['training_account_id'] = trainingid + 10000
            browser['rfone_csrf_token'] = 'fixture-token'
            browser['training_csrf_token'] = 'fixture-token'
        assert c.get('/training').status_code == 200
        for path in [*paths, '/training/trainer', '/training/trainer/students/new']:
            response = c.get(path)
            assert response.status_code == 403, (label, path, response.status_code)
        for path in ['/training/manage/content/save', '/training/trainer/students/new']:
            response = c.post(path, data={'csrf_token': 'fixture-token'})
            assert response.status_code == 403, (label, path, response.status_code)
        checks.append(label + ' student home allowed, 4 trainer reads and 2 writes denied')

    with factory() as db:
        db.get(m.TrainingAccount, trainingid).role = 'trainer'
        db.commit()
    assert_student('WP')
    with factory() as db:
        other = p.save_role(db, name='MD course role', area_ids=[area.id])
        other_member = db.query(p.CompanyMembership).filter_by(account_id=uid, company_id=mdid).one()
        p.assign_role(db, membership_id=other_member.id, role_id=other.id, area_id=area.id)
        md_role = other.id
        db.add(p.RolePermission(role_id=md_role, domain_code=code, scope='ALL', role_code='trainer', items=[]))
        db.commit()
    assert_student('WP student + MD trainer on shared pages')
    with factory() as db:
        db.query(p.RolePermission).filter_by(role_id=rid, domain_code=code).one().role_code = 'trainer'
        db.query(p.RolePermission).filter_by(role_id=md_role, domain_code=code).one().role_code = 'student'
        db.commit()
    assert_student('WP trainer + MD student on shared pages')
    with factory() as db:
        db.query(p.RolePermission).filter_by(role_id=md_role, domain_code=code).one().role_code = 'trainer'
        db.commit()
    with factory() as db:
        db.query(p.RolePermission).filter_by(role_id=rid, domain_code=code).delete()
        db.commit()
    for path in paths:
        assert c.get(path).status_code == 200, path
    checks.append('MD Registry trainer positive control')
    with factory() as db:
        db.query(p.RolePermission).filter_by(role_id=md_role, domain_code=code).one().role_code = 'student'
        db.commit()
    assert_student('MD after live downgrade')
    with factory() as db:
        db.query(p.RolePermission).filter_by(role_id=md_role, domain_code=code).delete()
        db.commit()
    verify('Revoked MD, stored trainer denied', {403, 302})
    assert c.get('/training').status_code in (302, 403)
    with c.session_transaction() as browser:
        assert 'training_account_id' not in browser
if service=='selection':
 assert any(rule.endpoint.startswith('positions.') for rule in module.app.url_map.iter_rules())
 checks.append('Current Selection workspace preserved')
if service=='tips':
 assert c.get('/training/trainer').status_code==403
 checks.append('Legacy Training login cannot bypass Registry')
if service=='training':
 import requests  # the Clover connector (employee_writer.py, HIRE_FLOW_001) needs it in the Training image
 checks.append('requests '+requests.__version__+' importable')
print(json.dumps({'service':service,'passed':len(checks),'checks':checks}));engine.dispose()
