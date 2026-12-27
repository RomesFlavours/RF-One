"""Isolated full migration + real Flask routes; synthetic identities, no network."""
import os
os.environ["RFONE_REGISTRY_DUPLICATE_WATCH"] = "0"
from test_projects_http import web_app, SessionFactory, m, account_service, csrf_of, select
from rfone_data_store import employee_directory as directory, management_service as mg
from rfone_data_store.projects import service as projects
from datetime import datetime, UTC, timedelta

web_app.app.config["RFONE_MYRF_RELEASE_MODE"] = "operational"
PASSWORD = "LabOnlyPass123!"
def check(name, condition):
    assert condition, name
    print("PASS", name, flush=True)

with SessionFactory() as db:
    ids = {}
    for name, items, role in [
        ("CEO", ["personal","directory","team","control"], "Admin"),
        ("Lead", ["personal","directory","team"], None),
        ("Remote", ["personal","directory"], None),
        ("Staff", ["personal","directory"], None),
        ("Outsider", [], None)]:
        account = account_service.create_account(db, username=name.lower(),display_name=name,password=PASSWORD,status="ACTIVE")
        person = directory.create_person(db, display_name=name)
        directory.link_context(db,employee_id=person.id,kind="RFONE_ACCOUNT",target_id=account.id)
        actor = m.ActingIdentity(kind="HUMAN_USER",display_name=name)
        db.add(actor); db.flush()
        directory.link_context(db,employee_id=person.id,kind="ACTING_IDENTITY",target_id=actor.id)
        if items:
            account_service.set_domain_access(db,account_id=account.id,domain_code="MANAGEMENT", enabled=True,role_code=role,scope="SELECTED",item_codes=items)
        ids[name] = (account.id,person.id,actor.id)
    account_service.set_domain_access(db,account_id=ids["CEO"][0],domain_code="PROJECTS",enabled=True,role_code=None)
    pos=m.Position(name="Kitchen Lead",description="Manage ingredient quality")
    db.add(pos); db.flush()
    db.add(m.PositionAssignment(position_id=pos.id,acting_identity_id=ids["Lead"][2],valid_from=datetime.now(UTC)-timedelta(days=3)))
    child=m.Position(name="Kitchen Staff", parent_position_id=pos.id)
    db.add(child); db.flush()
    db.add(m.PositionAssignment(position_id=child.id,acting_identity_id=ids["Staff"][2],valid_from=datetime.now(UTC)-timedelta(days=3)))
    own=m.ProcessOwnership(position_id=pos.id,domain="LAB",process_name="Daily stock")
    db.add(own); db.flush(); own_id=own.id; pos_id=pos.id
    control_pos=m.Position(name="Management oversight"); db.add(control_pos); db.flush()
    db.add(m.PositionAssignment(position_id=control_pos.id,acting_identity_id=ids["CEO"][2],valid_from=datetime.now(UTC)-timedelta(days=3)))
    db.add(m.ProcessOwnership(position_id=control_pos.id,domain="MANAGEMENT",process_name="Management Control"))
    p=projects.create_project(db,name="Demo opening")
    chapter=projects.create_chapter(db,p.id,title="Lab",description=None)
    res=projects.create_responsible(db,p.id,name="Lead",employee_id=ids["Lead"][1])
    task=m.ProjectTask(chapter_id=chapter.id,responsible_id=res.id,title="Project stock",planned_start_date=mg.today(),planned_duration_days=2)
    db.add(task); db.flush(); task_id=task.id; db.commit()

def login(name):
    c=web_app.app.test_client()
    r=c.post("/login",data={"username":name.lower(),"password":PASSWORD,"csrf_token":csrf_of(c.get("/login").data)})
    check("login "+name, r.status_code==302)
    return c

ceo,lead,remote,staff,out = map(login,ids)
def get(c,path):
    r=c.get(path); check("GET "+path, r.status_code==200); return r.data.decode()
def post(c,path,**data):
    return c.post(path,data={"csrf_token":csrf_of(c.get("/").data),**data})

due=mg.today().isoformat()
def assignment(pid, title, verify="1"):
    return dict(owner_employee_id=pid,title=title,expected_result="Result",verification="Evidence",verification_required=verify,next_action="Do work",due_date=due)
def item(title):
    with SessionFactory() as db:
        row=db.scalar(select(m.ManagementActivity).where(m.ManagementActivity.title==title))
        db.expunge(row)
        return row
check("manager team page", lead.get("/management/team").status_code==200)
check("owner team page",ceo.get("/management/control").status_code==200)
check("employee work page",staff.get("/myrf/schedule").status_code==200)
check("employee cannot team",staff.get("/management/team").status_code==403)
check("manager cannot global",lead.get("/management/control").status_code==403)
check("legacy personal redirects",staff.get("/management/personal").status_code==302)
post(lead,"/management/team/assign",**assignment(ids["Staff"][1],"Scoped assignment"))
a=item("Scoped assignment")
check("manager creates only own team",a.owner_employee_id==ids["Staff"][1])
post(lead,"/management/team/assign",**assignment(ids["Remote"][1],"Outside assignment"))
with SessionFactory() as db: check("outside assignment denied",db.scalar(select(m.ManagementActivity).where(m.ManagementActivity.title=="Outside assignment")) is None)
check("assignment in personal workspace","Scoped assignment" in get(staff,"/myrf/schedule"))
check("outside privacy","Scoped assignment" not in get(remote,"/myrf/schedule"))
post(staff,f"/management/activity/{a.id}",status="BLOCKED",next_action="Call buyer",evidence="Late",followup_date=due)
with SessionFactory() as db:
    row=db.get(m.ManagementActivity,a.id)
    notices=mg.block_items(db,row)
    check("block stored",row.status=="BLOCKED")
    check("notice routed to assigner",len(notices)==1 and notices[0].resolved_recipient_acting_identity_id==ids["Lead"][2])
check("manager sees block","Blocked activity: Scoped assignment" in get(lead,"/"))
post(staff,f"/management/activity/{a.id}",status="DONE",evidence="First result")
post(lead,f"/management/team/action/{a.id}",action="reject",reason="Try again")
check("reject returns work",item("Scoped assignment").status=="IN_PROGRESS" and item("Scoped assignment").completed_at is None)
post(staff,f"/management/activity/{a.id}",status="DONE",evidence="Corrected result")
post(lead,f"/management/team/verify/{a.id}")
check("manager verifies",item("Scoped assignment").verified_by_account_id==ids["Lead"][0])
post(lead,"/management/team/assign",**assignment(ids["Staff"][1],"No review","0"))
b=item("No review")
post(staff,f"/management/activity/{b.id}",status="DONE",evidence="Result")
check("optional review false",not item("No review").verification_required and item("No review").status=="DONE")
post(lead,f"/management/team/verify/{b.id}")
check("optional review not forced",item("No review").verified_at is None)
post(ceo,"/management/control/assign",**assignment(ids["Remote"][1],"Outsider commitment"))
c=item("Outsider commitment")
check("cannot cancel outside team",post(lead,f"/management/team/action/{c.id}",action="cancel",reason="Unauthorized").status_code==404)
check("outside commitment intact",item("Outsider commitment").status=="ASSIGNED")
post(ceo,f"/management/control/action/{c.id}",action="reassign",owner_employee_id=ids["Staff"][1],reason="Changed owner")
check("owner reassigns",item("Outsider commitment").owner_employee_id==ids["Staff"][1])
check("former owner cannot update",post(remote,f"/management/activity/{c.id}",status="DONE",evidence="old").status_code==404)
post(lead,f"/management/team/action/{c.id}",action="cancel",reason="No longer needed")
check("manager cancels in scope",item("Outsider commitment").status=="CANCELLED")
check("cancelled in history","Outsider commitment" in get(staff,"/myrf/schedule?view=completed"))
check("recurring tab",ceo.get("/management/control/recurring").status_code==200)
print("WORKFLOW TESTS PASSED")
