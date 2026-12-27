"""RF-One Web — Compensation V1 (manual Payroll Handoff).

Replaces the provisional "Compensation — Work in progress" page with the
operational V1 flow the Compensation functional specification and this
task describe: prepare compensation data, review/correct/approve it,
produce a manual export view for a human operator to communicate to the
Payroll Provider, record that communication, record the Provider's
returned result, and reconcile.

Every route below calls straight into the existing `rfone_data_store`
service layer (`payroll_calculation.engine`/`incentives`/`approval`/
`export`/`reconciliation`) — no business logic or validation is duplicated
here (the same services remain usable by a future automated Payroll
Provider connector, unchanged).

Registered from `app.py` via `register_compensation_routes(app, ...)`,
which passes in `require_domain_access`/`SessionFactory`/`load_current_account`/
`require_csrf` explicitly — this module never imports `app.py` itself,
mirroring the `training_integration`-style "pass in collaborators
explicitly" convention already used elsewhere in this application."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Response, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from rfone_data_store.payroll_calculation import terms, preparation

from rfone_data_store import employee_directory, models as m
from rfone_data_store.payroll_calculation import approval as approval_service
from rfone_data_store.payroll_calculation import compensation as compensation_helpers
from rfone_data_store.payroll_calculation import compensation_period as compensation_period_service
from rfone_data_store.payroll_calculation import engine as engine_service
from rfone_data_store.payroll_calculation import export as export_service
from rfone_data_store.payroll_calculation import incentives as incentives_service
from rfone_data_store.payroll_calculation import period_summary as period_summary_service
from rfone_data_store.payroll_calculation import reconciliation as reconciliation_service
from rfone_data_store.payroll_calculation.workweek import WEEKDAY_NAMES
from rfone_data_store.payroll_calculation.worked_time import aware_utc

UTC = timezone.utc

_EARNING_LINE_SLOTS = 3  # static form rows — no JS-driven dynamic add/remove in this shell


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        return None


def _parse_decimal(value: str | None) -> Decimal | None:
    if value is None or not value.strip():
        return None
    try:
        amount = Decimal(value.strip())
        return amount if amount.is_finite() else None
    except InvalidOperation:
        return None


def _optional_money(field):
    raw = request.form.get(field)
    if not raw:
        return None
    amount = _parse_decimal(raw)
    if (amount is None or not amount.is_finite() or amount < 0
            or amount >= 10**10 or amount.as_tuple().exponent < -2):
        raise ValueError("Enter a non-negative amount with up to two decimals.")
    return amount


def _wage_roster(db, entity_id, location, run):
    """Current Registry staff plus anyone with counted work at this site in this run."""
    from rfone_data_store.access_profiles import CompanyContext, CompanyMembership
    from rfone_data_store.payroll_calculation import worked_time
    from rfone_data_store.tips.distribution_engine import business_date_window_utc

    members = (select(CompanyMembership.employee_id)
               .join(CompanyContext, CompanyContext.id == CompanyMembership.company_id)
               .join(m.Restaurant, m.Restaurant.legal_entity_id == CompanyContext.legal_entity_id)
               .join(m.RestaurantLocation, m.RestaurantLocation.restaurant_id == m.Restaurant.id)
               .where(CompanyContext.legal_entity_id == entity_id,
                      CompanyMembership.valid_to.is_(None),
                      m.RestaurantLocation.valid_to.is_(None),
                      m.RestaurantLocation.location_id == location.id))
    active = m.Employee.active.is_not(False) & m.Employee.id.in_(members)
    worked = set()
    if run:
        first, last = compensation_period_service.run_business_dates(run)
        if location.timezone and location.operating_day_cutoff_time is not None:
            start, end = business_date_window_utc(location, first, last)
        else:
            start = datetime.combine(first, datetime.min.time(), tzinfo=UTC)
            end = datetime.combine(last + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
        shifts = worked_time.load_location_shifts(
            db, location_id=location.id, window_start=start, window_end=end)
        worked = {shift.employee_id for shift in worked_time.shifts_in_period(
            shifts, period_start=start, period_end=end)}
    return employee_directory.canonical_employees().where(active | m.Employee.id.in_(worked))


def _registry_functions(db, entity_id, location_id, employee_ids):
    '''Registry's current company roles. A Clover trainee is shown only at its own site.'''
    from rfone_data_store.access_profiles import CompanyContext, CompanyMembership, RoleProfileAssignment
    ids = list(employee_ids)
    if not ids or not location_id or not entity_id:
        return {}
    roles = {}
    rows = db.execute(
        select(CompanyMembership.employee_id, m.RestaurantRole.name)
        .select_from(CompanyMembership)
        .join(CompanyContext, CompanyContext.id == CompanyMembership.company_id)
        .join(RoleProfileAssignment, RoleProfileAssignment.membership_id == CompanyMembership.id)
        .join(m.RestaurantRole, m.RestaurantRole.id == RoleProfileAssignment.role_id)
        .where(CompanyContext.legal_entity_id == entity_id,
               CompanyMembership.employee_id.in_(ids), CompanyMembership.valid_to.is_(None),
               RoleProfileAssignment.valid_to.is_(None)))
    for employee_id, name in rows:
        roles.setdefault(employee_id, set()).add(name)
    link = m.EmployeeCloverLink
    for employee_id, snapshot in db.execute(select(link.employee_id, link.snapshot).where(
            link.employee_id.in_(ids), link.location_id == location_id, link.state == "PRESENT")):
        if not roles.get(employee_id) and any(
                (r.get("name") or "").strip().casefold() in {"trainee", "tainee"}
                for r in (snapshot or {}).get("roles") or []):
            roles[employee_id] = {"Trainee"}
    return {key: sorted(values, key=str.casefold) for key, values in roles.items()}


def _first_clock_dates(db, location, ids):
    """Local calendar day of the first imported Clover punch, independent of run dates."""
    if not ids or not location.timezone:
        return {}
    try:
        zone = ZoneInfo(location.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return {}
    # Match worked_time's site fallback for historical shifts without a location.
    # Legacy Clover imports have no source_system_id.
    shift = m.Shift
    rows = db.execute(
        select(shift.employee_id, func.min(shift.clock_in))
        .join(m.Employee, m.Employee.id == shift.employee_id)
        .outerjoin(m.SourceSystem, m.SourceSystem.id == shift.source_system_id)
        .where(shift.employee_id.in_(ids), shift.clock_in.is_not(None),
               shift.source_system_id.is_(None) | (m.SourceSystem.code == "CLOVER"),
               (shift.location_id == location.id)
               | (shift.location_id.is_(None) & (m.Employee.location_id == location.id)))
        .group_by(shift.employee_id)
    )
    return {key: aware_utc(stamp).astimezone(zone).date().isoformat() for key, stamp in rows}


def _registry_label(options, value):
    if not options:
        raise ValueError("No role assigned in Registry for this location.")
    if len(options) == 1 and not value:
        return options[0]
    if value not in options:
        raise ValueError("Select a current Registry role for this location.")
    return value


def _sites(db, entity_id=None):
    query = (select(m.Restaurant.legal_entity_id, m.Location)
             .select_from(m.Restaurant)
             .join(m.RestaurantLocation, m.RestaurantLocation.restaurant_id == m.Restaurant.id)
             .join(m.Location, m.Location.id == m.RestaurantLocation.location_id)
             .where(m.Restaurant.legal_entity_id.is_not(None)).order_by(m.Location.name))
    if entity_id is not None:
        query = query.where(m.Restaurant.legal_entity_id == entity_id)
    return db.execute(query).unique().all()


def _site_code(name):
    key = name.strip().upper()
    for suffix, city, code in (("MD", "MOUNT DORA", "RFMD"), ("WP", "WINTER PARK", "RFWP")):
        if key in (suffix, city, code) or key.endswith((" - " + suffix, " - " + city)):
            return code
    return name


def _cutoffs(db):
    result = {}
    for entity_id, site in _sites(db):
        cutoff = site.operating_day_cutoff_time
        result.setdefault(entity_id, []).append(dict(
            site=_site_code(site.name), zone=site.timezone,
            time=cutoff.isoformat(timespec="seconds" if cutoff.second else "minutes") if cutoff else None,
        ))
    return result


def register_compensation_routes(
    app, *, require_domain_access, SessionFactory, load_current_account, require_csrf,
):
    gate = require_domain_access("COMPENSATION")

    def _current_account(db):
        account = load_current_account(db)
        if account is None:
            abort(403)
        return account

    def _actor_label(account) -> str:
        return account.display_name or account.username

    # -----------------------------------------------------------------
    # Home — every CompensationPreparationRun, across Legal Entities.
    # -----------------------------------------------------------------

    app.add_template_filter(_site_code, "compensation_site")
    from adp_cost import install as install_adp
    install_adp(app)
    from rfone_data_store.payroll_calculation import terms_ai
    from terms_ai_routes import register
    register(app,gate=gate,SessionFactory=SessionFactory,current_account=_current_account,require_csrf=require_csrf,roster=_wage_roster)


    def _wage_response():
        return request.headers.get("Accept") == "application/json"

    @app.route("/compensation/hourly-wages", methods=["GET", "POST"])
    @gate
    def compensation_wages():
        if request.method == "POST":
            require_csrf()
        with SessionFactory() as db:
            run_id = request.args.get("run_id", type=int)
            run = db.get(m.CompensationPreparationRun, run_id) if run_id else None
            if run_id and not run:
                abort(404)
            sites = _sites(db, run.legal_entity_id if run else None)
            selected = request.args.get("site") or (f"{sites[0][0]}-{sites[0][1].id}" if len(sites) == 1 else "")
            match = next(((eid, loc) for eid, loc in sites if selected == f"{eid}-{loc.id}"), None)
            if selected and not match:
                abort(404)
            entity_id, location = match or (None, None)
            people, rates, functions = [], {}, {}
            if location:
                people = list(db.scalars(_wage_roster(db, entity_id, location, run)
                                        .order_by(m.Employee.display_name, m.Employee.id)))
                functions = _registry_functions(db, entity_id, location.id, [p.id for p in people])
                term = m.EmployeeCompensationTerm
                query = select(term).where(term.legal_entity_id == entity_id,
                                           term.employee_id.in_([person.id for person in people]))
                if run:
                    query = query.where(term.valid_from < run.period_end + timedelta(days=1),
                                        term.valid_to.is_(None) | (term.valid_to > run.period_start))
                else:
                    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
                    query = query.where(term.valid_from <= today, term.valid_to.is_(None) | (term.valid_to > today))
                for rate in db.scalars(query.order_by(term.function_label, term.valid_from)):
                    rates.setdefault(rate.employee_id, []).append(rate)
            if request.method == "POST":
                ids = request.form.getlist("employee_id")
                by_id = {str(person.id): person for person in people}
                if not location or not ids or not set(ids).issubset(by_id) or len(set(ids)) != len(ids):
                    abort(400)
                account = _current_account(db)
                changed = []
                try:
                    for key in sorted(ids, key=int):
                        label, amount, day = [request.form.get(f"{field}_{key}", "").strip()
                                              for field in ("label", "amount", "start")]
                        if not amount and not day:
                            continue
                        person = by_id[key]
                        if not amount:
                            raise ValueError("Enter an hourly rate.")
                        if not _parse_date(day):
                            raise ValueError("Enter the effective date.")
                        label = _registry_label(functions.get(person.id), label)
                        terms.change_term(
                            db, employee_id=person.id, entity_id=entity_id, basis="HOURLY",
                            label=label, amount=amount, start=_parse_date(day), end=None,
                            actor=f"{_actor_label(account)} (account {account.id})",
                            note=f"Hourly wages · {location.name}",
                        )
                        changed.append(key)
                    if changed:
                        db.commit()
                        flash(f"Hourly wages saved: {len(changed)}.", "info")
                        if _wage_response():
                            focus = request.form.get("last_employee")
                            return {"next": url_for("compensation_wages", site=selected, run_id=run_id,
                                                    focus=focus if focus in changed else changed[-1])}
                        return redirect(url_for("compensation_wages", site=selected, run_id=run_id))
                    if _wage_response():
                        return {"error": "Enter a rate and an effective date."}, 422
                    flash("Enter a rate and an effective date.", "error")
                except (ValueError, IntegrityError) as exc:
                    db.rollback()
                    detail = str(exc) if isinstance(exc, ValueError) else "Review existing rates."
                    message = f"{person.display_name}: {detail} No rates saved."
                    if _wage_response():
                        return {"error": message, "row": key}, 422
                    flash(message, "error")
            first_dates = _first_clock_dates(db, location, functions.keys() - rates.keys()) if location else {}
            return render_template("compensation_wages.html", sites=sites, selected=selected,
                                   first_dates=first_dates,
                                   people=people, rates=rates, functions=functions, entity_id=entity_id, run=run,
                                   location=location, entity=db.get(m.LegalEntity, entity_id) if entity_id else None)

    @app.route("/compensation/terms")
    @gate
    def compensation_terms():
        run_id=request.args.get("run_id",type=int)
        with SessionFactory() as db:
            run=db.get(m.CompensationPreparationRun,run_id) if run_id else None
            if run_id and not run:abort(404)
            entity=request.args.get("entity_id",type=int) or (run.legal_entity_id if run else None)
            sites=_sites(db,entity)
            location_id=request.args.get("location_id",type=int)
            match=next(((eid,loc.id) for eid,loc in sites if loc.id==location_id),None)
            if match is None and len(sites)==1:match=(sites[0][0],sites[0][1].id)
            site=request.args.get("site") or (f"{match[0]}-{match[1]}" if match else None)
            if request.args.get("employee_id"):
                # Compatibility: bookmarks, Registry and previous payroll links
                # must open the employee editor rather than the wage roster.
                return redirect(url_for("compensation_terms_legacy", **request.args.to_dict(flat=True)))
            return render_template("compensation_terms_landing.html",run_id=run_id,site=site,location_id=match[1] if match else None)

    @app.route("/compensation/terms/legacy", methods=["GET", "POST"])
    @gate
    def compensation_terms_legacy():
        if request.method == "POST":
            require_csrf()
        with SessionFactory() as db:
            employee_id = request.args.get("employee_id", type=int)
            entity_id = request.args.get("entity_id", type=int)
            run_id = request.args.get("run_id", type=int)
            run = db.get(m.CompensationPreparationRun, run_id) if run_id else None
            if run_id and not run:
                abort(404)
            sites = _sites(db, run.legal_entity_id if run else None)
            site_id = request.args.get("location_id", type=int)
            if "site" in request.args:
                # Switching payroll clears the previous employee and editing context.
                if request.method != "GET":
                    abort(400)
                selected = request.args["site"]
                match = next(((eid, loc.id) for eid, loc in sites
                              if selected == f"{eid}-{loc.id}"), None)
                if not match:
                    abort(404)
                return redirect(url_for("compensation_terms_legacy", entity_id=match[0],
                                        location_id=match[1], run_id=run_id))
            if run and run.legal_entity_id != entity_id:
                abort(404)
            if employee_id and employee_directory.resolve_employee_id(db, employee_id) != employee_id:
                if request.method == "POST":
                    abort(409)
                return redirect(url_for("compensation_terms_legacy", entity_id=entity_id, run_id=run_id,
                                        location_id=site_id,
                                        employee_id=employee_directory.resolve_employee_id(db, employee_id)))
            site_ids = [loc.id for eid, loc in sites if eid == entity_id]
            if "location_id" in request.args and site_id not in site_ids:
                abort(404)
            if not site_id and len(site_ids) == 1:
                site_id = site_ids[0]
            if employee_id and not site_id and request.method == "GET":
                # Registry deep link: infer a site only when it is unambiguous.
                eligible = [(eid, loc.id) for eid, loc in sites
                            if (not entity_id or eid == entity_id) and db.scalar(
                                employee_directory.employees_for_locations([loc.id])
                                .where(m.Employee.id == employee_id))]
                if len(eligible) == 1:
                    entity_id, site_id = eligible[0]
                elif not eligible and entity_id:
                    abort(400)
                else:
                    employee_id = None
            if request.method == "POST" and not (entity_id and site_id and employee_id):
                abort(400)
            if site_id and request.args.get("from_wages") == "1":
                selector = _wage_roster(db, entity_id, db.get(m.Location, site_id), run)
            else:
                selector = employee_directory.employees_for_locations([site_id]) if site_id else None
            employee = db.get(m.Employee, employee_id) if employee_id else None
            if employee_id and entity_id and not db.scalar(selector.where(m.Employee.id == employee_id)):
                abort(400, "Verify this employee’s Registry link to the selected location.")
            entity = db.get(m.LegalEntity, entity_id) if entity_id else None
            role_names = _registry_functions(db, entity_id, site_id, [employee_id]).get(employee_id, []) if employee_id else []
            if (employee_id and not employee) or (entity_id and not entity):
                abort(404)
            if request.method == "POST":
                account = _current_account(db)
                form = request.form
                try:
                    end = _parse_date(form.get("end"))
                    if form.get("end") and not end:
                        raise ValueError("Invalid end date.")
                    action = form.get("action")
                    previous = form.get("previous_id", type=int)
                    if action not in ("new", "change", "close") or bool(previous) != (action != "new"):
                        raise ValueError("Invalid term selection.")
                    terms.change_term(
                        db, employee_id=employee_id, entity_id=entity_id,
                        label=_registry_label(role_names, form.get("label", "")) if action == "new" else "",
                        basis=form.get("basis"),
                        amount=form.get("amount", "").strip(), start=_parse_date(form.get("start")),
                        end=end, actor=f"{_actor_label(account)} (account {account.id})",
                        note=form.get("note", ""), previous_id=previous, close=action == "close",
                    )
                    db.commit()
                    flash("Term saved. Review affected open runs before approval.", "info")
                    if request.args.get("from_wages") == "1":
                        destination = url_for("compensation_wages", site=f"{entity_id}-{site_id}",
                                              run_id=run_id, focus=employee_id)
                    else:
                        destination = url_for("compensation_terms_legacy", employee_id=employee_id,
                                              entity_id=entity_id, location_id=site_id, run_id=run_id)
                    return {"next": destination} if _wage_response() else redirect(destination)
                except (ValueError, IntegrityError) as exc:
                    db.rollback()
                    message = str(exc) if isinstance(exc, ValueError) else "Term already changed. Refresh history."
                    if _wage_response():
                        return {"error": message}, 422
                    flash(message, "error")
            history = db.scalars(select(m.EmployeeCompensationTerm).where(
                m.EmployeeCompensationTerm.employee_id == employee_id,
                m.EmployeeCompensationTerm.legal_entity_id == entity_id,
            ).order_by(m.EmployeeCompensationTerm.valid_from.desc())) if employee and entity else []
            return render_template(
                "compensation_terms.html", employee=employee, entity=entity, run=run, history=list(history),
                site_id=site_id, sites=sites, role_names=role_names,
                employees=db.scalars(selector.order_by(m.Employee.display_name, m.Employee.id))
                if site_id else [],
            )

    @app.route("/compensation")
    @gate
    def compensation_home():
        with SessionFactory() as db:
            runs = db.scalars(
                select(m.CompensationPreparationRun).order_by(
                    m.CompensationPreparationRun.period_start.desc(),
                    m.CompensationPreparationRun.id.desc(),
                )
            ).all()
            legal_entities = {le.id: le for le in db.scalars(select(m.LegalEntity)).all()}
            snapshot_by_run = {
                s.compensation_preparation_run_id: s
                for s in db.scalars(select(m.ApprovedCompensationSnapshot)).all()
            }
            return render_template(
                "compensation_home.html", runs=runs, legal_entities=legal_entities,
                snapshot_by_run=snapshot_by_run,
            )

    # -----------------------------------------------------------------
    # Period Summary (COMPENSATION_PERIOD_SUMMARY_001) — read-only: hours,
    # hours above 40 per Workweek, FINAL Tips + Gratuity, Bonus (to be
    # defined), per Employee, for one Location and a Business Date range.
    # All logic lives in `payroll_calculation.period_summary`.
    # -----------------------------------------------------------------

    @app.route("/compensation/period-summary")
    @gate
    def compensation_period_summary():
        with SessionFactory() as db:
            locations = period_summary_service.summary_locations(db)
            location_id = request.args.get("location_id", type=int)
            if location_id is None and len(locations) == 1:
                location_id = locations[0].id
            first = _parse_date(request.args.get("first_business_date"))
            last = _parse_date(request.args.get("last_business_date"))

            summary = None
            if request.args.get("first_business_date") or request.args.get("last_business_date"):
                if location_id is None or first is None or last is None:
                    flash("Location, first and last Business Date are required.", "error")
                elif last < first:
                    flash("The last Business Date cannot be before the first.", "error")
                elif location_id not in {loc.id for loc in locations}:
                    flash("Unknown Location.", "error")
                else:
                    summary = period_summary_service.build_period_summary(
                        db, location_id=location_id,
                        first_business_date=first.date(), last_business_date=last.date(), period_aligned=True,
                    )

            return render_template(
                "compensation_period_summary.html", locations=locations,
                location_id=location_id, first=first.date() if first else None,
                last=last.date() if last else None, summary=summary,
                weekday_names=WEEKDAY_NAMES, TIPS_AVAILABLE=period_summary_service.TIPS_AVAILABLE,
                overtime_threshold=period_summary_service.OVERTIME_WEEKLY_THRESHOLD_HOURS,
            )

    # -----------------------------------------------------------------
    # Create a CompensationPreparationRun (Legal Entity + period).
    # -----------------------------------------------------------------

    @app.route("/compensation/runs/new", methods=["GET", "POST"])
    @gate
    def compensation_run_new():
        with SessionFactory() as db:
            legal_entities = db.scalars(
                select(m.LegalEntity).where(m.LegalEntity.status == "ACTIVE")
                .order_by(m.LegalEntity.legal_name)
            ).all()

            if request.method == "POST":
                require_csrf()
                legal_entity_id = request.form.get("legal_entity_id", type=int)
                period_start = _parse_date(request.form.get("period_start"))
                period_end = _parse_date(request.form.get("period_end"))

                if not legal_entity_id or period_start is None or period_end is None:
                    flash("Legal Entity, period start and period end are required.", "error")
                    return render_template("compensation_run_new.html", legal_entities=legal_entities, cutoffs=_cutoffs(db)), 400
                if period_end < period_start:
                    flash("Period end cannot be before period start.", "error")
                    return render_template("compensation_run_new.html", legal_entities=legal_entities, cutoffs=_cutoffs(db)), 400

                run = engine_service.create_calculation_run(
                    db, legal_entity_id=legal_entity_id, period_start=period_start, period_end=period_end,
                )
                db.commit()
                flash("Compensation preparation run created.", "info")
                return redirect(url_for("compensation_run_detail", run_id=run.id))

            return render_template("compensation_run_new.html", legal_entities=legal_entities, cutoffs=_cutoffs(db))

    # -----------------------------------------------------------------
    # Run detail — prepare, review, correct, mark calculated, approve.
    # -----------------------------------------------------------------

    @app.route("/compensation/runs/<int:run_id>")
    @gate
    def compensation_run_detail(run_id: int):
        with SessionFactory() as db:
            run = db.get(m.CompensationPreparationRun, run_id)
            if run is None:
                abort(404)
            legal_entity = db.get(m.LegalEntity, run.legal_entity_id)

            # Who is in the run: every Employee with Shifts in the period at a
            # Location of this Legal Entity (`compensation_period`). A
            # Compensation Term is only the source of the wage — never a
            # condition for appearing here.
            run_hours = compensation_period_service.build_run_hours(db, run)
            calculations = db.scalars(
                select(m.EmployeePayrollCalculation).where(
                    m.EmployeePayrollCalculation.calculation_run_id == run.id
                )
            ).all()
            calc_by_employee = {c.employee_id: c for c in calculations}

            employee_rows = []
            for person in run_hours.rows:
                contributions = incentives_service.list_incentive_contributions(
                    db, calculation_run_id=run.id, employee_id=person.employee_id,
                )
                employee_rows.append({
                    "person": person,
                    "employee_id": person.employee_id,
                    "display_name": person.display_name,
                    "terms": person.hourly_terms,
                    "auto": preparation.automatic_term(run_hours, person),
                    "calculation": calc_by_employee.get(person.employee_id),
                    "incentive_contributions": contributions,
                    "recognized_incentive_preview": incentives_service.calculate_recognized_incentive(contributions),
                })

            # A calculation saved earlier for someone with no Shift hours in
            # this period is still part of what approval would snapshot, so it
            # stays visible — never hidden.
            in_run = {person.employee_id for person in run_hours.rows}
            orphan_ids = sorted(set(calc_by_employee) - in_run)
            orphan_employees = {e.id: e for e in db.scalars(
                select(m.Employee).where(m.Employee.id.in_(orphan_ids))
            ).all()} if orphan_ids else {}
            calculated_without_hours = [
                {"employee_id": employee_id, "employee": orphan_employees.get(employee_id),
                 "calculation": calc_by_employee[employee_id]}
                for employee_id in orphan_ids
            ]

            # SALARIED is a declared V1 limit (engine.py only computes
            # HOURLY) — listed separately from the Compensation Term, with or
            # without Shifts, never with Regular/Overtime and never with a
            # computed/zero value (`compensation_period.SalariedRow`).
            salaried_rows = run_hours.salaried

            snapshot = approval_service.get_approved_snapshot_by_run(db, run.id)
            editable = run.status in ("OPEN", "CALCULATED")
            not_yet_calculated_count = sum(1 for row in employee_rows if row["calculation"] is None)

            return render_template(
                "compensation_run_detail.html", run=run, legal_entity=legal_entity,
                cutoffs=_cutoffs(db).get(run.legal_entity_id, []),
                end_exclusive=run.period_end.date() + timedelta(days=1),
                employee_rows=employee_rows, snapshot=snapshot, editable=editable,
                earning_line_slots=range(_EARNING_LINE_SLOTS), salaried_rows=salaried_rows,
                not_yet_calculated_count=not_yet_calculated_count, run_hours=run_hours,
                calculated_without_hours=calculated_without_hours,
                issues=preparation.review(run_hours, calc_by_employee) if editable else [],
                calc_by_employee=calc_by_employee,
                pending_count=sum(1 for r in employee_rows if r["auto"] and not r["calculation"]),
                HOURS_COMPLETE=compensation_period_service.HOURS_COMPLETE,
                DATA_COMPLETE=compensation_period_service.DATA_COMPLETE,
            )

    @app.route("/compensation/runs/<int:run_id>/calculate-pending", methods=["POST"])
    @gate
    def compensation_calculate_pending(run_id):
        require_csrf()
        with SessionFactory() as db:
            run = preparation.locked_run(db, run_id)
            if not run:
                abort(404)
            try:
                incentive_count = terms_ai.sync(db, run)
                count = preparation.calculate_pending(db, run)
                db.commit()
                flash(f"Calculated {count} new employees and applied {incentive_count} rule contributions. Existing wage allocations preserved.", "info")
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
        return redirect(url_for("compensation_run_detail", run_id=run_id))

    @app.route("/compensation/runs/<int:run_id>/employees/<int:employee_id>/calculate", methods=["POST"])
    @gate
    def compensation_calculate_employee(run_id: int, employee_id: int):
        require_csrf()
        with SessionFactory() as db:
            run = preparation.locked_run(db, run_id)
            if run is None:
                abort(404)

            try:
                terms_ai.sync(db, run)
                hours_source = compensation_period_service.build_run_hours(db, run)
                person = next((r for r in hours_source.rows if r.employee_id == employee_id), None)
                if not person or person.hours_reasons or person.regular_hours is None or person.tips is None:
                    raise ValueError("Resolve shift hours, Workweek and FINAL Tips before calculation.")
                earning_lines = []
                for slot in range(_EARNING_LINE_SLOTS):
                    term_id = request.form.get(f"term_{slot}", type=int)
                    raw = request.form.get(f"hours_{slot}")
                    date_raw = request.form.get(f"work_date_{slot}")
                    if not term_id and not raw and not date_raw:
                        continue
                    amount = _parse_decimal(raw)
                    day = _parse_date(date_raw)
                    if (not term_id or amount is None or not amount.is_finite() or amount < 0
                            or amount >= 10**8 or amount != amount.quantize(Decimal("0.01"))
                            or (date_raw and not day)):
                        raise ValueError("Enter a valid term, hours and optional work date.")
                    term = next((t for t in person.hourly_terms if t.id == term_id), None)
                    first = day.date() if day else run.period_start.date()
                    last = day.date() if day else run.period_end.date()
                    if (not term or first < run.period_start.date() or last > run.period_end.date()
                            or not preparation.covers(term, first, last)):
                        raise ValueError("Check rate validity. Split mid-period changes by work date.")
                    earning_lines.append(engine_service.EarningLineInput(
                        compensation_term_id=term_id, hours=amount, work_date=day.date() if day else None))
                if not earning_lines or sum(line.hours for line in earning_lines) != person.regular_hours:
                    raise ValueError("Allocate exactly the regular hours shown for this employee.")
                tips_amount = person.tips
                if request.form.get("tips_amount") and _parse_decimal(request.form["tips_amount"]) != tips_amount:
                    raise ValueError("FINAL Tips changed. Refresh before calculating.")
                bonus_amount = _optional_money("bonus_amount") or Decimal("0")
                tip_credit_makeup_amount = _optional_money("tip_credit_makeup_amount")
                engine_service.calculate_employee_payroll(
                    db, run, employee_id=employee_id, earning_lines=earning_lines,
                    tips_amount=tips_amount, bonus_amount=bonus_amount,
                    tip_credit_makeup_amount=tip_credit_makeup_amount,
                )
                run.status = "OPEN"
                db.commit()
            except (engine_service.InvalidCompensationTermError, engine_service.CalculationRunNotEditableError, ValueError) as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            flash("Compensation calculated for this Employee.", "info")
            return redirect(url_for("compensation_run_detail", run_id=run_id))

    @app.route("/compensation/runs/<int:run_id>/employees/<int:employee_id>/incentives", methods=["POST"])
    @gate
    def compensation_add_incentive(run_id: int, employee_id: int):
        require_csrf()
        with SessionFactory() as db:
            account = _current_account(db)
            label = request.form.get("label", "").strip()
            amount = _parse_decimal(request.form.get("amount"))
            source_note = request.form.get("source_note", "").strip() or None

            if (amount is None or not amount.is_finite() or amount.copy_abs() >= 10**10
                    or amount.as_tuple().exponent < -2):
                flash("An Incentive Contribution amount is required (positive or negative).", "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            try:
                run = preparation.locked_run(db, run_id)
                if not run:
                    abort(404)
                incentives_service.add_incentive_contribution(
                    db, calculation_run_id=run_id, employee_id=employee_id, label=label,
                    amount=amount, created_by=_actor_label(account), source_note=source_note,
                )
                run.status = "OPEN"
                db.commit()
            except (incentives_service.IncentiveContributionRunNotEditableError, ValueError) as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            flash("Incentive Contribution added. Recalculate this Employee to apply it.", "info")
            return redirect(url_for("compensation_run_detail", run_id=run_id))

    @app.route("/compensation/runs/<int:run_id>/incentives/<int:contribution_id>/delete", methods=["POST"])
    @gate
    def compensation_delete_incentive(run_id: int, contribution_id: int):
        require_csrf()
        with SessionFactory() as db:
            try:
                run = preparation.locked_run(db, run_id)
                contribution = db.get(m.IncentiveContribution, contribution_id)
                if not run or not contribution or contribution.calculation_run_id != run_id:
                    abort(404)
                if contribution.created_by == terms_ai.ACTOR:
                    abort(409)
                incentives_service.delete_incentive_contribution(db, contribution_id=contribution_id)
                run.status = "OPEN"
                db.commit()
            except incentives_service.IncentiveContributionRunNotEditableError as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            flash("Incentive Contribution removed. Recalculate this Employee to apply it.", "info")
            return redirect(url_for("compensation_run_detail", run_id=run_id))

    @app.route("/compensation/runs/<int:run_id>/discard/<int:calc_id>", methods=["POST"])
    @gate
    def compensation_discard_orphan(run_id, calc_id):
        require_csrf()
        with SessionFactory() as db:
            run = preparation.locked_run(db, run_id)
            calc = db.get(m.EmployeePayrollCalculation, calc_id)
            if not run or not calc or calc.calculation_run_id != run_id:
                abort(404)
            if run.status not in ("OPEN", "CALCULATED"):
                abort(409)
            source = compensation_period_service.build_run_hours(db, run)
            if source.problems or any(row.employee_id == calc.employee_id for row in source.rows):
                abort(409)
            for line in calc.earning_lines:
                db.delete(line)
            db.delete(calc)
            run.status = "OPEN"
            db.commit()
            flash("Unmatched draft removed. Incentive contributions retained.", "info")
        return redirect(url_for("compensation_run_detail", run_id=run_id))

    @app.route("/compensation/runs/<int:run_id>/mark-calculated", methods=["POST"])
    @gate
    def compensation_mark_calculated(run_id: int):
        require_csrf()
        with SessionFactory() as db:
            run = preparation.locked_run(db, run_id)
            if run is None:
                abort(404)
            if run.status != "OPEN":
                flash(f"Run is not OPEN (status={run.status}).", "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            try:
                terms_ai.verify(db, run)
                preparation.verify(db, run)
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            run.status = "CALCULATED"
            db.commit()
            flash("Run marked CALCULATED — ready for review and approval.", "info")
            return redirect(url_for("compensation_run_detail", run_id=run_id))

    @app.route("/compensation/runs/<int:run_id>/approve", methods=["POST"])
    @gate
    def compensation_approve_run(run_id: int):
        require_csrf()
        with SessionFactory() as db:
            account = _current_account(db)
            try:
                run = preparation.locked_run(db, run_id)
                if not run:
                    abort(404)
                terms_ai.verify(db, run)
                snapshot = approval_service.approve_compensation_preparation(
                    db, calculation_run_id=run_id, approved_by=_actor_label(account),
                    verify_shift_inputs=True,
                )
                db.commit()
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            flash("Compensation approved — an immutable Approved Compensation Snapshot was created.", "info")
            return redirect(url_for("compensation_snapshot_detail", snapshot_id=snapshot.id))

    # -----------------------------------------------------------------
    # Approved Snapshot — manual export view, communication confirmation,
    # provider-result recording, reconciliation.
    # -----------------------------------------------------------------

    @app.route("/compensation/snapshots/<int:snapshot_id>")
    @gate
    def compensation_snapshot_detail(snapshot_id: int):
        with SessionFactory() as db:
            snapshot = approval_service.get_approved_snapshot(db, snapshot_id)
            if snapshot is None:
                abort(404)
            run = db.get(m.CompensationPreparationRun, snapshot.compensation_preparation_run_id)
            legal_entity = db.get(m.LegalEntity, snapshot.legal_entity_id)

            rows = export_service.build_export_rows(db, snapshot_id=snapshot_id)
            confirmations = export_service.get_export_confirmations(db, snapshot_id=snapshot_id)
            reconciliations = reconciliation_service.list_reconciliations_for_snapshot(
                db, snapshot_id=snapshot_id,
            )
            restaurants = db.scalars(
                select(m.Restaurant).where(m.Restaurant.legal_entity_id == snapshot.legal_entity_id)
                .order_by(m.Restaurant.name)
            ).all()
            source_systems = db.scalars(select(m.SourceSystem).order_by(m.SourceSystem.name)).all()

            return render_template(
                "compensation_snapshot_detail.html", snapshot=snapshot, run=run,
                legal_entity=legal_entity, rows=rows, confirmations=confirmations,
                reconciliations=reconciliations, restaurants=restaurants, source_systems=source_systems,
            )

    @app.route("/compensation/snapshots/<int:snapshot_id>/export.csv")
    @gate
    def compensation_snapshot_export_csv(snapshot_id: int):
        with SessionFactory() as db:
            try:
                rows = export_service.build_export_rows(db, snapshot_id=snapshot_id)
            except export_service.SnapshotNotFoundError:
                abort(404)

            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow([
                "Employee", "Provider Employee Key", "Provider Mapping Status", "Legal Entity",
                "Period Start", "Period End", "Regular Hours", "Overtime Hours", "Joint Employment", "Regular Pay", "Tips",
                "Recognized Incentive", "Tip Credit Make-Up", "Bonus", "Gross Pay",
                "Joint Employee Registry ID", "Joint Workweek Hours", "Joint Straight-Time Rates",
            ])
            for row in rows:
                writer.writerow([
                    row.employee_display_name,
                    row.provider_external_employee_key or "",
                    row.provider_mapping_status,
                    row.legal_entity_name,
                    row.period_start.date().isoformat(),
                    row.period_end.date().isoformat(),
                    row.regular_hours,
                    row.overtime_hours if row.overtime_hours is not None else "",
                    "Yes" if row.joint_employment else "",
                    row.regular_pay,
                    row.tips_amount,
                    row.incentive_recognized_amount,
                    row.tip_credit_makeup_amount if row.tip_credit_makeup_amount is not None else "TO COMPLETE",
                    row.bonus_amount,
                    row.gross_pay,
                    row.employee_id if row.joint_employment else "",
                    json.dumps(row.joint_workweeks) if row.joint_workweeks else "",
                    ", ".join(row.straight_time_rates or []),
                ])

            return Response(
                buffer.getvalue(), mimetype="text/csv",
                headers={
                    "Content-Disposition": f"attachment; filename=compensation_snapshot_{snapshot_id}.csv"
                },
            )

    @app.route("/compensation/snapshots/<int:snapshot_id>/confirm-communication", methods=["POST"])
    @gate
    def compensation_confirm_communication(snapshot_id: int):
        require_csrf()
        with SessionFactory() as db:
            account = _current_account(db)
            communicated_at = _parse_date(request.form.get("communicated_at")) or datetime.now(UTC)
            reference = request.form.get("reference", "").strip() or None
            note = request.form.get("note", "").strip() or None

            try:
                export_service.confirm_manual_communication(
                    db, snapshot_id=snapshot_id, communicated_by=_actor_label(account),
                    communicated_at=communicated_at, reference=reference, note=note,
                )
                db.commit()
            except (export_service.SnapshotNotFoundError, export_service.SnapshotNotApprovedError, ValueError) as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_snapshot_detail", snapshot_id=snapshot_id))

            flash(
                "Communication to the Payroll Provider recorded. This does not mean payroll was "
                "processed or paid.", "info",
            )
            return redirect(url_for("compensation_snapshot_detail", snapshot_id=snapshot_id))

    @app.route("/compensation/snapshots/<int:snapshot_id>/reconciliation/new", methods=["POST"])
    @gate
    def compensation_record_provider_result(snapshot_id: int):
        require_csrf()
        with SessionFactory() as db:
            account = _current_account(db)
            snapshot = approval_service.get_approved_snapshot(db, snapshot_id)
            if snapshot is None:
                abort(404)

            restaurant_id = request.form.get("restaurant_id", type=int)
            source_system_id = request.form.get("source_system_id", type=int)
            period_start = _parse_date(request.form.get("period_start")) or snapshot.period_start
            period_end = _parse_date(request.form.get("period_end")) or snapshot.period_end
            pay_date = _parse_date(request.form.get("pay_date"))
            run_type = request.form.get("run_type", "REGULAR")
            provider_reference = request.form.get("provider_reference", "").strip() or None

            if not restaurant_id or not source_system_id or pay_date is None:
                flash("Restaurant, source system and pay date are required.", "error")
                return redirect(url_for("compensation_snapshot_detail", snapshot_id=snapshot_id))

            employee_results: list[reconciliation_service.ManualEmployeeResult] = []
            for result in snapshot.employee_results:
                entries: list[reconciliation_service.ManualEarningEntry] = []
                regular_pay = _parse_decimal(request.form.get(f"regular_pay_{result.employee_id}"))
                tips = _parse_decimal(request.form.get(f"tips_{result.employee_id}"))
                incentive = _parse_decimal(request.form.get(f"incentive_{result.employee_id}"))
                other_label = request.form.get(f"other_label_{result.employee_id}", "").strip()
                other_amount = _parse_decimal(request.form.get(f"other_amount_{result.employee_id}"))

                if regular_pay is not None:
                    entries.append(
                        reconciliation_service.ManualEarningEntry("REGULAR", "Regular", regular_pay)
                    )
                if tips is not None:
                    entries.append(
                        reconciliation_service.ManualEarningEntry("TIPS", "Tips", tips)
                    )
                if incentive is not None:
                    entries.append(
                        reconciliation_service.ManualEarningEntry("BONUS", "Bonus/Incentive", incentive)
                    )
                if other_label and other_amount is not None:
                    entries.append(
                        reconciliation_service.ManualEarningEntry(
                            other_label.upper().replace(" ", "_"), other_label, other_amount,
                        )
                    )
                if entries:
                    employee_results.append(
                        reconciliation_service.ManualEmployeeResult(
                            employee_id=result.employee_id, entries=entries,
                        )
                    )

            if not employee_results:
                flash("Enter at least one reported value for at least one Employee.", "error")
                return redirect(url_for("compensation_snapshot_detail", snapshot_id=snapshot_id))

            try:
                payroll_run = reconciliation_service.record_manual_provider_result(
                    db, source_system_id=source_system_id, restaurant_id=restaurant_id,
                    period_start=period_start, period_end=period_end, pay_date=pay_date,
                    run_type=run_type, employee_results=employee_results,
                    created_by=_actor_label(account), provider_reference=provider_reference,
                )
                recon = reconciliation_service.reconcile(
                    db, snapshot_id=snapshot_id, payroll_run_id=payroll_run.id,
                    created_by=_actor_label(account),
                )
                db.commit()
            except (reconciliation_service.LegalEntityMismatchError, ValueError) as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_snapshot_detail", snapshot_id=snapshot_id))

            flash("Payroll Provider result recorded and reconciled against the approved data.", "info")
            return redirect(url_for("compensation_reconciliation_detail", reconciliation_id=recon.id))

    @app.route("/compensation/reconciliations/<int:reconciliation_id>")
    @gate
    def compensation_reconciliation_detail(reconciliation_id: int):
        with SessionFactory() as db:
            recon = reconciliation_service.get_reconciliation(db, reconciliation_id)
            if recon is None:
                abort(404)
            snapshot = db.get(m.ApprovedCompensationSnapshot, recon.snapshot_id)
            payroll_run = db.get(m.PayrollRun, recon.payroll_run_id)
            employees = {
                e.id: e for e in db.scalars(
                    select(m.Employee).where(
                        m.Employee.id.in_({line.employee_id for line in recon.lines})
                    )
                ).all()
            } if recon.lines else {}

            return render_template(
                "compensation_reconciliation_detail.html", recon=recon, snapshot=snapshot,
                payroll_run=payroll_run, employees=employees,
            )

    @app.route(
        "/compensation/reconciliations/<int:reconciliation_id>/lines/<int:line_id>/annotate",
        methods=["POST"],
    )
    @gate
    def compensation_annotate_reconciliation_line(reconciliation_id: int, line_id: int):
        require_csrf()
        with SessionFactory() as db:
            account = _current_account(db)
            note = request.form.get("note", "").strip() or None
            resolution_status = request.form.get("resolution_status", "").strip() or None

            try:
                reconciliation_service.annotate_reconciliation_line(
                    db, line_id=line_id, note=note, resolution_status=resolution_status,
                    resolved_by=_actor_label(account) if resolution_status else None,
                )
                db.commit()
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_reconciliation_detail", reconciliation_id=reconciliation_id))

            flash("Reconciliation line updated.", "info")
            return redirect(url_for("compensation_reconciliation_detail", reconciliation_id=reconciliation_id))
