"""Thin HTTP adapters. Existing domain, item and account authorization are authoritative."""
from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select
from rfone_data_store import management_service as mg, models as m, rfone_web_session as access
from rfone_data_store import employee_directory as directory
from rfone_data_store.projects import service as projects


def can_control(db, account):
    return (access.account_may_use_domain_item(db, account, "MANAGEMENT", "control")
            and access.account_is_domain_admin(db, account, "MANAGEMENT"))


def home_dashboard(db, account):
    personal = access.account_may_use_domain_item(db, account, "MANAGEMENT", "personal")
    control = can_control(db, account)
    if personal or control:
        mg.generate_due(db)
        db.commit()
    tasks = mg.activity_rows(db, account) if personal else []
    project_tasks = mg.personal_projects(db, account) if personal else []
    return dict(personal=personal, control=control, identity_ok=mg.person_id(db, account) is not None,
                roles=mg.role_rows(db, account), activities=tasks[:5], projects=project_tasks[:5],
                attention=mg.personal_attention(db, account),
                open_count=len(tasks)+len(project_tasks),
                overdue=sum(t.due_date < mg.today() for t in tasks)+sum(d < mg.today() for _,_,d in project_tasks),
                blocked=sum(t.status == "BLOCKED" for t in tasks),
                team=mg.team_summary(db) if control else [], today=mg.today())


def register_management_routes(app, *, require_domain_access, SessionFactory, require_csrf, load_current_account):
    gate = require_domain_access("MANAGEMENT")

    def require_control(db, account):
        if not can_control(db, account):
            abort(403)

    def own_activity(db, account, activity_id, *, lock=False):
        stmt = select(m.ManagementActivity).where(m.ManagementActivity.id == activity_id)
        row = db.scalar(stmt.with_for_update() if lock else stmt)
        if not row or directory.resolve_employee_id(db, row.owner_employee_id) != mg.person_id(db, account):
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
                identity_ok=mg.person_id(db, account) is not None, today=mg.today())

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
                flash("Activity updated.", "info")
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
            task = db.scalar(select(m.ProjectTask).where(m.ProjectTask.id == task_id).with_for_update())
            if not task or task.responsible_id is None:
                abort(404)
            pid = mg.person_id(db, account)
            if pid is None or directory.context_person_id(db, "PROJECT_RESPONSIBLE", task.responsible_id) != pid:
                abort(404)
            try:
                project_id = db.get(m.ProjectChapter, task.chapter_id).project_id
                projects.update_task_progress(db, project_id, task.id, int(request.form.get("percent", "")))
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
            return render_template("management.html", tab="team", account=load_current_account(db),
                team=mg.team_summary(db))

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
            return render_template("management.html", tab="control", account=account, activities=activities,
                owners=people, owner_names={a.owner_employee_id: mg.person_name(db,a.owner_employee_id) for a in activities},
                routines=list(db.scalars(select(m.ManagementRoutine).order_by(m.ManagementRoutine.id))),
                ownerships=ownerships, gaps=gaps, control_projects=mg.control_projects(db), team=mg.team_summary(db), today=mg.today(),
                audit_names={a.id: a.display_name for a in db.scalars(select(m.RFOneAccount))},
                histories={a.id: list(db.scalars(select(m.ManagementActivityEvent)
                                     .where(m.ManagementActivityEvent.activity_id == a.id)
                                     .order_by(m.ManagementActivityEvent.id))) for a in activities})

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
            row = db.scalar(select(m.ManagementDecision).where(m.ManagementDecision.id == decision_id).with_for_update())
            pid = mg.person_id(db, account)
            if not row or (not control_view and (pid is None or directory.resolve_employee_id(db, row.author_employee_id) != pid)):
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
