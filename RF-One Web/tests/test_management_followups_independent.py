import os,sys
os.environ['RFONE_REGISTRY_DUPLICATE_WATCH']='0'
os.environ['RFONE_MANAGEMENT_TEST_POSTGRES_URL']=''
root=str(__import__('pathlib').Path(__file__).resolve().parents[2])
sys.path.insert(0,root+'/RF-One Web/tests')
from test_projects_http import web_app, SessionFactory, m, account_service, csrf_of, select
from rfone_data_store import employee_directory as directory, management_service as mg, access_profiles as profiles
from datetime import datetime, UTC, timedelta
from sqlalchemy import func
web_app.app.config.update(RFONE_MYRF_RELEASE_MODE='operational',RFONE_STAGING=False)
pw='AuditCompletion123!'
ids={}
def check(label,condition):
    assert condition,label
    print('PASS',label,flush=True)
with SessionFactory() as db:
    def person(label,items,role=None,admin=False):
        a=account_service.create_account(db,username=label.lower(),display_name=label,password=pw,status='ACTIVE',is_admin=admin)
        p=directory.create_person(db,display_name=label)
        i=m.ActingIdentity(kind='HUMAN_USER',display_name=label);db.add(i);db.flush()
        directory.link_context(db,employee_id=p.id,kind='RFONE_ACCOUNT',target_id=a.id)
        directory.link_context(db,employee_id=p.id,kind='ACTING_IDENTITY',target_id=i.id)
        account_service.set_domain_access(db,account_id=a.id,domain_code='MANAGEMENT',enabled=True,role_code=role,scope='SELECTED',item_codes=items)
        if admin: account_service.set_domain_access(db,account_id=a.id,domain_code='ORGANIZATION',enabled=True,role_code=None)
        ids[label]=(a.id,p.id,i.id)
    for label,items,role,admin in [('CEO',['personal','team','control','directory'],'Admin',True),('Manager',['personal','team'],None,False),('Worker',['personal'],None,False),('Delegate',['personal','team'],None,False),('Unauthorized',['personal','team'],None,False),('Foreign',['personal'],None,False)]:
        person(label,items,role,admin)
    def pos(name,parent=None,occupant=None):
        p=m.Position(name=name,parent_position_id=parent);db.add(p);db.flush()
        if occupant:
            db.add(m.PositionAssignment(position_id=p.id,acting_identity_id=ids[occupant][2],valid_from=datetime.now(UTC)-timedelta(days=10)))
        return p.id
    manager_pos=pos('Manager position',occupant='Manager')
    worker_pos=pos('Worker position',manager_pos,occupant='Worker')
    ceo_pos=pos('CEO position',occupant='CEO')
    foreign_pos=pos('Foreign position',occupant='Foreign')
    vacant_pos=pos('Audit role vacant position')
    company=profiles.CompanyContext(name='AuditWP');other=profiles.CompanyContext(name='AuditMD')
    role=m.RestaurantRole(name='Audit role',active=True);newrole=m.RestaurantRole(name='New audit role',active=True);area=m.OperationalArea(name='Audit area',active=True)
    db.add_all([company,other,role,newrole,area]);db.flush()
    db.add_all([m.OperationalAreaRole(operational_area_id=area.id,restaurant_role_id=role.id),m.OperationalAreaRole(operational_area_id=area.id,restaurant_role_id=newrole.id)])
    member=profiles.membership(db,f'employee:{ids["Worker"][1]}',company.id)
    member2=profiles.membership(db,f'employee:{ids["Worker"][1]}',other.id)
    ap=profiles.RoleProfileAssignment(membership_id=member.id,role_id=role.id,area_id=area.id)
    ap2=profiles.RoleProfileAssignment(membership_id=member2.id,role_id=newrole.id,area_id=area.id)
    db.add_all([ap,ap2]);db.flush()
    company_id,other_id,role_id,newrole_id,area_id,profile_assignment_id=company.id,other.id,role.id,newrole.id,area.id,ap.id
    db.commit()
def login(label):
    c=web_app.app.test_client();r=c.post('/login',data={'username':label.lower(),'password':pw,'csrf_token':csrf_of(c.get('/login').data)})
    check('login '+label,r.status_code==302);return c
ceo,manager,worker,delegate,unauthorized,foreign=map(login,ids)
def post(c,path,**data):
    return c.post(path,data={'csrf_token':csrf_of(c.get('/').data),**data})
def activity(title):
    with SessionFactory() as db:
        r=db.scalar(select(m.ManagementActivity).where(m.ManagementActivity.title==title))
        return None if r is None else (r.id,r.owner_employee_id,r.status,getattr(r,'decision_id',None))
def create_decision(c,title):
    response=post(c,'/management/personal/decisions',title=title,rationale='audit',expected_result='audit',decision_date=mg.today().isoformat(),review_date=mg.today().isoformat())
    assert response.status_code==302
    with SessionFactory() as db:
        return db.scalar(select(m.ManagementDecision).where(m.ManagementDecision.title==title)).id
def form(title,owner='Worker',**data):
    return dict(title=title,owner_employee_id=ids[owner][1],expected_result='done',verification='proof',next_action='start',due_date=mg.today().isoformat(),**data)
from rfone_data_store import registry_organization_review as review
# Registry→Organization: source role event, no automatic authority change, explicit review.
with SessionFactory() as db:
    profiles.event(db,'ROLE_ASSIGN',ids['CEO'][0],id=profile_assignment_id,membership_id=db.get(profiles.RoleProfileAssignment,profile_assignment_id).membership_id,role_id=role_id,area_id=area_id)
    db.flush()
    event_id=db.scalar(select(func.max(profiles.ProfileEvent.id)))
    p=next(x for x in review.proposals(db) if x['employee_id']==ids['Worker'][1])
    check('Registry proposal source event identified',p['source_event_id']==event_id)
    check('Both company roles visible','Audit role · AuditWP' in p['roles'] and 'New audit role · AuditMD' in p['roles'])
    check('Review exposes existing responsibility',p['positions']==['Worker position'])
    check('No automatic position creation',db.scalar(select(m.PositionAssignment.id).where(m.PositionAssignment.position_id==vacant_pos)) is None)
    db.commit()
path=f'/admin/org/registry-review/{ids["Worker"][1]}'
check('Unauthorized proposal confirmation denied',post(unauthorized,path,source_event_id=event_id,reason='attempt',position_id=vacant_pos).status_code==403)
check('Missing CSRF denied',ceo.post(path,data=dict(source_event_id=event_id,reason='attempt',position_id=vacant_pos)).status_code==400)
post(ceo,path,source_event_id=event_id,reason='Bad existing position',position_id=manager_pos)
with SessionFactory() as db:
    check('Occupied position cannot be replaced',db.scalar(select(func.count()).select_from(m.PositionAssignment).where(m.PositionAssignment.position_id==manager_pos))==1)
    check('Invalid attempt keeps proposal pending',any(p['source_event_id']==event_id for p in review.proposals(db)))
post(ceo,path,source_event_id=event_id,reason='Manual confirmation',position_id=vacant_pos)
with SessionFactory() as db:
    p=db.scalar(select(m.PositionAssignment).where(m.PositionAssignment.position_id==vacant_pos))
    check('Manual confirmation assigns same person identity',p is not None and p.acting_identity_id==ids['Worker'][2])
    check('Confirmed proposal removed',not any(x['employee_id']==ids['Worker'][1] for x in review.proposals(db)))
    recorded=db.scalar(select(profiles.ProfileEvent).where(profiles.ProfileEvent.action=='ORGANIZATION_ROLE_REVIEW').order_by(profiles.ProfileEvent.id.desc()))
    check('Review actor, source and reason persisted',recorded.account_id==ids['CEO'][0] and recorded.details['source_event_id']==event_id and recorded.details['reason']=='Manual confirmation')
post(ceo,path,source_event_id=event_id,reason='Repeat confirmation',position_id=foreign_pos)
with SessionFactory() as db:
    check('Stale/repeated review cannot add another position',db.scalar(select(func.count()).select_from(profiles.ProfileEvent).where(profiles.ProfileEvent.action=='ORGANIZATION_ROLE_REVIEW'))==1)
    profiles.event(db,'ROLE_EFFECTIVE_CHANGE',ids['CEO'][0],id=profile_assignment_id,membership_id=db.get(profiles.RoleProfileAssignment,profile_assignment_id).membership_id,role_id=role_id,area_id=area_id)
    db.flush();new_id=db.scalar(select(func.max(profiles.ProfileEvent.id)));db.commit()
post(ceo,path,source_event_id=event_id,reason='Stale new event')
with SessionFactory() as db:
    check('New Registry event remains pending after stale confirmation',next(x for x in review.proposals(db) if x['employee_id']==ids['Worker'][1])['source_event_id']==new_id)
post(ceo,path,source_event_id=new_id,reason='No responsibility change')
with SessionFactory() as db:
    check('Review only, no new position',db.scalar(select(func.count()).select_from(m.PositionAssignment).where(m.PositionAssignment.acting_identity_id==ids['Worker'][2]))==2)
# Decision FK: own, global, forbidden foreign decision and duplicate.
d= create_decision(manager,'Manager decision audit')
fd= create_decision(foreign,'Foreign decision audit')
post(manager,'/management/team/assign',**form('Decision followup',decision_id=d))
linked=activity('Decision followup')
check('Manager linked own decision',linked is not None and linked[3]==d)
post(manager,'/management/team/assign',**form('Decision followup',decision_id=d))
with SessionFactory() as db:
    check('Duplicate Decision action refused',db.scalar(select(func.count()).select_from(m.ManagementActivity).where(m.ManagementActivity.title=='Decision followup'))==1)
post(manager,'/management/team/assign',**form('Forged link',decision_id=fd))
check('Link foreign decision refused',activity('Forged link') is None)
post(manager,'/management/team/assign',**form('Invalid FK',decision_id=9999999))
check('Invalid FK refused',activity('Invalid FK') is None)
post(ceo,'/management/control/assign',**form('Global linkage',decision_id=fd))
check('Global actor authorized to link',activity('Global linkage')[3]==fd)
# Temporary delegation scope, grants, expiry and overlap.
def delegate_scope(expected,label):
    with SessionFactory() as db:
        a=db.get(m.RFOneAccount,ids['Delegate'][0]);check(label,mg.reporting_team_person_ids(db,a)==expected)
delegate_scope(set(),'No delegated access before grant')
with SessionFactory() as db:
    now=datetime.now(UTC)
    cv=m.PositionTemporaryCoverage(covered_position_id=manager_pos,delegate_acting_identity_id=ids['Delegate'][2],granted_by_identity_id=ids['CEO'][2],valid_from=now-timedelta(hours=1),valid_to=now+timedelta(hours=2),management_team_delegated=False)
    db.add(cv);db.flush();cv_id=cv.id;db.commit()
delegate_scope(set(),'Ordinary coverage grants no team power')
with SessionFactory() as db: db.get(m.PositionTemporaryCoverage,cv_id).management_team_delegated=True;db.commit()
delegate_scope({ids['Worker'][1]},'Explicit finite delegation includes only team')
post(delegate,'/management/team/assign',**form('Delegated assignment'))
check('Delegate authorized team assignment',activity('Delegated assignment') is not None)
post(delegate,'/management/team/assign',**form('Outside delegated assignment',owner='Foreign'))
check('Delegate cannot assign unrelated person',activity('Outside delegated assignment') is None)
with SessionFactory() as db: db.get(m.PositionTemporaryCoverage,cv_id).valid_to=None;db.commit()
delegate_scope(set(),'Indefinite coverage insufficient')
with SessionFactory() as db: db.get(m.PositionTemporaryCoverage,cv_id).valid_to=datetime.now(UTC)+timedelta(hours=2);db.get(m.PositionTemporaryCoverage,cv_id).granted_by_identity_id=None;db.commit()
delegate_scope(set(),'Missing grantor insufficient')
with SessionFactory() as db:
    db.get(m.PositionTemporaryCoverage,cv_id).granted_by_identity_id=ids['CEO'][2]
    othercv=m.PositionTemporaryCoverage(covered_position_id=manager_pos,delegate_acting_identity_id=ids['Unauthorized'][2],granted_by_identity_id=ids['CEO'][2],valid_from=datetime.now(UTC)-timedelta(hours=1),valid_to=datetime.now(UTC)+timedelta(hours=1),management_team_delegated=True)
    db.add(othercv);db.flush();other_id=othercv.id;db.commit()
delegate_scope(set(),'Overlap fails closed')
with SessionFactory() as db: db.get(m.PositionTemporaryCoverage,other_id).revoked_at=datetime.now(UTC);db.commit()
delegate_scope({ids['Worker'][1]},'Revoked overlapping grant restores unambiguous original grant')
with SessionFactory() as db: db.get(m.PositionTemporaryCoverage,cv_id).valid_to=datetime.now(UTC)-timedelta(minutes=1);db.commit()
delegate_scope(set(),'Expired delegation fails closed')
post(delegate,'/management/team/assign',**form('Expired delegated assignment'))
check('Expired delegation denied in existing session',activity('Expired delegated assignment') is None)
print('INDEPENDENT_COMPLETION_PASS')
# Re-enable historical grant solely within test fixture for revocation HTTP checks.
with SessionFactory() as db:
    grant=db.get(m.PositionTemporaryCoverage,cv_id)
    grant.valid_to=datetime.now(UTC)+timedelta(hours=2)
    db.commit()
delegate_scope({ids['Worker'][1]},'Explicit grant active before revoke endpoint')
revoke_url=f'/admin/org/positions/{manager_pos}/coverages/{cv_id}/revoke'
wrong_url=f'/admin/org/positions/{foreign_pos}/coverages/{cv_id}/revoke'
check('Foreign position id cannot revoke another coverage',post(ceo,wrong_url).status_code==404)
check('Revocation without CSRF forbidden',ceo.post(revoke_url).status_code==400)
check('Unauthorized revocation forbidden',post(unauthorized,revoke_url).status_code==403)
with SessionFactory() as db:
    check('Rejected requests leave coverage active',db.get(m.PositionTemporaryCoverage,cv_id).revoked_at is None)
check('Admin revokes via HTTP',post(ceo,revoke_url).status_code==302)
with SessionFactory() as db:
    ts=db.get(m.PositionTemporaryCoverage,cv_id).revoked_at
    check('Revocation persisted',ts is not None)
check('Repeated revoke idempotent',post(ceo,revoke_url).status_code==302)
with SessionFactory() as db: check('Original revocation timestamp unchanged',db.get(m.PositionTemporaryCoverage,cv_id).revoked_at==ts)
delegate_scope(set(),'Revoked delegation fails closed in existing session')
post(delegate,'/management/team/assign',**form('Revoked delegation assignment'))
check('Revoked delegate cannot create assignment',activity('Revoked delegation assignment') is None)
# Inactive ancestor prevents even a directly occupied manager position from granting team access.
with SessionFactory() as db:
    p=m.Position(name='Inactive ancestor',is_active=False);db.add(p);db.flush()
    db.get(m.Position,manager_pos).parent_position_id=p.id
    inactive_id=p.id
    cv=m.PositionTemporaryCoverage(covered_position_id=manager_pos,delegate_acting_identity_id=ids['Delegate'][2],granted_by_identity_id=ids['CEO'][2],valid_from=datetime.now(UTC)-timedelta(hours=1),valid_to=datetime.now(UTC)+timedelta(hours=1),management_team_delegated=True)
    db.add(cv);db.commit()
with SessionFactory() as db:
    check('Directly occupied manager below inactive ancestor fails closed',mg.reporting_team_person_ids(db,db.get(m.RFOneAccount,ids['Manager'][0]))==set())
delegate_scope(set(),'Delegate below inactive ancestor fails closed')
with SessionFactory() as db:
    db.get(m.Position,inactive_id).is_active=True;db.commit()
delegate_scope({ids['Worker'][1]},'Activated valid ancestor restores only delegated scope')
# Bulk lookup equals directory canonical identity traversal for normal + conflicting graph.
with SessionFactory() as db:
    t=m.TrainingAccount(acting_identity_id=ids['Foreign'][2],username='foreign-audit-training',password_hash='synthetic-hash',role='student')
    db.add(t);db.flush()
    link=m.RFOneTrainingIdentityLink(rfone_account_id=ids['Foreign'][0],training_account_id=t.id);db.add(link);db.flush();training_id=t.id;training_link_id=link.id;db.commit()
with SessionFactory() as db:
    def compare_contexts(label, contexts):
        bulk=mg.identity_people(db)
        for kind,id_ in contexts:
            try: expected=directory.context_person_id(db,kind,id_)
            except ValueError: expected=None
            check(label+' '+kind,bulk.get((kind,id_))==expected)
    contexts=[('RFONE_ACCOUNT',ids['Foreign'][0]),('RFONE_ACCOUNT',ids['Delegate'][0]),('TRAINING',training_id),('ACTING_IDENTITY',ids['Foreign'][2]),('ACTING_IDENTITY',ids['Delegate'][2]),('RFONE_ACCOUNT',ids['Worker'][0])]
    compare_contexts('Unconflicted bulk matches canonical',contexts)
    # Raw conflicting legacy bridge; canonical linker would reject prospectively,
    # but a read path must safely reject this preexisting corruption.
    db.get(m.RFOneTrainingIdentityLink,training_link_id).rfone_account_id=ids['Delegate'][0]
    db.commit()
with SessionFactory() as db:
    compare_contexts('Conflicting bulk matches canonical',contexts)
    people=mg.identity_people(db)
    check('Conflicting account and linked foreign actor fail closed',people.get(('RFONE_ACCOUNT',ids['Delegate'][0])) is None and people.get(('ACTING_IDENTITY',ids['Foreign'][2])) is None and people.get(('TRAINING',training_id)) is None)
    check('Unrelated worker identity still resolves',people.get(('RFONE_ACCOUNT',ids['Worker'][0]))==ids['Worker'][1])
    check('Conflicting acting bridge does not grant team',mg.reporting_team_person_ids(db,db.get(m.RFOneAccount,ids['Delegate'][0]))==set())
print('INDEPENDENT_REVOKE_IDENTITY_PASS')
r=delegate.get('/management/team',follow_redirects=False)
check('Conflicting session HTTP team denied or sent to login',r.status_code in (302,401,403))
check('Conflicting HTTP does not disclose delegate team',b'Delegated assignment' not in r.data)
print('INDEPENDENT_ALL_PASS')
