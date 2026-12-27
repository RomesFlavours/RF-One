"""MyRF schedule reads and updates the original source assignment, with explicit authorization."""
from datetime import UTC, date, datetime
import os
from zoneinfo import ZoneInfo

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import (Column, Date, DateTime, Integer, MetaData, String, Table,
                        and_, delete, inspect, select, text)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

SOURCES = ("MANAGEMENT", "PROJECT", "TRAINING")
LOCAL_ZONE = ZoneInfo("America/New_York")
def validate_date(raw):
    value = (raw or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("Use a valid scheduled execution date.") from None


def _person_id(db, account):
    from rfone_data_store import employee_directory
    try:
        return employee_directory.context_person_id(db, "RFONE_ACCOUNT", account.id)
    except ValueError:
        return None



def canonical_items(db, account):
    """Read only confirmed assigned work with the source module's permission."""
    from rfone_data_store import models as m
    from rfone_data_store import management_service as mg
    from rfone_data_store import rfone_web_session as access
    from rfone_data_store.training import service as training
    from training_integration import check_training_authorization

    items = []
    person = _person_id(db, account)
    if person is not None and access.account_may_use_domain_item(
            db, account, "MANAGEMENT", "personal"):
        if inspect(db.get_bind()).has_table("management_activities"):
            for row in mg.activity_rows(db, account):
                items.append(dict(source="MANAGEMENT", id=row.id, title=row.title,
                                  due=row.due_date, status=row.status,
                                  link="/management/personal#activity-" + str(row.id)))
    project_access = access.account_may_enter_domain(db, account, "PROJECTS")
    personal_access = access.account_may_use_domain_item(db, account, "MANAGEMENT", "personal")
    if person is not None and (project_access or personal_access):
        assigned = list(mg.personal_projects(db, account))
        own_titles = {t.id:t.title for t, _, _ in assigned}
        parents = {t.parent_task_id for t, _, _ in assigned}
        for task, project, due in assigned:
            items.append(dict(source="PROJECT", id=task.id, title=task.title, due=due,
                              project=project.name, parent=own_titles.get(task.parent_task_id),
                              group=task.id in parents, baseline=task.planned_start_date,
                              status=str(task.percent_complete) + "% completed",
                              link=("/projects/" + str(project.id)) if project_access else ("/management/personal#project-" + str(task.id))))

    # Reuse Training's canonical sign-in / implicit trainer authorization,
    # rather than inventing new rights based on a name or display-only role.
    authorized = check_training_authorization(db, account).training_account
    if authorized is None:
        return items
    courses = db.scalars(
        select(m.TrainingAssignment)
        .join(m.TrainingNeed, m.TrainingAssignment.need_id == m.TrainingNeed.id)
        .join(m.RFOneTrainingIdentityLink,
              m.TrainingNeed.student_account_id == m.RFOneTrainingIdentityLink.training_account_id)
        .where(m.RFOneTrainingIdentityLink.rfone_account_id == account.id,
               m.TrainingNeed.student_account_id == authorized.id)
        .order_by(m.TrainingAssignment.id)
    ).all()
    for course in courses:
        state = training.assignment_status(db, course)
        if state == training.ASSIGNMENT_COMPLETED:
            continue
        items.append(dict(source="TRAINING", id=course.id, title=course.pill.title,
                          due=None, status=state.replace("_", " ").title(),
                          link="/training/assignments/" + str(course.id)))
    return items


def oversight_counts(db, account):
    """Owner oversight read-only totals, never mixed with the personal calendar.

    Uses the same Management Control authorization as the canonical module;
    Managers/Employees do not get other people's assignments.
    """
    from sqlalchemy import func
    from rfone_data_store import models as m, rfone_web_session as access

    if not getattr(account, "is_owner", False):
        return None
    # Management Control requires both admin authority and the control item.
    if not (access.account_is_domain_admin(db, account, "MANAGEMENT")
            and access.account_may_use_domain_item(db, account, "MANAGEMENT", "control")):
        return None

    values = {"team_activities": 0, "unassigned_project_tasks": None,
              "training_assignments": None}
    if inspect(db.get_bind()).has_table("management_activities"):
        values["team_activities"] = db.execute(text(
            "SELECT COUNT(*) FROM management_activities "
            "WHERE status IN ('ASSIGNED','IN_PROGRESS','WAITING','BLOCKED')"
        )).scalar_one()

    if access.account_may_enter_domain(db, account, "PROJECTS"):
        values["unassigned_project_tasks"] = db.scalar(
            select(func.count()).select_from(m.ProjectTask).where(
                m.ProjectTask.percent_complete < 100,
                m.ProjectTask.responsible_id.is_(None)))
    if access.account_may_enter_domain(db, account, "TRAINING"):
        values["training_assignments"] = db.scalar(select(func.count()).select_from(m.TrainingAssignment))
    return values


def attach_schedule(db, account, items):
    from sqlalchemy import bindparam
    native = {}
    for source, table in (("MANAGEMENT", "management_activities"), ("PROJECT", "project_task"), ("TRAINING", "training_assignments")):
        ids = [item["id"] for item in items if item["source"] == source]
        if not ids or "scheduled_date" not in {c["name"] for c in inspect(db.get_bind()).get_columns(table)}:
            continue
        rows = db.execute(text("SELECT id, scheduled_date FROM " + table + " WHERE id IN :ids")
                          .bindparams(bindparam("ids", expanding=True)), {"ids": ids})
        native.update({(source, r.id): date.fromisoformat(r.scheduled_date) if isinstance(r.scheduled_date, str) else r.scheduled_date for r in rows if r.scheduled_date is not None})
    result = []
    today = datetime.now(LOCAL_ZONE).date()
    for item in items:
        item = dict(item)
        key = (item["source"], item["id"])
        item["scheduled_date"] = native.get(key)
        item["late"] = bool(item["due"] and item["due"] < today)
        result.append(item)
    return sorted(result, key=lambda i: (
        i["scheduled_date"] is None,
        i["scheduled_date"] or date.max,
        i["source"], i["title"].casefold(), i["id"]))



def summarize_work(items, *, day=None):
    """Separate scheduled execution from deadlines, with no copied source records."""
    day = day or datetime.now(LOCAL_ZONE).date()
    planned_today = [i for i in items if i.get("scheduled_date") == day]
    scheduled_late = [i for i in items
                      if i.get("scheduled_date") is not None and i["scheduled_date"] < day]
    due_today = [i for i in items if i.get("due") == day]
    due_late = [i for i in items if i.get("due") is not None and i["due"] < day]
    needs_date = [i for i in items if i.get("scheduled_date") is None]
    urgent = {}
    for batch in (due_late, scheduled_late, planned_today, due_today):
        for i in batch:
            urgent[(i["source"], i["id"])] = i
    ordered = sorted(
        urgent.values(),
        key=lambda i: (
            not (i.get("due") is not None and i["due"] < day),
            not (i.get("scheduled_date") is not None and i["scheduled_date"] < day),
            i.get("scheduled_date") or i.get("due") or date.max,
            i["title"].casefold(),
        ))
    future = sorted((i for i in items if (i['source'],i['id']) not in urgent
                     and i.get('scheduled_date') and i['scheduled_date'] > day),
                    key=lambda i:(i['scheduled_date'],i['source'],i['id']))
    return {
        "myrf_future": future,
        "myrf_work_total": len(items),
        "myrf_scheduled_today": planned_today,
        "myrf_schedule_late": scheduled_late,
        "myrf_deadline_today": due_today,
        "myrf_deadline_late": due_late,
        "myrf_needs_schedule": needs_date,
        "myrf_agenda_actions": ordered,
    }



def persist_choice(db, account_id, source, source_id, value):
    """Typed source-owned Scheduled Date update (not generic dynamic SQL).

    The request route already locks the row and rechecks ownership. The task,
    deadline, state, progress, course completion and historical record remain
    untouched. This uses the exact native source model of the current stage.
    """
    from rfone_data_store import models as m

    models = {
        "MANAGEMENT": m.ManagementActivity,
        "PROJECT": m.ProjectTask,
        "TRAINING": m.TrainingAssignment,
    }
    cls = models.get(source)
    if cls is None or source_id <= 0:
        raise ValueError("Invalid source assignment.")
    row = db.get(cls, source_id)
    if row is None:
        raise ValueError("Source assignment not found.")
    if not hasattr(row, "scheduled_date"):
        raise ValueError("Source module does not support scheduled execution.")
    row.scheduled_date = value
    db.flush()


def project_audit(db,account):
    from rfone_data_store import rfone_web_session as access
    if not (account.is_owner and access.account_is_domain_admin(db,account,'MANAGEMENT')
            and access.account_may_use_domain_item(db,account,'MANAGEMENT','control')
            and access.account_may_enter_domain(db,account,'PROJECTS')):
        return []
    return db.execute(text("""
        SELECT p.name,p.id, count(*) AS total,
        count(*) FILTER (WHERE t.scheduled_date IS NULL) AS missing,
        count(*) FILTER (WHERE EXISTS (SELECT 1 FROM project_task c WHERE c.parent_task_id=t.id)) AS parents,
        count(*) FILTER (WHERE t.percent_complete=0) AS untouched,
        min(t.planned_start_date) AS first_start,
        max(t.planned_start_date+t.planned_duration_days-1) AS last_end
        FROM project_task t JOIN project_chapter ch ON ch.id=t.chapter_id
        JOIN project p ON p.id=ch.project_id
        WHERE t.percent_complete<100
        GROUP BY p.id,p.name ORDER BY p.name
    """)).mappings().all()


def register_myrf_schedule_panel(app, *, session_factory, require_login,
                                 load_current_account, require_csrf):

    from flask import current_app
    from management_routes import management_published


    @app.context_processor
    def myrf_schedule_home_preview():
        """Use exactly one authorized work feed for MyRF and Daily Brief."""
        from flask import current_app
        from management_routes import management_published

        if not management_published(current_app) or request.path not in (
                "/", "/myrf/staging", "/management/personal/brief",
                "/management/control/brief"):
            return {}
        with session_factory() as db:
            account = load_current_account(db)
            if account is None:
                return {"myrf_schedule_items": [], "myrf_schedule_count": 0,
                        **summarize_work([])}
            from myrf_connected_sources import modules_for_user
            items = attach_schedule(db, account, canonical_items(db, account))
            return {"myrf_schedule_items": items[:4],
                    "myrf_project_audit":project_audit(db,account) if request.path=='/myrf/staging' else [],
                    "myrf_schedule_count": len(items),
                    "myrf_connected_modules": modules_for_user(db, account, app, items),
                    **summarize_work(items)}

    @app.get("/myrf/schedule")
    @require_login
    def myrf_schedule_home():
        if not management_published(current_app): abort(404)
        with session_factory() as db:
            account = load_current_account(db)
            if account is None:
                abort(401)
            items = attach_schedule(db, account, canonical_items(db, account))
            buckets = summarize_work(items)
            views = {'overdue':'myrf_deadline_late','today':'myrf_deadline_today',
                     'planned':'myrf_scheduled_today','unscheduled':'myrf_needs_schedule',
                     'agenda':'myrf_agenda_actions','upcoming':'myrf_future'}
            view=request.args.get('view','')
            if view and view not in views: abort(400)
            if view: items=buckets[views[view]]
            return render_template("myrf_schedule.html", view=view,
                items=items, overview=oversight_counts(db, account),
                today=datetime.now(LOCAL_ZONE).date())

    @app.post("/myrf/schedule")
    @require_login
    def myrf_schedule_save():
        if not management_published(current_app): abort(404)
        require_csrf()
        with session_factory() as db:
            account = load_current_account(db)
            if account is None:
                abort(401)
            source = request.form.get("source", "").upper()
            try:
                source_id = int(request.form.get("source_id", ""))
            except (TypeError, ValueError):
                abort(400)
            tables = {"MANAGEMENT": "management_activities", "PROJECT": "project_task", "TRAINING": "training_assignments"}
            if source not in tables: abort(404)
            def owns_source():
                return (source, source_id) in {
                    (item["source"], item["id"]) for item in canonical_items(db, account)
                }
            if not owns_source():
                abort(404)  # No locks or edits for unauthorized task IDs.
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SELECT id FROM " + tables[source] + " WHERE id=:id FOR UPDATE"), {"id": source_id})
                db.expire_all()
                if not owns_source():
                    abort(404)  # Recheck after a concurrent source change.
            try:
                choice = validate_date(request.form.get("scheduled_date"))
                persist_choice(db, account.id, source, source_id, choice)
                db.commit()
                flash("Scheduled execution updated.", "info")
            except ValueError as err:
                db.rollback()
                flash(str(err), "error")
        return redirect(url_for("myrf_schedule_home"))
