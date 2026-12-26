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
scheduled=(mg.today()+timedelta(days=1)).isoformat()
assign=dict(owner_employee_id=ids["Lead"][1],title="Private assignment",expected_result="Report stock",verification="Inventory photo",next_action="Count items",due_date=due,scheduled_date=scheduled,reference="LAB-01")
check("CSRF rejected", ceo.post("/management/control/assign",data=assign).status_code==400)
check("Assign", post(ceo,"/management/control/assign",**assign).status_code==302)
with SessionFactory() as db:
    row=db.scalar(select(m.ManagementActivity)); aid=row.id
    check("Scheduled date saved independently of due date",row.scheduled_date.isoformat()==scheduled and row.due_date.isoformat()==due)
check("Assignment shown to owner", "Private assignment" in get(lead,"/management/personal"))
post(lead,f"/management/activity/{aid}/schedule", scheduled_date=(mg.today()+timedelta(days=2)).isoformat())
with SessionFactory() as db:
    act=db.get(m.ManagementActivity,aid)
    check("Scheduled date can change without accepting the activity",
          act.status=="ASSIGNED" and act.due_date.isoformat()==due
          and act.scheduled_date.isoformat()!=(scheduled))
    check("Rescheduling leaves an audit event",
          bool(db.scalar(select(m.ManagementActivityEvent)
              .where(m.ManagementActivityEvent.action=="RESCHEDULED"))))
post(lead,f"/management/activity/{aid}/schedule", scheduled_date=scheduled)
check("Not shown to remote", "Private assignment" not in get(remote,"/management/personal"))
check("Other owner cannot update", post(remote,f"/management/activity/{aid}",status="DONE",evidence="fake").status_code==404)
post(lead,f"/management/activity/{aid}",status="BLOCKED",next_action="Call buyer",evidence="Supplier late")
with SessionFactory() as db: check("Blocked requires followup",db.get(m.ManagementActivity,aid).status=="ASSIGNED")
post(lead,f"/management/activity/{aid}",status="BLOCKED",next_action="Call buyer",evidence="Supplier late",followup_date=due,scheduled_date=scheduled)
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
post(lead,f"/management/project-progress/{task_id}",percent=75,scheduled_date=scheduled)
with SessionFactory() as db:
    task=db.get(m.ProjectTask,task_id)
    check("Project updated at source",task.percent_complete==75 and len(list(db.scalars(select(m.ManagementActivity))))==1)
    check("Project scheduled date is separate from Gantt start",task.scheduled_date.isoformat()==scheduled and task.planned_start_date.isoformat()!=scheduled)
check("My Schedule includes both sources","My Schedule" in get(lead,"/management/personal") and "Project stock" in get(lead,"/management/personal"))
# MyRF Training dates are account-scoped, not accessible by name or another employee.
with SessionFactory() as db:
    actor=m.ActingIdentity(kind="HUMAN_USER",display_name="Training Lead")
    db.add(actor); db.flush()
    trainee=m.TrainingAccount(acting_identity_id=actor.id,username="myrf-scheduled-trainee",
                             role="student",password_hash="test-only")
    db.add(trainee); db.flush()
    db.add(m.RFOneTrainingIdentityLink(rfone_account_id=ids["Lead"][0],training_account_id=trainee.id))
    pill=m.TrainingPill(slug="myrf-scheduled-course",title="Scheduled Server Course",
                        learning_objectives="Demo",content_version=1)
    db.add(pill); db.flush()
    need=m.TrainingNeed(student_account_id=trainee.id,text="Training sample",origin="other",
                        created_by_account_id=trainee.id)
    db.add(need); db.flush()
    course=m.TrainingAssignment(need_id=need.id,pill_id=pill.id,assigned_by_account_id=trainee.id)
    db.add(course); db.flush()
    course_id=course.id
    db.commit()
check("Training course visible on linked MyRF account",
      "Scheduled Server Course" in get(lead,"/management/personal"))
check("Training course inaccessible from another account",
      post(remote,f"/management/training-schedule/{course_id}",scheduled_date=scheduled).status_code==404)
post(lead,f"/management/training-schedule/{course_id}",scheduled_date=scheduled)
with SessionFactory() as db:
    saved=db.get(m.TrainingAssignment,course_id)
    check("Course scheduled independently of actual completion",
          saved.scheduled_date.isoformat()==scheduled and saved.first_opened_at is None)
check("Training course appears in My Schedule","Scheduled Server Course" in get(lead,"/management/personal"))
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
print("Management Essential HTTP collaudo complete.")
