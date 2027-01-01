"""Administration > Employee Directory and Registry departments."""
from __future__ import annotations

from types import SimpleNamespace

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from rfone_data_store import employee_directory as directory
from rfone_data_store import models as m
from rfone_data_store import access_profiles as profiles
from rfone_data_store import rfone_web_session as shared_session


def _employee_groups(rows, locations):
    """Presentation only: an absent source roster never changes RF-One status."""
    by_location = {}
    dismissed = []
    for row in rows:
        employee, links = row["employee"], row["links"]
        if not directory.employee_is_active(employee, links):
            dismissed.append(row)
            continue
        site_ids = row.get("site_ids") or directory.employee_location_ids(employee, links)
        for location_id in site_ids or {None}:
            site_links = [l for l in links if l.location_id == location_id]
            site_link = next((l for l in site_links if l.state == "PRESENT"), site_links[0] if site_links else None)
            by_location.setdefault(location_id, []).append({**row, "site_link": site_link})
    groups = [{"location": locations.get(location_id, SimpleNamespace(id=None, name="Senza sede", timezone=None)), "rows": members} for location_id, members in by_location.items()]
    groups.sort(key=lambda group: (group["location"].name.casefold(), group["location"].id or 0))
    return groups, dismissed


def register_employee_directory_routes(app, *, require_domain_access, SessionFactory,
                                       load_current_account, require_csrf):
    gate = require_domain_access("EMPLOYEES")

    def _context_permissions(db, account):
        administrator = bool(account and (account.is_admin or account.is_owner))
        return {"RFONE_ACCOUNT": administrator, "ACTING_IDENTITY": administrator,
                "TRAINING": shared_session.account_is_domain_admin(db, account, "TRAINING"),
                "CANDIDATE": shared_session.account_is_domain_admin(db, account, "SELECTION"),
                "PROJECT_RESPONSIBLE": shared_session.account_is_domain_admin(db, account, "PROJECTS")}

    def _context_view(db, person_id, permissions):
        records, choices = [], []
        for kind, (model, field, label_field) in directory.CONTEXTS.items():
            if not permissions.get(kind):
                continue
            links = list(db.scalars(select(m.EmployeeContextLink).where(
                getattr(m.EmployeeContextLink, field).is_not(None))))
            by_target = {getattr(link, field): link for link in links}
            for target in db.scalars(select(model).order_by(model.id)):
                if kind == "ACTING_IDENTITY" and target.kind != "HUMAN_USER":
                    continue
                label = f"{getattr(target, label_field) or 'Nome da completare'} · #{target.id}"
                if kind == "PROJECT_RESPONSIBLE":
                    project = db.get(m.Project, target.project_id)
                    label = f"{project.name} · {label}"
                existing = by_target.get(target.id)
                if existing and existing.employee_id == person_id:
                    records.append({"id": existing.id, "kind": kind, "kind_label": directory.CONTEXT_LABELS[kind], "label": label})
                elif existing is None:
                    choices.append({"kind": kind, "kind_label": directory.CONTEXT_LABELS[kind], "id": target.id, "label": label})
        return records, choices

    def can_edit(db, account, employee_id=None):
        editable = profiles.employee_scope_ids(db, account, write=True)
        if editable is None:
            return shared_session.account_is_domain_admin(db, account, "EMPLOYEES")
        if employee_id is None:
            return bool(profiles.registry_companies(db, account, write=True))
        return employee_id in editable

    @app.route("/administration/employees/new", methods=["POST"])
    @gate
    def employee_directory_create():
        require_csrf()
        with SessionFactory() as db:
            account = load_current_account(db)
            if not can_edit(db, account):
                abort(403)
            try:
                person = directory.create_person(db, display_name=request.form.get("display_name", ""),
                    email=request.form.get("email"), phone=request.form.get("phone"), account_id=account.id)
                if profiles.employee_scope_ids(db,account,write=True) is not None:
                    allowed = profiles.registry_companies(db, account, write=True)
                    target = request.form.get("company_id", type=int)
                    if target is None and len(allowed) == 1:
                        target, = allowed
                    if target not in allowed:
                        abort(403)
                    profiles.membership(db, f'employee:{person.id}', target, account.id)
                db.commit()
                return redirect(url_for("employee_directory_detail", employee_id=person.id))
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("employee_directory_home"))

    @app.context_processor
    def clover_waiting_banner():
        """CLOVER_WAIT_BANNER_001 (Shelbi, 14 Dec 2026): a red banner on every page, for everyone who can fix
        it, while a person added in Clover waits in Registry because RF-One could not tell who they are.
        It disappears by itself once the link is made; nothing to dismiss."""
        def waiting():
            try:
                with SessionFactory() as db:
                    account = load_current_account(db)
                    if account is None or not shared_session.account_is_domain_admin(db, account, "EMPLOYEES"):
                        return []
                    if profiles.employee_scope_ids(db, account, write=True) is not None:
                        return []
                    links = [link for link in db.scalars(select(m.EmployeeCloverLink).where(
                        m.EmployeeCloverLink.employee_id.is_(None)).order_by(m.EmployeeCloverLink.id))
                        if directory.pending_requires_review(db, link)]
                    sites = {loc.id: loc.name for loc in db.scalars(select(m.Location))}
                    return [{"name": (link.snapshot or {}).get("name") or link.external_employee_id,
                             "site": sites.get(link.location_id, "")} for link in links]
            except Exception:
                return []   # a banner must never break a page
        return {"clover_waiting": waiting}

    @app.route("/administration/employees")
    @gate
    def employee_directory_home():
        with SessionFactory() as db:
            account = load_current_account(db)
            query = request.args.get("q", "").strip()
            scope_ids=profiles.employee_scope_ids(db,account)
            query_people=directory.canonical_employees().order_by(m.Employee.display_name,m.Employee.id)
            if scope_ids is not None:query_people=query_people.where(m.Employee.id.in_(scope_ids))
            employees=list(db.scalars(query_people))
            all_links = list(db.scalars(select(m.EmployeeCloverLink).order_by(m.EmployeeCloverLink.id)))
            locations = {loc.id: loc for loc in db.scalars(select(m.Location))}
            active_options = {option.id: option for option in directory.employee_options(db)}
            rows = []
            for employee in employees:
                links = [l for l in all_links if l.employee_id == employee.id]
                searchable = [employee.display_name or "", employee.custom_id or "", employee.email or "", employee.phone or ""]
                searchable.extend(str((l.snapshot or {}).get("email") or "") for l in links)
                if query and query.casefold() not in " ".join(searchable).casefold():
                    continue
                conflicts = directory.source_conflicts(links)
                rows.append({"employee": employee, "links": links, "conflicts": conflicts,
                             "site_ids": active_options[employee.id].location_ids if employee.id in active_options else (),
                             "reviewed": directory.is_reviewed(db, employee.id, links),
                             "absence_link_ids": directory.source_absence_link_ids(links)})
            pending = [{"link": l, "candidates": directory.candidates(db, l.snapshot or {})}
                       for l in all_links if directory.pending_requires_review(db, l)]
            if scope_ids is not None:pending=[]
            active_groups, dismissed = _employee_groups(rows, locations)
            from rfone_data_store.dismissed_history import history
            if scope_ids is None:
                last = history(db, {row['employee'].id: None for row in dismissed})
                for row in dismissed:
                    row['last_roles'] = last[row['employee'].id]
            return render_template(
                "employee_directory.html", active_groups=active_groups, dismissed=dismissed,
                pending=pending, locations=locations,
                employees=directory.employee_options(db, include_inactive=True) if scope_ids is None else [], query=query,
                can_manage=can_edit(db, account),
                destinations=list(db.scalars(select(profiles.CompanyContext).where(
                    profiles.CompanyContext.id.in_(profiles.registry_companies(db, account, write=True))
                ))) if profiles.employee_scope_ids(db,account,write=True) is not None else [],
            )

    @app.route("/administration/employees/<int:employee_id>", methods=["GET", "POST"])
    @gate
    def employee_directory_detail(employee_id):
        with SessionFactory() as db:
            canonical_id = directory.resolve_employee_id(db, employee_id)
            if canonical_id != employee_id:
                return redirect(url_for("employee_directory_detail", employee_id=canonical_id))
            employee = db.scalar(select(m.Employee).where(m.Employee.id == employee_id).with_for_update())
            if employee is None:
                abort(404)
            links = list(db.scalars(select(m.EmployeeCloverLink).where(
                m.EmployeeCloverLink.employee_id == employee_id).order_by(m.EmployeeCloverLink.id)))
            account = load_current_account(db)
            scope_ids=profiles.employee_scope_ids(db,account)
            if scope_ids is not None and employee_id not in scope_ids:abort(403)
            if request.method == "POST":
                if not can_edit(db, account, employee_id):
                    abort(403)
                require_csrf()
                try:
                    if request.form.get("action") == "review":
                        # Recheck the exact snapshots rendered to prevent a stale
                        # page acknowledging source changes the user never saw.
                        if request.form.get("fingerprint") != directory.review_fingerprint(links):
                            raise ValueError("Source data changed. Review the current page before confirming.")
                        directory.review(db, employee_id, links, account.id)
                    elif request.form.get("action") == "management":
                        active_text = request.form.get("active", "")
                        if active_text not in ("", "true", "false"):
                            raise ValueError("Invalid internal active state.")
                        directory.update_management(
                            db, employee, display_name=request.form.get("display_name", "").strip(),
                            custom_id=request.form.get("custom_id", "").strip(),
                            email=request.form.get("email"), phone=request.form.get("phone"),
                            active={"": None, "true": True, "false": False}[active_text], account_id=account.id,
                        )
                    elif request.form.get("action") in ("context_link", "context_unlink"):
                        permissions = _context_permissions(db, account)
                        if request.form.get("confirm_identity") != "yes":
                            raise ValueError("Confirm explicitly that this context belongs to the person.")
                        if request.form["action"] == "context_link":
                            kind, raw_target = request.form.get("context_target", "").split(":", 1)
                            if not permissions.get(kind):
                                abort(403)
                            directory.link_context(db, employee_id=employee_id, kind=kind,
                                target_id=int(raw_target), account_id=account.id)
                        else:
                            context_link = db.get(m.EmployeeContextLink, int(request.form.get("context_link_id", "")))
                            if context_link is None or context_link.employee_id != employee_id:
                                abort(404)
                            kind = next(kind for kind, (_, field, _) in directory.CONTEXTS.items()
                                        if getattr(context_link, field) is not None)
                            if not permissions.get(kind):
                                abort(403)
                            directory.unlink_context(db, employee_id=employee_id, link_id=context_link.id, account_id=account.id)
                    elif request.form.get("action") == "consolidate":
                        if request.form.get("confirm_identity") != "yes":
                            raise ValueError("Confirm explicitly that both records are the same person.")
                        target_id = int(request.form.get("target_employee_id", ""))
                        if not can_edit(db, account, target_id):
                            abort(403)
                        directory.consolidate(db, from_employee_id=employee_id,
                                              into_employee_id=target_id, account_id=account.id)
                        db.commit()
                        flash("Identity consolidated; work history and Clover links preserved. Target management values retained.", "info")
                        return redirect(url_for("employee_directory_detail", employee_id=target_id))
                    else:
                        raise ValueError("Unknown employee action.")
                    db.commit()
                    flash("Employee record saved.", "info")
                except (ValueError, IntegrityError) as exc:
                    db.rollback()
                    flash(str(exc) if isinstance(exc, ValueError) else "The record changed concurrently. Reload and retry.", "error")
                else:
                    if request.form.get("action") == "management":
                        from rfone_data_store import clover_role_sync
                        from clover_sync_routes import sync_person_after_save
                        company_ids = clover_role_sync.registry_company_ids(db, employee_id)
                        if profiles.employee_scope_ids(db, account, write=True) is not None:
                            # A site-scoped administrator cannot write to another merchant.
                            company_ids &= profiles.registry_companies(db, account, write=True)
                        if employee.active is False:
                            from clover_sync_routes import tr
                            flash(tr("Registry: person inactive. Clover unchanged: non-destructive deactivation not verified.",
                                     "Registry: persona inattiva. Clover non modificato: disattivazione non distruttiva non verificata."), "info")
                        elif company_ids:
                            sync_person_after_save(db, employee_id, company_ids, account.id)
                return redirect(url_for("employee_directory_detail", employee_id=employee_id))
            can_org = shared_session.account_may_use_domain_item(db, account, "ORGANIZATION", "chart")
            can_compensation = shared_session.account_may_enter_domain(db, account, "COMPENSATION")
            assignments = list(db.execute(select(m.EmployeeAssignment, m.RestaurantRole.name, m.OperationalArea.name)
                .join(m.RestaurantRole, m.RestaurantRole.id == m.EmployeeAssignment.restaurant_role_id)
                .join(m.OperationalArea, m.OperationalArea.id == m.EmployeeAssignment.operational_area_id)
                .where(m.EmployeeAssignment.employee_id == employee_id)
                .order_by(m.EmployeeAssignment.valid_from.desc()))) if can_org else []
            terms = list(db.scalars(select(m.EmployeeCompensationTerm).where(
                m.EmployeeCompensationTerm.employee_id == employee_id).order_by(m.EmployeeCompensationTerm.valid_from.desc()))) if can_compensation else []
            events = list(db.scalars(select(m.EmployeeDirectoryEvent).where(
                or_(m.EmployeeDirectoryEvent.employee_id == employee_id,
                    m.EmployeeDirectoryEvent.link_id.in_([l.id for l in links]))
                ).order_by(m.EmployeeDirectoryEvent.id.desc()).limit(50)))
            locations = {loc.id: loc for loc in db.scalars(select(m.Location))}
            actors = {a.id: shared_session.account_display_name(a) for a in db.scalars(select(m.RFOneAccount).where(
                m.RFOneAccount.id.in_({e.account_id for e in events if e.account_id is not None})))}
            contexts, context_options = _context_view(db, employee_id, _context_permissions(db, account))
            from rfone_data_store.dismissed_history import history
            editable = profiles.employee_scope_ids(db, account, write=True)
            last = history(db, {employee_id: None}) if employee.active is False and scope_ids is None else {}
            return render_template(
                "employee_directory_detail.html", last_roles=last.get(employee_id), contexts=contexts, context_options=context_options, employee=employee, links=links, locations=locations,
                conflicts=directory.source_conflicts(links), reviewed=directory.is_reviewed(db, employee_id, links),
                fingerprint=directory.review_fingerprint(links), assignments=assignments, terms=terms, events=events,
                actors=actors, absence_link_ids=directory.source_absence_link_ids(links),
                has_missing=bool(directory.source_absence_link_ids(links)),
                other_employees=[option for option in directory.employee_options(db, include_inactive=True)
                                 if option.id != employee_id and (editable is None or option.id in editable)],
                can_manage=can_edit(db, account, employee_id),
                can_org=can_org, can_compensation=can_compensation,
            )

    @app.route("/administration/employees/links/<int:link_id>/confirm", methods=["POST"])
    @gate
    def employee_directory_link(link_id):
        require_csrf()
        with SessionFactory() as db:
            account = load_current_account(db)
            if not shared_session.account_is_domain_admin(db, account, "EMPLOYEES"):
                abort(403)
            try:
                if profiles.employee_scope_ids(db, account, write=True) is not None:
                    abort(403)  # Unassigned links are global, hidden from scoped users.
                raw_id = request.form.get("employee_id", "")
                employee = directory.attach_link(
                    db, link_id=link_id, employee_id=int(raw_id) if raw_id else None,
                    create_new=False, account_id=account.id,   # Registry to Clover one-way: never a person from Clover
                )
                db.commit()
                flash("Clover identity linked. To recover pending work records, use Clover Acquisition.", "info")
                return redirect(url_for("employee_directory_home", q=request.form.get("q", "")))
            except (ValueError, IntegrityError) as exc:
                db.rollback()
                flash(str(exc) if isinstance(exc, ValueError) else "The record changed concurrently. Reload and retry.", "error")
                return redirect(url_for("employee_directory_home"))

    @app.route("/administration/employees/departments", methods=["GET", "POST"])
    @gate
    def employee_departments():
        """Anagrafica > Reparti e ruoli (REGISTRY_CLOVER_DEPARTMENTS_001): the central Role/Department table of
        Registry. Clover itself is never modified."""
        from rfone_data_store import registry_departments as departments
        with SessionFactory() as db:
            account = load_current_account(db)
            can_manage = shared_session.account_is_domain_admin(db, account, "EMPLOYEES")
            if request.method == "POST":
                require_csrf()
                if not can_manage:
                    abort(403)
                anchor = request.form.get("return_to", "")
                number = lambda name: int(request.form[name]) if request.form.get(name, "").strip() else None
                try:
                    action = request.form.get("action", "")
                    if action == "map":
                        departments.set_role_mapping(
                            db, restaurant_id=number("restaurant_id"), source=request.form.get("source", ""),
                            original_key=request.form.get("original_key", ""),
                            original_label=request.form.get("original_label"),
                            restaurant_role_id=number("restaurant_role_id"), department_id=number("department_id"),
                            account_id=account.id)
                        flash("Corrispondenza storica salvata.", "info")
                    elif action == "role":
                        role = departments.save_role(db, role_id=number("role_id"), name=request.form.get("name"),
                                                     department_id=number("department_id"), account_id=account.id)
                        anchor = anchor or f"rf-role-{role.id}"
                        flash("Ruolo salvato.", "info")
                    elif action == "department":
                        row = departments.save_department(
                            db, department_id=number("department_id"), name=request.form.get("name"),
                            code=request.form.get("code"), active=request.form.get("active", "1") == "1",
                            account_id=account.id)
                        anchor = anchor or f"department-{row.id}"
                        flash("Reparto salvato.", "info")
                    else:
                        abort(400)
                    db.commit()
                except (ValueError, IntegrityError) as exc:
                    db.rollback()
                    flash(str(exc) if isinstance(exc, ValueError) else "Il dato è cambiato nel frattempo. Ricarica e riprova.", "error")
                return redirect(url_for("employee_departments") + (f"#{anchor}" if anchor else ""))
            at = departments.utc_now()
            data = departments.overview(db, at=at)
            installed = departments.available(db)
            people_by_department = {}
            for item in departments.classification(db, at=at):
                if item["department_code"]:
                    people_by_department.setdefault(item["department_code"], set()).add(item["employee_id"])
            return render_template(
                "employee_departments.html", data=data, installed=installed, can_manage=can_manage,
                departments=list(db.scalars(select(m.RegistryDepartment).order_by(m.RegistryDepartment.name))) if installed else [],
                rf_roles=[r for r in db.scalars(select(m.RestaurantRole).order_by(m.RestaurantRole.name)) if r.active is not False],
                areas={a.id: a for a in db.scalars(select(m.OperationalArea))},
                accounts={a.id: a.display_name for a in db.scalars(select(m.RFOneAccount))},
                people_by_department={code: len(people) for code, people in people_by_department.items()})
