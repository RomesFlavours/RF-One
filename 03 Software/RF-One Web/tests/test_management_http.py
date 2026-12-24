"""Isolated full migration + real Flask routes; synthetic identities, no network."""
import os
os.environ["RFONE_REGISTRY_DUPLICATE_WATCH"] = "0"
from test_projects_http import web_app, SessionFactory, m, account_service, csrf_of, select
from rfone_data_store import employee_directory as directory, management_service as mg
from rfone_data_store.projects import service as projects
from datetime import datetime, UTC, timedelta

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

ceo,lead,remote,out = map(login,ids)
def get(c,path):
    r=c.get(path); check("GET "+path, r.status_code==200); return r.data.decode()
def post(c,path,**data):
    return c.post(path,data={"csrf_token":csrf_of(c.get("/").data),**data})
h=get(lead,"/")
check("Dashboard before menu", h.index("<h1>MyRF") < h.index("RF-One modules"))
check("Own position and project appear", "Kitchen Lead" in h and "Project stock" in h)
check("Unauthorized module omitted", 'href="/projects"' not in h and 'href="/management/control"' not in h)
h=get(ceo,"/")
check("Existing project menu linked once", h.count('href="/projects"')==1)
check("Control requires permission", lead.get("/management/control").status_code==403 and out.get("/management/personal").status_code==403)
check("Remote selected permission enforced", remote.get("/management/team").status_code==403)
check("Who Does What", "Kitchen Lead" in get(remote,"/management/directory"))
check("Private project not leaked", "Project stock" not in get(remote,"/management/personal"))
due=mg.today().isoformat()
assign=dict(owner_employee_id=ids["Lead"][1],title="Private assignment",expected_result="Report stock",verification="Inventory photo",next_action="Count items",due_date=due,reference="LAB-01")
check("CSRF rejected", ceo.post("/management/control/assign",data=assign).status_code==400)
check("Assign", post(ceo,"/management/control/assign",**assign).status_code==302)
with SessionFactory() as db:
    row=db.scalar(select(m.ManagementActivity)); aid=row.id
check("Assignment shown to owner", "Private assignment" in get(lead,"/management/personal"))
check("Not shown to remote", "Private assignment" not in get(remote,"/management/personal"))
check("Other owner cannot update", post(remote,f"/management/activity/{aid}",status="DONE",evidence="fake").status_code==404)
post(lead,f"/management/activity/{aid}",status="BLOCKED",next_action="Call buyer",evidence="Supplier late")
with SessionFactory() as db: check("Blocked requires followup",db.get(m.ManagementActivity,aid).status=="ASSIGNED")
post(lead,f"/management/activity/{aid}",status="BLOCKED",next_action="Call buyer",evidence="Supplier late",followup_date=due)
with SessionFactory() as db:
    check("Block persisted",db.get(m.ManagementActivity,aid).status=="BLOCKED")
    check("Early flag auditable", db.scalar(select(m.ManagementActivityEvent).where(m.ManagementActivityEvent.action=="BLOCKED")).detail["before_deadline"])
check("Block routed to CEO", "Blocked activity: Private assignment" in get(ceo,"/"))
post(lead,f"/management/activity/{aid}",status="DONE")
with SessionFactory() as db: check("Done requires evidence",db.get(m.ManagementActivity,aid).status=="BLOCKED")
post(lead,f"/management/activity/{aid}",status="DONE",evidence="Photo received")
check("Owner cannot verify",post(lead,f"/management/control/verify/{aid}").status_code==403)
post(ceo,f"/management/control/verify/{aid}")
with SessionFactory() as db: check("Verified by CEO",db.get(m.ManagementActivity,aid).verified_by_account_id==ids["CEO"][0])
check("Control shows audit and reference", "LAB-01" in get(ceo,"/management/control"))
check("Team does not reveal private assignment", "Private assignment" not in get(lead,"/management/team"))
check("Other owner cannot update project",post(remote,f"/management/project-progress/{task_id}",percent=80).status_code==404)
post(lead,f"/management/project-progress/{task_id}",percent=75)
with SessionFactory() as db: check("Project updated at source",db.get(m.ProjectTask,task_id).percent_complete==75 and len(list(db.scalars(select(m.ManagementActivity))))==1)
post(ceo,"/management/control/routine",ownership_id=own_id,title="Stock routine",expected_result="Count stock",verification="Report",interval_days=1,start_date=due)
get(lead,"/"); get(lead,"/")
with SessionFactory() as db:
    rule=db.scalar(select(m.ManagementRoutine)); rid=rule.id
    rows=list(db.scalars(select(m.ManagementActivity).where(m.ManagementActivity.routine_id==rid)))
    check("Routine generated exactly once",len(rows)==1 and rows[0].owner_employee_id==ids["Lead"][1])
    db.add(m.PositionAssignment(position_id=pos_id,acting_identity_id=ids["Remote"][2],valid_from=datetime.now(UTC)-timedelta(days=1))); db.commit()
with SessionFactory() as db:
    rule=db.get(m.ManagementRoutine,rid)
    gaps=mg.generate_due(db,datetime.now(UTC)+timedelta(days=2))
    check("Ambiguous role never randomly assigned",bool(gaps) and len(list(db.scalars(select(m.ManagementActivity).where(m.ManagementActivity.routine_id==rid))))==1)
post(ceo,f"/management/control/routine/{rid}/pause")
with SessionFactory() as db: check("Pause preserves occurrence and actor", not db.get(m.ManagementRoutine,rid).active and db.get(m.ManagementRoutine,rid).paused_by_account_id==ids["CEO"][0])
# RF1W: AWS staging Decision Log recovered without replacing Management Essential.
# A normal decision requires an identified author and an explicit outcome.
check("Decision Log accessible", "Decision" in get(ceo, "/management/personal/decisions"))
dresp=post(ceo, "/management/personal/decisions", title="Approve synthetic schedule",
    rationale="Lab coverage verified", expected_result="Ready for trial",
    reference="RF1W-DECISION-DEMO", decision_date=due, review_date=due)
check("Decision creation redirects", dresp.status_code==302)
with SessionFactory() as db:
    dr=db.scalar(select(m.ManagementDecision))
    check("Decision Log persisted", dr is not None and dr.title=="Approve synthetic schedule" and dr.author_employee_id==ids["CEO"][1])
    did=dr.id
check("Decision visible with author", "Approve synthetic schedule" in get(ceo, "/management/personal/decisions"))
check("Decision review requires CSRF", ceo.post(f"/management/personal/decisions/{did}/review",data={"actual_result":"Done"}).status_code==400)
rv=post(ceo, f"/management/personal/decisions/{did}/review",
    actual_result="Schedule reviewed", assessment="ACHIEVED")
check("Decision outcome review redirects",rv.status_code==302)
with SessionFactory() as db:
    review=db.scalar(select(m.ManagementDecisionReview))
    check("Decision Log review persisted", review is not None and review.decision_id==did and review.actual_result=="Schedule reviewed")
check("Daily Brief renders", "Daily Brief" in get(ceo, "/management/personal/brief"))

print("Management Essential HTTP collaudo complete.")
