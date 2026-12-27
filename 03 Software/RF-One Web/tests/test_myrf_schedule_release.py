from test_management_http import *
from sqlalchemy import text
from datetime import date,timedelta
with SessionFactory() as db:
    owner=db.get(m.RFOneAccount,ids["CEO"][0]);owner.is_owner=True;owner.is_admin=True
    db.commit()
check("Owner profile", "MyRF - Owner" in get(ceo,"/"))
check("Manager profile","MyRF - Manager" in get(lead,"/"))
check("Employee profile","MyRF - Employee" in get(remote,"/"))
check("Owner control center only", "/control-center" in get(ceo,"/") and "/control-center" not in get(remote,"/"))
with SessionFactory() as db:
    a=mg.create_activity(db,db.get(m.RFOneAccount,ids["CEO"][0]),dict(owner_employee_id=ids["Lead"][1],title="Schedule native demo",expected_result="One result",verification="Evidence",next_action="Do work",due_date=(mg.today()+timedelta(days=5)).isoformat()))
    db.flush();aid2=a.id;db.commit()
h=get(lead,"/myrf/schedule");check("Assigned schedule visible", "Schedule native demo" in h)
check("Other employee schedule denied",post(remote,"/myrf/schedule",source="MANAGEMENT",source_id=aid2,scheduled_date="2027-01-02").status_code==404)
check("Authorized native date save",post(lead,"/myrf/schedule",source="MANAGEMENT",source_id=aid2,scheduled_date="2027-01-02").status_code==302)
with SessionFactory() as db:
    a=db.get(m.ManagementActivity,aid2);check("Source planned date persisted distinct from deadline",a.scheduled_date==date(2027,1,2) and a.due_date!=a.scheduled_date)
check("CSRF rejected for schedule",lead.post("/myrf/schedule",data={"source":"MANAGEMENT","source_id":aid2}).status_code==400)
print("MYRF_RELEASE_TEST_PASS")
from myrf_schedule_panel import summarize_work
with SessionFactory() as db:
    task = db.get(m.ProjectTask, task_id)
    task.percent_complete = 0
    db.commit()
check("Personal project scheduled without global project access",
      "Project stock" in get(lead, "/myrf/schedule"))
check("Unassigned project cannot be rescheduled",
      post(remote, "/myrf/schedule", source="PROJECT", source_id=task_id, scheduled_date="2027-01-03").status_code == 404)
check("Personal project date saved",
      post(lead, "/myrf/schedule", source="PROJECT", source_id=task_id, scheduled_date="2027-01-03").status_code == 302)
with SessionFactory() as db:
    task = db.get(m.ProjectTask, task_id)
    check("Project date saved natively", task.scheduled_date == date(2027, 1, 3))
check("Unified agenda on Home", "My Work · Today" in get(lead, "/"))
check("Unified agenda on Daily Brief", "My scheduled execution and due work" in get(lead, "/management/personal/brief"))
day = date(2026, 12, 27)
summary = summarize_work([dict(source="PROJECT",id=1,title="A",scheduled_date=day,due=day),
                          dict(source="TRAINING",id=2,title="B",scheduled_date=None,due=None)], day=day)
check("Execution/deadline counts are separate without duplicating tasks",
      len(summary["myrf_scheduled_today"]) == len(summary["myrf_deadline_today"]) == len(summary["myrf_agenda_actions"]) == len(summary["myrf_needs_schedule"]) == 1)
print("UNIFIED_FLOW_PASS")
