"""Thin HTTP adapters. Existing domain, item and account authorization are authoritative."""
from collections import defaultdict
from functools import wraps
from datetime import UTC, datetime
from flask import abort, current_app, flash, redirect, render_template, request, url_for
from sqlalchemy import select
from rfone_data_store import management_service as mg, models as m, rfone_web_session as access
from rfone_data_store import employee_directory as directory, operational_signature_service as signatures
from rfone_data_store.projects import service as projects


def management_published(app):
    mode = app.config.get("RFONE_MYRF_RELEASE_MODE", "released")
    return mode == ("uat" if app.config.get("RFONE_STAGING") else "operational")


def can_control(db, account):
    return (access.account_may_use_domain_item(db, account, "MANAGEMENT", "control")
            and access.account_is_domain_admin(db, account, "MANAGEMENT"))


def organization_manager(db, account):
    """Presentation only: a confirmed occupant of an active reporting position."""
    identities = mg.own_identities(db, account)
    if len(identities) != 1:
        return False
    person = db.get(m.Employee, mg.person_id(db, account))
    if not person or not directory.employee_is_active(person, []):
        return False
    now = datetime.now(UTC)
    assignments = defaultdict(list)
    for row in db.scalars(select(m.PositionAssignment).join(m.Position).where(
            m.Position.is_active, m.PositionAssignment.valid_from <= now,
            (m.PositionAssignment.valid_to.is_(None)) | (m.PositionAssignment.valid_to > now))):
        assignments[row.position_id].append(row.acting_identity_id)
    active = {p.id: p.parent_position_id for p in db.scalars(select(m.Position).where(m.Position.is_active))}
    for pos, owners in assignments.items():
        if owners != [identities[0].id] or pos not in active or pos not in active.values():
            continue
        # Reject cyclic or inactive ancestry rather than inventing a role.
        seen = set()
        cur = pos
        while cur is not None and cur in active and cur not in seen:
            seen.add(cur)
            cur = active[cur]
        if cur is None:
            return True
    return False


def home_dashboard(db, account, *, staging=False, release_only=True, attention_source_ready=True):
    personal = access.account_may_use_domain_item(db, account, "MANAGEMENT", "personal")
    control = can_control(db, account)
    team_access = access.account_may_use_domain_item(db, account, "MANAGEMENT", "team")
    # Presentation only: do not grant authority based on the displayed profile.
    # The dedicated UAT Owner is synthetic and deliberately is not a system owner.
    if account.is_owner or (staging and (account.username == "stage-view-owner" or (account.username == "stage-owner" and control))):
        profile = "Owner"
    elif control or team_access or (staging and account.username == "stage-view-manager") or organization_manager(db, account):
        profile = "Manager"
    else:
        profile = "Employee"
    # Publication gate is independent of authorization. Management is still
    # in acceptance testing; it must not feed normal Home until approved.
    # The explicit UAT mode retains the full Management prototype.
    if release_only:
        pid = mg.person_id(db, account)
        roles = mg.role_rows(db, account) if pid is not None else []
        project_access = pid is not None and access.account_may_enter_domain(db, account, "PROJECTS")
        project_tasks = mg.personal_projects(db, account) if project_access else []
        # Tips is the released producer connected to shared Attention.
        # Do not imply that unintegrated or UAT modules are monitored.
        confirmed_identity = attention_source_ready and pid is not None and len(mg.own_identities(db, account)) == 1
        attention = [item for item in mg.personal_attention(db, account)
                     if item.source_domain == "TIPS"] if confirmed_identity else []
        attention_ready = confirmed_identity and (bool(attention) or access.account_may_enter_domain(db, account, "TIPS"))
        return dict(profile=profile, personal=False, control=False, team_access=False,
                    release_only=True, roles=roles, project_access=project_access,
                    project_tasks=sorted(project_tasks, key=lambda entry: (entry[2], entry[0].id))[:10],
                    project_open_count=len(project_tasks),
                    project_overdue_count=sum(d < mg.today() for _,_,d in project_tasks),
                    attention_ready=attention_ready, attention=attention, today=mg.today())
    if personal or control:
        mg.generate_due(db)
        db.commit()
    tasks = mg.activity_rows(db, account) if personal else []
    project_tasks = mg.personal_projects(db, account) if personal else []
    return dict(release_only=False, profile=profile, personal=personal, control=control, team_access=team_access, identity_ok=mg.person_id(db, account) is not None,
                roles=mg.role_rows(db, account), activities=tasks[:5], projects=project_tasks[:5], upcoming=mg.upcoming_work(tasks, project_tasks),
                attention=mg.personal_attention(db, account) if personal else [],
                open_count=len(tasks)+len(project_tasks),
                overdue=sum(t.due_date < mg.today() for t in tasks)+sum(d < mg.today() for _,_,d in project_tasks),
                blocked=sum(t.status == "BLOCKED" for t in tasks),
                team=mg.team_summary(db) if control else (mg.team_overview(db, account) if team_access else []), today=mg.today())


def register_management_routes(app, *, require_domain_access, SessionFactory, require_csrf, load_current_account):
    domain_gate = require_domain_access("MANAGEMENT")

    def gate(view):
        protected = domain_gate(view)
        @wraps(view)
        def published(*args, **kwargs):
            if not management_published(current_app):
                abort(404)
            return protected(*args, **kwargs)
        return published

    def require_control(db, account):
        if not can_control(db, account):
            abort(403)

    def own_activity(db, account, activity_id, *, lock=False):
        stmt = select(m.ManagementActivity).where(m.ManagementActivity.id == activity_id)
        def authorized(row):
            pid = mg.person_id(db, account)
            return row is not None and pid is not None and directory.resolve_employee_id(db, row.owner_employee_id) == pid
        row = db.scalar(stmt)
        if not authorized(row):
            abort(404)
        if lock:
            row = db.scalar(stmt.with_for_update().execution_options(populate_existing=True))
            if not authorized(row):
                abort(404)
        return row

    @app.get("/management/personal")
    @gate
    def management_personal():
        with SessionFactory() as db:
            account = load_current_account(db)
            mg.generate_due(db)
            db.commit()
            return render_template("management.html", tab="personal", account=account,
                roles=mg.role_rows(db, account), activities=mg.activity_rows(db, account, closed=True),
                project_tasks=mg.personal_projects(db, account, closed=True), attention=mg.personal_attention(db, account),
                identity_ok=mg.person_id(db, account) is not None, control=can_control(db, account), today=mg.today())

    @app.post("/management/activity/<int:activity_id>")
    @gate
    def management_activity_update(activity_id):
        require_csrf()
        with SessionFactory() as db:
            account = load_current_account(db)
            activity = own_activity(db, account, activity_id, lock=True)
            try:
                mg.update_activity(db, activity, account, request.form)
                db.commit()
                flash({"DONE": "Activity marked complete. It now awaits independent verification.",
                       "BLOCKED": "Block reported. Follow-up date saved.",
                       "WAITING": "Waiting status and follow-up saved."}.get(activity.status, "Progress saved."), "info")
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
        return redirect(url_for("management_personal") + f"#activity-{activity_id}")

    @app.post("/management/project-progress/<int:task_id>")
    @gate
    def management_project_progress(task_id):
        require_csrf()
        with SessionFactory() as db:
            account = load_current_account(db)
            # The one confirmed assignee may update only the progress field.
            stmt = select(m.ProjectTask).where(m.ProjectTask.id == task_id)
            def authorized(task):
                pid = mg.person_id(db, account)
                try:
                    return bool(task and task.responsible_id is not None and pid is not None
                                and directory.context_person_id(db, "PROJECT_RESPONSIBLE", task.responsible_id) == pid)
                except ValueError:
                    return False
            task = db.scalar(stmt)
            if not authorized(task):
                abort(404)
            task = db.scalar(stmt.with_for_update().execution_options(populate_existing=True))
            if not authorized(task):
                abort(404)
            try:
                project_id = db.get(m.ProjectChapter, task.chapter_id).project_id
                identities = mg.own_identities(db, account)
                if len(identities) != 1:
                    raise ValueError("Project progress requires one confirmed active Acting Identity. Ask your administrator.")
                reason = mg.required(request.form.get("reason"), "Progress reason / evidence")
                before = task.percent_complete
                projects.update_task_progress(db, project_id, task.id, int(request.form.get("percent", "")))
                if task.percent_complete != before:
                    signatures.record_operational_signature(
                        db, actor=identities[0], action="UPDATE_TASK_PROGRESS", domain="PROJECTS",
                        module="Management", assurance_level=m.NORMAL_AUTHENTICATED_ACTION,
                        scope_type="GLOBAL", scope_id=None, object_type="PROJECT_TASK", object_id=task.id,
                        before_state={"percent_complete": before},
                        after_state={"percent_complete": task.percent_complete},
                        authority_used="MANAGEMENT personal access; confirmed project assignee",
                        reason=reason)
                db.commit()
                flash("Project progress updated in the original project.", "info")
            except (ValueError, projects.ProjectValidationError) as exc:
                db.rollback()
                flash(str(exc), "error")
        return redirect(url_for("management_personal") + f"#project-{task_id}")

    @app.get("/management/directory")
    @gate
    def management_directory():
        with SessionFactory() as db:
            return render_template("management.html", tab="directory", account=load_current_account(db),
                roles=mg.role_rows(db))

    @app.get("/management/team")
    @gate
    def management_team():
        with SessionFactory() as db:
            account = load_current_account(db)
            global_view = can_control(db, account)
            return render_template("management.html", tab="team", account=account,
                global_team=global_view, team=mg.team_summary(db) if global_view else
                mg.team_overview(db, account))

    @app.get("/management/control")
    @gate
    def management_control():
        with SessionFactory() as db:
            account = load_current_account(db)
            require_control(db, account)
            gaps = mg.generate_due(db)
            db.commit()
            activities = mg.activity_rows(db, closed=True)
            people = mg.participants(db)
            ownerships = list(db.scalars(select(m.ProcessOwnership).join(m.Position).where(m.Position.is_active)
                                          .order_by(m.ProcessOwnership.domain, m.ProcessOwnership.process_name)))
            control_projects = mg.control_projects(db)
            day = mg.today()
            histories = defaultdict(list)
            for event in db.scalars(select(m.ManagementActivityEvent).order_by(m.ManagementActivityEvent.id)):
                histories[event.activity_id].append(event)
            viewer_person_id = mg.person_id(db, account)
            verifiable_ids = {a.id for a in activities if viewer_person_id is not None and a.status == "DONE"
                              and not a.verified_at and directory.resolve_employee_id(db, a.owner_employee_id) != viewer_person_id}
            return render_template("management.html", tab="control", viewer_person_id=viewer_person_id, verifiable_ids=verifiable_ids, account=account, activities=activities,
                owners=people, owner_names={a.owner_employee_id: mg.person_name(db,a.owner_employee_id) for a in activities},
                routines=list(db.scalars(select(m.ManagementRoutine).order_by(m.ManagementRoutine.id))),
                ownerships=ownerships, gaps=gaps, control_projects=control_projects, team=mg.team_summary(db), today=day,
                queue=mg.control_queue(activities, control_projects, day),
                audit_names={a.id: a.display_name for a in db.scalars(select(m.RFOneAccount))},
                histories=histories)

    @app.post("/management/control/assign")
    @gate
    def management_assign():
        require_csrf()
        with SessionFactory() as db:
            account = load_current_account(db)
            require_control(db, account)
            try:
                mg.create_activity(db, account, request.form)
                db.commit()
                flash("Activity assigned.", "info")
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
        return redirect(url_for("management_control"))

    @app.post("/management/control/routine")
    @gate
    def management_routine():
        require_csrf()
        with SessionFactory() as db:
            account = load_current_account(db)
            require_control(db, account)
            try:
                mg.create_routine(db, account, request.form)
                mg.generate_due(db)
                db.commit()
                flash("Routine created.", "info")
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
        return redirect(url_for("management_control"))

    @app.post("/management/control/routine/<int:rule_id>/pause")
    @gate
    def management_routine_pause(rule_id):
        require_csrf()
        with SessionFactory() as db:
            account = load_current_account(db)
            require_control(db, account)
            rule = db.scalar(select(m.ManagementRoutine).where(m.ManagementRoutine.id == rule_id).with_for_update())
            if rule is None:
                abort(404)
            if rule.active:
                rule.active = False
                rule.paused_at = mg.datetime.now(mg.UTC)
                rule.paused_by_account_id = account.id
            db.commit()
            flash("Future occurrences paused; existing commitments preserved.", "info")
        return redirect(url_for("management_control") + f"#routine-{rule_id}")

    @app.post("/management/control/verify/<int:activity_id>")
    @gate
    def management_verify(activity_id):
        require_csrf()
        with SessionFactory() as db:
            account = load_current_account(db)
            require_control(db, account)
            activity = db.scalar(select(m.ManagementActivity).where(m.ManagementActivity.id == activity_id).with_for_update())
            if not activity:
                abort(404)
            try:
                mg.verify_activity(db, activity, account)
                db.commit()
                flash("Result independently verified.", "info")
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
        return redirect(url_for("management_control") + f"#activity-{activity_id}")

    @app.route("/management/personal/decisions", methods=["GET", "POST"], defaults={"control_view": False})
    @app.route("/management/control/decisions", methods=["GET", "POST"], defaults={"control_view": True})
    @gate
    def management_decisions(control_view):
        with SessionFactory() as db:
            account = load_current_account(db)
            if control_view:
                require_control(db, account)
            if request.method == "POST":
                require_csrf()
                try:
                    row = mg.record_decision(db, account, request.form)
                    row_id = row.id
                    db.commit()
                    flash("Decision recorded. No external operation was authorized.", "info")
                    return redirect(url_for("management_decisions", control_view=control_view) + f"#decision-{row_id}")
                except ValueError as exc:
                    db.rollback()
                    flash(str(exc), "error")
            day = mg.today()
            rows = mg.decision_rows(db, account, control=control_view)
            names = {a.id: a.display_name for a in db.scalars(select(m.ActingIdentity))}
            return render_template("management_decisions.html", rows=rows, names=names,
                control_view=control_view, today=day, suggested_review=day + mg.timedelta(days=30),
                values=request.form if request.method == "POST" else {},
                identity_ok=mg.person_id(db, account) is not None and len(mg.own_identities(db, account)) == 1)

    @app.post("/management/personal/decisions/<int:decision_id>/review", defaults={"control_view": False})
    @app.post("/management/control/decisions/<int:decision_id>/review", defaults={"control_view": True})
    @gate
    def management_decision_review(decision_id, control_view):
        require_csrf()
        with SessionFactory() as db:
            account = load_current_account(db)
            if control_view:
                require_control(db, account)
            stmt = select(m.ManagementDecision).where(m.ManagementDecision.id == decision_id)
            def authorized(row):
                pid = mg.person_id(db, account)
                return row is not None and (control_view or (pid is not None and directory.resolve_employee_id(db, row.author_employee_id) == pid))
            row = db.scalar(stmt)
            if not authorized(row):
                abort(404)
            row = db.scalar(stmt.with_for_update().execution_options(populate_existing=True))
            if not authorized(row):
                abort(404)
            try:
                mg.record_decision_review(db, row, account, request.form, control=control_view)
                db.commit()
                flash("Outcome recorded. Previous evidence preserved.", "info")
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                day = mg.today()
                return render_template("management_decisions.html", rows=mg.decision_rows(db, account, control=control_view),
                    names={a.id: a.display_name for a in db.scalars(select(m.ActingIdentity))},
                    control_view=control_view, today=day, suggested_review=day + mg.timedelta(days=30),
                    values={}, review_values=request.form, failed_review_id=decision_id,
                    identity_ok=mg.person_id(db, account) is not None and len(mg.own_identities(db, account)) == 1), 400
        return redirect(url_for("management_decisions", control_view=control_view) + f"#decision-{decision_id}")

    @app.get("/management/personal/brief", defaults={"control_view": False})
    @app.get("/management/control/brief", defaults={"control_view": True})
    @gate
    def management_brief(control_view):
        with SessionFactory() as db:
            account = load_current_account(db)
            if control_view:
                require_control(db, account)
            gaps = mg.generate_due(db)
            db.commit()
            return render_template("management_brief.html", brief=mg.daily_brief(db, account, control=control_view),
                control_view=control_view, control=can_control(db, account),
                gaps=gaps if control_view else [])
