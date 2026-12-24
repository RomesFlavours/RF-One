"""MyRF ↔ Project Management: linked identities, legacy names, and completion.

Uses the isolated in-memory fixtures from test_management_http. No AWS access.
"""
from datetime import timedelta

from test_management_http import SessionFactory, m, mg, projects, ids, check, task_id
from sqlalchemy import select

with SessionFactory() as db:
    existing = db.get(m.ProjectTask, task_id)
    chapter = db.get(m.ProjectChapter, existing.chapter_id)
    project_id = chapter.project_id
    legacy = projects.create_responsible(
        db, project_id, name="Remote"
    )  # deliberately NOT linked to Registry
    extra = m.ProjectTask(
        chapter_id=chapter.id,
        responsible_id=legacy.id,
        title="Legacy plain-text Remote — must not leak into MyRF",
        planned_start_date=mg.today(),
        planned_duration_days=3,
        percent_complete=0,
    )
    db.add(extra)
    db.flush()
    legacy_id = extra.id
    db.commit()

with SessionFactory() as db:
    lead = db.get(m.RFOneAccount, ids["Lead"][0])
    remote = db.get(m.RFOneAccount, ids["Remote"][0])
    lead_ids = {t.id for t, _, _ in mg.personal_projects(db, lead)}
    remote_ids = {t.id for t, _, _ in mg.personal_projects(db, remote)}
    check("Linked Registry owner sees own source task", task_id in lead_ids)
    check("Unlinked same-name assignee not inferred", legacy_id not in remote_ids)
    check("Other accounts cannot see linked task", task_id not in remote_ids)
    due = {t.id: d for t, _, d in mg.personal_projects(db, lead)}
    check(
        "Due date calculated from source plan",
        due[task_id] == projects.planned_end(\n            db.get(m.ProjectTask, task_id).planned_start_date,\n            db.get(m.ProjectTask, task_id).planned_duration_days,\n        ),
    )
    projects.update_task_progress(db, project_id, task_id, 100)
    db.commit()

with SessionFactory() as db:
    lead = db.get(m.RFOneAccount, ids["Lead"][0])
    check(
        "Completed task disappears from open MyRF list",
        task_id not in {t.id for t, _, _ in mg.personal_projects(db, lead)},
    )
    check(
        "Completed task stays in original project",
        db.get(m.ProjectTask, task_id).percent_complete == 100,
    )
print("MYRF_PROJECTS_REGISTRY_CONTRACT_PASS", flush=True)
