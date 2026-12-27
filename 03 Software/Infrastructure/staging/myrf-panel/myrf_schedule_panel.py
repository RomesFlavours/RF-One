"""MyRF personal schedule, an additive presentation-only adapter for RF1W staging.

Reads canonical work at source; owns ONLY the person's chosen execution date.
Does not update Training, Projects, Registry or Management tables.
"""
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
SCHEDULE = Table(
    "myrf_personal_schedule", MetaData(),
    Column("account_id", Integer, primary_key=True),
    Column("source", String(16), primary_key=True),
    Column("source_id", Integer, primary_key=True),
    Column("scheduled_date", Date, nullable=False),
    Column("updated_by_account_id", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


def validate_date(raw):
    value = (raw or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("Use a valid scheduled execution date.") from None


def bootstrap_staging_table(session_factory):
    """Add *one* MyRF-owned table on the isolated staging database.

    Deliberately not an Alembic migration against cross-domain models.
    Runs at app initialization, not per request, and is disabled outside
    the RF1W staging world to prevent accidentally touching production.
    """
    from sqlalchemy.engine.url import make_url
    if os.environ.get("RFONE_STAGING_WORLD_MODE") != "1" or os.environ.get("RFONE_STAGING_MODE") != "management":
        raise RuntimeError("MyRF schedule addon is staging-only")
    pinned = os.environ.get("RFONE_STAGING_DB_HOST", "")
    db_url = os.environ.get("RFONE_DATABASE_URL", "")
    if not pinned or not db_url:
        raise RuntimeError("MyRF staging database guard is not configured")
    parsed = make_url(db_url)
    if parsed.host != pinned or not parsed.database or "rfone-dev" in parsed.host:
        raise RuntimeError("MyRF staging database guard failed")
    with session_factory() as db:
        SCHEDULE.create(db.get_bind(), checkfirst=True)


def _person_id(db, account):
    from rfone_data_store import employee_directory
    try:
        return employee_directory.context_person_id(db, "RFONE_ACCOUNT", account.id)
    except ValueError:
        return None


def canonical_items(db, account):
    """Return *only* explicitly assigned source work for this authenticated account.

    Missing modules simply contribute no items. Never infer identity from
    display names or create imitation tasks in MyRF.
    """
    from rfone_data_store import models as m, employee_directory as directory
    from rfone_data_store.training import service as training
    from rfone_data_store.projects import service as projects

    items = []
    person_id = _person_id(db, account)
    if person_id is not None:
        if inspect(db.get_bind()).has_table("management_activities"):
            rows = db.execute(text(
                "SELECT id,title,due_date,status FROM management_activities "
                "WHERE owner_employee_id=:employee AND "
                "status IN ('ASSIGNED','IN_PROGRESS','WAITING','BLOCKED')"
            ), {"employee": person_id}).mappings()
            for row in rows:
                items.append(dict(source="MANAGEMENT", id=row["id"],
                                  title=row["title"], due=row["due_date"],
                                  status=row["status"], link="/management/personal#activity-" + str(row["id"])))

        # The project-local Responsible must have a confirmed Registry link.
        project_rows = db.execute(
            select(m.ProjectTask, m.ProjectChapter)
            .join(m.ProjectChapter, m.ProjectTask.chapter_id == m.ProjectChapter.id)
            .where(m.ProjectTask.responsible_id.is_not(None),
                   m.ProjectTask.percent_complete < 100)
        )
        for task, chapter in project_rows:
            try:
                assigned_person = directory.context_person_id(
                    db, "PROJECT_RESPONSIBLE", task.responsible_id)
            except ValueError:
                continue
            if assigned_person != person_id:
                continue
            due = projects.planned_end(task.planned_start_date, task.planned_duration_days)
            items.append(dict(source="PROJECT", id=task.id, title=task.title,
                              due=due, status=str(task.percent_complete) + "% completed",
                              link=None))

    course_rows = db.scalars(
        select(m.TrainingAssignment)
        .join(m.TrainingNeed, m.TrainingAssignment.need_id == m.TrainingNeed.id)
        .join(m.RFOneTrainingIdentityLink,
              m.TrainingNeed.student_account_id == m.RFOneTrainingIdentityLink.training_account_id)
        .where(m.RFOneTrainingIdentityLink.rfone_account_id == account.id)
        .order_by(m.TrainingAssignment.id)
    ).all()
    for course in course_rows:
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
              "training_assignments": 0}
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
    values["training_assignments"] = db.scalar(
        select(func.count()).select_from(m.TrainingAssignment))
    return values


def attach_schedule(db, account, items):
    rows = db.execute(
        select(SCHEDULE.c.source, SCHEDULE.c.source_id, SCHEDULE.c.scheduled_date)
        .where(SCHEDULE.c.account_id == account.id)
    ).all()
    scheduled = {(r.source, r.source_id): r.scheduled_date for r in rows}
    result = []
    today = datetime.now(LOCAL_ZONE).date()
    for item in items:
        item = dict(item)
        item["scheduled_date"] = scheduled.get((item["source"], item["id"]))
        item["late"] = bool(item["due"] and item["due"] < today)
        result.append(item)
    return sorted(result, key=lambda i: (
        i["scheduled_date"] is None,
        i["scheduled_date"] or date.max,
        i["source"], i["title"].casefold(), i["id"]))


def persist_choice(db, account_id, source, source_id, value):
    """One row per account and original source item; removing a date deletes it."""
    if source not in SOURCES or source_id <= 0:
        raise ValueError("Invalid task reference.")
    key = dict(account_id=account_id, source=source, source_id=source_id)
    if value is None:
        db.execute(delete(SCHEDULE).where(
            SCHEDULE.c.account_id == account_id,
            SCHEDULE.c.source == source, SCHEDULE.c.source_id == source_id))
        return
    record = dict(**key, scheduled_date=value,
                  updated_by_account_id=account_id, updated_at=datetime.now(UTC))
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        stmt = pg_insert(SCHEDULE).values(**record)
    elif dialect == "sqlite":
        stmt = sqlite_insert(SCHEDULE).values(**record)
    else:
        raise RuntimeError("Unsupported staging database")
    db.execute(stmt.on_conflict_do_update(
        index_elements=["account_id", "source", "source_id"],
        set_={"scheduled_date":record["scheduled_date"],
              "updated_by_account_id":record["updated_by_account_id"],
              "updated_at":record["updated_at"]}))


def register_myrf_schedule_panel(app, *, session_factory, require_login,
                                 load_current_account, require_csrf):
    bootstrap_staging_table(session_factory)

    @app.context_processor
    def myrf_schedule_home_preview():
        """Only the existing role-based MyRF home gets a personal schedule preview.

        Read-only: no extra records are created, and the module catalogue
        remains exclusively owned by the existing RF-One home.
        """
        if request.path != "/myrf/staging":
            return {}
        with session_factory() as db:
            account = load_current_account(db)
            if account is None:
                return {"myrf_schedule_items": [], "myrf_schedule_count": 0}
            items = attach_schedule(db, account, canonical_items(db, account))
            return {"myrf_schedule_items": items[:4],
                    "myrf_schedule_count": len(items)}

    @app.get("/myrf/schedule")
    @require_login
    def myrf_schedule_home():
        with session_factory() as db:
            account = load_current_account(db)
            if account is None:
                abort(401)
            items = attach_schedule(db, account, canonical_items(db, account))
            return render_template("myrf_schedule.html",
                items=items, overview=oversight_counts(db, account),
                today=datetime.now(LOCAL_ZONE).date())

    @app.post("/myrf/schedule")
    @require_login
    def myrf_schedule_save():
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
            owned = {(item["source"], item["id"]) for item in canonical_items(db, account)}
            if (source, source_id) not in owned:
                abort(404)  # Prevents IDOR and editing completed/unassigned tasks.
            try:
                choice = validate_date(request.form.get("scheduled_date"))
                persist_choice(db, account.id, source, source_id, choice)
                db.commit()
                flash("Scheduled execution updated.", "info")
            except ValueError as err:
                db.rollback()
                flash(str(err), "error")
        return redirect(url_for("myrf_schedule_home"))
