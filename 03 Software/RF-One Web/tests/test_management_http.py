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
    r=c.get(path,follow_redirects=True); check("GET "+path, r.status_code==200); return r.data.decode()
def post(c,path,**data):
    return c.post(path,data={"csrf_token":csrf_of(c.get("/").data),**data})
h=get(lead,"/")
check("Dashboard before menu", h.index("<h1>MyRF") < h.index("RF-One modules"))
check("Own position on Home and future project in My Work", "Kitchen Lead" in h and "Project stock" in get(lead,"/myrf/schedule"))
check("Unauthorized module omitted", 'href="/projects"' not in h and 'href="/management/control"' not in h)
h=get(ceo,"/")
check("Existing project menu linked once", h.count('href="/projects"')==1)
check("Control requires permission", lead.get("/management/control").status_code==403 and out.get("/management/personal").status_code==403)
check("Remote selected permission enforced", remote.get("/management/team").status_code==403)
check("Who Does What", "Kitchen Lead" in get(remote,"/management/directory"))
check("Private project not leaked", "Project stock" not in get(remote,"/management/personal"))
due=mg.today().isoformat()
assign=dict(owner_employee_id=ids["Lead"][1],title="Private assignment",expected_result="Report stock",verification="Inventory photo",next_action="Count items",due_date=due,reference="LAB-01",verification_required="1")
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
check("My Work does not duplicate routed Attention already on Home", "Blocked activity: Private assignment" not in get(ceo,"/management/personal"))
check("Remote does not see CEO routed Attention", "Blocked activity: Private assignment" not in get(remote,"/management/personal"))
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
with SessionFactory() as db: check("Progress reason required",db.get(m.ProjectTask,task_id).percent_complete==0)
post(lead,f"/management/project-progress/{task_id}",percent=75,reason="Inventory checked")
with SessionFactory() as db: check("Project updated at source",db.get(m.ProjectTask,task_id).percent_complete==75 and len(list(db.scalars(select(m.ManagementActivity))))==1)
with SessionFactory() as db:
    sig=db.scalar(select(m.OperationalSignature).where(m.OperationalSignature.action=="UPDATE_TASK_PROGRESS",m.OperationalSignature.object_id==str(task_id)))
    check("Shared actor / reason / before-after signature",sig is not None and sig.acting_identity_id==ids["Lead"][2] and sig.reason=="Inventory checked" and sig.before_state=={"percent_complete":0} and sig.after_state=={"percent_complete":75})
post(ceo,"/management/control/routine",ownership_id=own_id,title="Stock routine",expected_result="Count stock",verification="Report",interval_days=1,start_date=due)
get(lead,"/"); get(lead,"/")
with SessionFactory() as db:
    check("GET does not generate routines", not list(db.scalars(select(m.ManagementActivity).where(m.ManagementActivity.routine_id.is_not(None)))))
    mg.generate_due(db); mg.generate_due(db); db.commit()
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
# Operational control is a read-only projection of the existing work records.
# A past checkpoint is a date indicator, not a finding of employee failure.
with SessionFactory() as db:
    day = mg.today()
    task = db.get(m.ProjectTask, task_id)
    task.planned_start_date = day - timedelta(days=5)
    overdue_task_due = projects.planned_end(task.planned_start_date, task.planned_duration_days)
    rows = []
    for title, status, due_date, followup, checkpoint in [
        ("Blocked now", "BLOCKED", day + timedelta(days=2), day, None),
        ("Waiting follow-up", "WAITING", day + timedelta(days=3), day - timedelta(days=1), None),
        ("Late activity", "IN_PROGRESS", day - timedelta(days=1), None, None),
        ("Checkpoint passed", "ASSIGNED", day + timedelta(days=4), None, day - timedelta(days=1)),
        ("Result pending review", "DONE", day - timedelta(days=2), None, None),
    ]:
        row = m.ManagementActivity(owner_employee_id=ids["Lead"][1], title=title, expected_result="Test",
            verification="Evidence", due_date=due_date, status=status, next_action="Test",
            followup_date=followup, checkpoint_date=checkpoint)
        db.add(row); rows.append(row)
    db.flush()
    queue_ids = {r.title: r.id for r in rows}
    before_attention = len(list(db.scalars(select(m.AttentionItem))))
    db.commit()
h=get(ceo,"/management/control")
check("Team Control shows every work row", all(f'id="activity-{qid}"' in h for qid in queue_ids.values()))
check("Follow-up dates and checkpoint facts shown", "Follow-up overdue" in h and "Follow-up today" in h and "Checkpoint date passed" in h)
check("Overdue project remains visible with responsible person", "Project stock" in h and "Lead" in h)
check("Completed result awaits verification, verified history retained", "Result pending review" in h and "Private assignment" in h)
check("No exceptions exposed to ordinary Personal user", lead.get("/management/control").status_code == 403)
h=get(lead,"/")
check("MyRF merges due work in today section", "My Work · Today" in h and "Project stock" in h and "Late activity" in h)
check("MyRF excludes completed activity from upcoming work", "Result pending review" not in h)
check("Team summary does not leak titles", "Waiting follow-up" not in get(lead,"/management/team"))
with SessionFactory() as db:
    q=mg.control_queue(mg.activity_rows(db,closed=True),mg.control_projects(db),mg.today())
    check("Queue counters count each category independently", q["blocked_count"]==1 and q["overdue_count"]==1 and q["followup_count"]==2 and q["overdue_project_count"]==1 and q["review_count"]==1)
    check("Queue read creates no new Attention", len(list(db.scalars(select(m.AttentionItem))))==before_attention)
    row=next(x for x in mg.team_summary(db) if x["name"]=="Lead")
    check("Team aggregates overdue projects and due follow-ups separately", row["late_projects"]==1 and row["followups"]==2)
print("Management Essential HTTP collaudo complete.")

# Decision Log and Daily Brief share existing confirmed identity and item gates.
dform=dict(title="Lab decision", rationale="Simplify stock intake", expected_result="Less duplicate work",
           decision_date=mg.today().isoformat(), review_date=mg.today().isoformat(), reference="LAB-DEC")
check("Decision Log access via existing Personal and Control grants",
      lead.get("/management/personal/decisions").status_code==200 and ceo.get("/management/control/decisions").status_code==200
      and remote.get("/management/control/decisions").status_code==403 and out.get("/management/personal/decisions").status_code==403)
check("Decision CSRF required", lead.post("/management/personal/decisions",data=dform).status_code==400)
bad={**dform,"review_date":(mg.today()-timedelta(days=1)).isoformat()}
lead.post("/management/personal/decisions",data={"csrf_token":csrf_of(lead.get("/").data),**bad})
with SessionFactory() as db: check("Invalid date rejected",not list(db.scalars(select(m.ManagementDecision))))
check("Decision recorded by authenticated author",post(lead,"/management/personal/decisions",**dform).status_code==302)
with SessionFactory() as db:
    dec=db.scalar(select(m.ManagementDecision)); did=dec.id
    check("Decision date, review, rationale, actual identity persisted",dec.author_employee_id==ids["Lead"][1] and dec.author_identity_id==ids["Lead"][2] and dec.rationale==dform["rationale"] and dec.review_date==mg.today())
    sig=db.scalar(select(m.OperationalSignature).where(m.OperationalSignature.action=="RECORD_DECISION",m.OperationalSignature.object_id==str(did)))
    check("Decision recorded via shared signature",sig is not None and sig.acting_identity_id==ids["Lead"][2])
check("Own decision visible, remote decision hidden", "Lab decision" in get(lead,"/management/personal/decisions") and "Lab decision" not in get(remote,"/management/personal/decisions"))
check("Management Control sees decision", "Lab decision" in get(ceo,"/management/control/decisions"))
check("Remote cannot review another decision",post(remote,f"/management/personal/decisions/{did}/review",actual_result="Fake",assessment="Fake").status_code==404)
check("Unauthorized Control review rejected",post(lead,f"/management/control/decisions/{did}/review",actual_result="Fake",assessment="Fake").status_code==403)
h=get(lead,"/management/personal/brief")
check("Personal brief redirects to unified Home and decision review is in My Work", "My Work · Today" in h and "Project stock" in h and "Lab decision" in get(lead,"/myrf/schedule"))
check("Other account brief excludes private decisions and work", "Lab decision" not in get(remote,"/management/personal/brief") and "Blocked now" not in get(remote,"/management/personal/brief"))
check("Control brief redirects to Team Control and Decision Log remains separate", all(x in get(ceo,"/management/control/brief") for x in ["Result pending review","Project stock"]) and "Lab decision" in get(ceo,"/management/control/decisions"))
check("Control brief denied to ordinary user",lead.get("/management/control/brief").status_code==403)
check("Review evidence required",post(lead,f"/management/personal/decisions/{did}/review",actual_result="",assessment="test").status_code==400)
check("First review appended by author",post(lead,f"/management/personal/decisions/{did}/review",actual_result="Fewer forms",assessment="Keep approach",next_review_date=(mg.today()+timedelta(days=7)).isoformat()).status_code==302)
check("Next review no longer due today but retained in My Work","Lab decision" not in get(lead,"/myrf/schedule?view=today") and "Lab decision" in get(lead,"/myrf/schedule"))
check("Second review appended by Control",post(ceo,f"/management/control/decisions/{did}/review",actual_result="Observed consistent results",assessment="Conclude").status_code==302)
with SessionFactory() as db:
    dec=db.get(m.ManagementDecision,did)
    revs=list(db.scalars(select(m.ManagementDecisionReview).where(m.ManagementDecisionReview.decision_id==did).order_by(m.ManagementDecisionReview.id)))
    check("Decision unchanged and outcomes immutable-by-append",dec.rationale==dform["rationale"] and len(revs)==2 and revs[0].actual_result=="Fewer forms" and revs[1].reviewer_identity_id==ids["CEO"][2])
    check("Both reviews carry shared signatures",len(list(db.scalars(select(m.OperationalSignature).where(m.OperationalSignature.action=="REVIEW_DECISION"))))==2)
    before_counts=(len(list(db.scalars(select(m.ManagementDecisionReview)))),len(list(db.scalars(select(m.AttentionItem)))))
get(ceo,"/management/control/brief"); get(lead,"/management/personal/brief")
with SessionFactory() as db: check("Brief reads do not create decisions, reviews or Attention", before_counts==(len(list(db.scalars(select(m.ManagementDecisionReview)))),len(list(db.scalars(select(m.AttentionItem))))))
print("Decision Log and Daily Brief HTTP collaudo complete.")
