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
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from flask import Response, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select

from rfone_data_store import models as m
from rfone_data_store.payroll_calculation import approval as approval_service
from rfone_data_store.payroll_calculation import compensation as compensation_helpers
from rfone_data_store.payroll_calculation import compensation_period as compensation_period_service
from rfone_data_store.payroll_calculation import engine as engine_service
from rfone_data_store.payroll_calculation import export as export_service
from rfone_data_store.payroll_calculation import incentives as incentives_service
from rfone_data_store.payroll_calculation import period_summary as period_summary_service
from rfone_data_store.payroll_calculation import reconciliation as reconciliation_service
from rfone_data_store.payroll_calculation.workweek import WEEKDAY_NAMES

UTC = timezone.utc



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
        return Decimal(value.strip())
    except InvalidOperation:
        return None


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
            locations = {loc.id: loc for loc in db.scalars(select(m.Location)).all()}
            return render_template(
                "compensation_home.html", runs=runs, legal_entities=legal_entities,
                snapshot_by_run=snapshot_by_run, locations=locations,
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
                        first_business_date=first.date(), last_business_date=last.date(),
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

    def _location_choices(db):
        """Locations whose Legal Entity is proved by an unambiguous open
        Restaurant link (COMPENSATION_PER_LOCATION_001); the others are named
        apart, never offered."""
        legal_entities = {le.id: le for le in db.scalars(select(m.LegalEntity)).all()}
        choices, unresolved = [], []
        for location in db.scalars(select(m.Location).order_by(m.Location.name)).all():
            try:
                legal_entity_id, _restaurant_id = engine_service.legal_entity_for_location(db, location.id)
            except engine_service.RunLocationError:
                if engine_service.location_restaurant_links(db, location.id):
                    unresolved.append(location.name)
                continue
            legal_entity = legal_entities.get(legal_entity_id)
            if legal_entity is None or legal_entity.status != "ACTIVE":
                continue
            choices.append({"location": location, "legal_entity_name": legal_entity.legal_name})
        return choices, unresolved

    @app.route("/compensation/runs/new", methods=["GET", "POST"])
    @gate
    def compensation_run_new():
        with SessionFactory() as db:
            location_choices, unresolved_locations = _location_choices(db)

            def _form(status=200):
                return render_template(
                    "compensation_run_new.html", location_choices=location_choices,
                    unresolved_locations=unresolved_locations, form=request.form,
                ), status

            if request.method == "POST":
                require_csrf()
                location_id = request.form.get("location_id", type=int)
                period_start = _parse_date(request.form.get("period_start"))
                period_end = _parse_date(request.form.get("period_end"))
                expected_pay_date = _parse_date(request.form.get("expected_pay_date"))

                if not location_id or period_start is None or period_end is None or expected_pay_date is None:
                    flash("Location, first and last worked Business Date and expected pay date are required.", "error")
                    return _form(400)
                if location_id not in {c["location"].id for c in location_choices}:
                    flash("This Location has no unambiguous Legal Entity: a run cannot be created for it.", "error")
                    return _form(400)
                if period_end < period_start:
                    flash("The last worked Business Date cannot be before the first.", "error")
                    return _form(400)

                try:
                    run = engine_service.create_calculation_run(
                        db, location_id=location_id, period_start=period_start, period_end=period_end,
                        expected_pay_date=expected_pay_date.date(),
                    )
                    db.commit()
                except ValueError as exc:
                    db.rollback()
                    flash(str(exc), "error")
                    return _form(400)
                flash("Compensation preparation run created.", "info")
                return redirect(url_for("compensation_run_detail", run_id=run.id))

            return _form()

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
            location = db.get(m.Location, run.location_id) if run.location_id else None
            # Legacy runs: the Location is selected explicitly among those of
            # the run's own Legal Entity; never guessed.
            setup_locations = (
                engine_service.locations_of_legal_entity(db, run.legal_entity_id)
                if editable and (run.location_id is None or run.expected_pay_date is None) else []
            )
            blockers = (
                compensation_period_service.approval_blockers(db, run, run_hours=run_hours)
                if editable else []
            )

            return render_template(
                "compensation_run_detail.html", run=run, legal_entity=legal_entity,
                employee_rows=employee_rows, snapshot=snapshot, editable=editable,
                salaried_rows=salaried_rows, location=location, setup_locations=setup_locations,
                blockers=blockers,
                not_yet_calculated_count=not_yet_calculated_count, run_hours=run_hours,
                calculated_without_hours=calculated_without_hours,
                HOURS_COMPLETE=compensation_period_service.HOURS_COMPLETE,
                DATA_COMPLETE=compensation_period_service.DATA_COMPLETE,
            )

    @app.route("/compensation/runs/<int:run_id>/setup", methods=["POST"])
    @gate
    def compensation_run_setup(run_id: int):
        """Explicit Location / expected pay date of a run created before
        COMPENSATION_PER_LOCATION_001 (or whose pay date is still missing)."""
        require_csrf()
        with SessionFactory() as db:
            run = db.get(m.CompensationPreparationRun, run_id)
            if run is None:
                abort(404)
            location_id = request.form.get("location_id", type=int) or run.location_id
            expected_pay_date = _parse_date(request.form.get("expected_pay_date"))
            if not location_id:
                flash("Select the Location of this run.", "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))
            try:
                engine_service.set_run_location(
                    db, run, location_id=location_id,
                    expected_pay_date=expected_pay_date.date() if expected_pay_date else None,
                )
                db.commit()
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))
            flash("Run Location and expected pay date saved.", "info")
            return redirect(url_for("compensation_run_detail", run_id=run_id))

    @app.route("/compensation/runs/<int:run_id>/employees/<int:employee_id>/calculate", methods=["POST"])
    @gate
    def compensation_calculate_employee(run_id: int, employee_id: int):
        """One person, calculated from the run's own hours and FINAL Tips
        (COMPENSATION_PER_LOCATION_001) — never from hand-typed hours or Tips."""
        require_csrf()
        with SessionFactory() as db:
            run = db.get(m.CompensationPreparationRun, run_id)
            if run is None:
                abort(404)
            bonus_amount = _parse_decimal(request.form.get("bonus_amount")) or Decimal("0")
            tip_credit_makeup_amount = _parse_decimal(request.form.get("tip_credit_makeup_amount"))
            try:
                compensation_period_service.calculate_from_hours(
                    db, run, employee_id=employee_id, bonus_amount=bonus_amount,
                    tip_credit_makeup_amount=tip_credit_makeup_amount,
                )
                db.commit()
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            flash("Compensation calculated from the hours for this Employee.", "info")
            return redirect(url_for("compensation_run_detail", run_id=run_id))

    @app.route("/compensation/runs/<int:run_id>/employees/<int:employee_id>/remove-calculation", methods=["POST"])
    @gate
    def compensation_remove_calculation(run_id: int, employee_id: int):
        require_csrf()
        with SessionFactory() as db:
            run = db.get(m.CompensationPreparationRun, run_id)
            if run is None:
                abort(404)
            try:
                engine_service.remove_employee_calculation(db, run, employee_id=employee_id)
                db.commit()
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))
            flash("Saved calculation removed.", "info")
            return redirect(url_for("compensation_run_detail", run_id=run_id))

    @app.route("/compensation/runs/<int:run_id>/calculate-all", methods=["POST"])
    @gate
    def compensation_calculate_all(run_id: int):
        """Every complete person of the run, from the hours; the others are
        listed, never calculated with a missing figure."""
        require_csrf()
        with SessionFactory() as db:
            run = db.get(m.CompensationPreparationRun, run_id)
            if run is None:
                abort(404)
            run_hours = compensation_period_service.build_run_hours(db, run)
            done, refused = 0, []
            for row in run_hours.rows:
                try:
                    with db.begin_nested():
                        compensation_period_service.calculate_from_hours(
                            db, run, employee_id=row.employee_id, run_hours=run_hours,
                        )
                    done += 1
                except ValueError as exc:
                    refused.append(str(exc))
            db.commit()
            flash(f"Calculated from the hours: {done}. Not calculated: {len(refused)}.", "info")
            for reason in refused:
                flash(reason, "error")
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

            if amount is None:
                flash("An Incentive Contribution amount is required (positive or negative).", "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            try:
                incentives_service.add_incentive_contribution(
                    db, calculation_run_id=run_id, employee_id=employee_id, label=label,
                    amount=amount, created_by=_actor_label(account), source_note=source_note,
                )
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
                incentives_service.delete_incentive_contribution(db, contribution_id=contribution_id)
                db.commit()
            except incentives_service.IncentiveContributionRunNotEditableError as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            flash("Incentive Contribution removed. Recalculate this Employee to apply it.", "info")
            return redirect(url_for("compensation_run_detail", run_id=run_id))

    @app.route("/compensation/runs/<int:run_id>/mark-calculated", methods=["POST"])
    @gate
    def compensation_mark_calculated(run_id: int):
        require_csrf()
        with SessionFactory() as db:
            run = db.get(m.CompensationPreparationRun, run_id)
            if run is None:
                abort(404)
            if run.status != "OPEN":
                flash(f"Run is not OPEN (status={run.status}).", "error")
                return redirect(url_for("compensation_run_detail", run_id=run_id))

            has_results = db.scalars(
                select(m.EmployeePayrollCalculation.id).where(
                    m.EmployeePayrollCalculation.calculation_run_id == run.id
                )
            ).first()
            if not has_results:
                flash("Calculate at least one Employee before marking this run CALCULATED.", "error")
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
                snapshot = approval_service.approve_compensation_preparation(
                    db, calculation_run_id=run_id, approved_by=_actor_label(account),
                    # Only the exact Yes of the form counts, checked here on the
                    # server: "no", an omitted answer or any other value is not a Yes.
                    confirm_without_tips=request.form.get("confirm_without_tips") == "yes",
                    approved_by_account_id=account.id if account is not None else None,
                )
                db.commit()
            except (approval_service.CompensationPreparationNotFoundError, approval_service.CompensationPreparationNotReadyError) as exc:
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
            location = db.get(m.Location, snapshot.location_id) if snapshot.location_id else None
            if location is not None:
                # The Provider result belongs to the snapshot's own Location.
                try:
                    _le, restaurant_id = engine_service.legal_entity_for_location(db, location.id)
                    restaurants = [db.get(m.Restaurant, restaurant_id)]
                except engine_service.RunLocationError:
                    restaurants = []
            else:
                restaurants = db.scalars(
                    select(m.Restaurant).where(m.Restaurant.legal_entity_id == snapshot.legal_entity_id)
                    .order_by(m.Restaurant.name)
                ).all()
            source_systems = db.scalars(select(m.SourceSystem).order_by(m.SourceSystem.name)).all()

            return render_template(
                "compensation_snapshot_detail.html", snapshot=snapshot, run=run,
                legal_entity=legal_entity, rows=rows, confirmations=confirmations, location=location,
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
                "Employee", "Provider Employee Key", "Provider Mapping Status", "Location", "Legal Entity",
                "Period Start", "Period End", "Expected Pay Date", "Regular Hours",
                "Overtime Hours (not priced)", "Regular Pay", "Tips", "Tips Status",
                "Recognized Incentive", "Tip Credit Make-Up", "Bonus", "Gross Pay",
            ])
            for row in rows:
                writer.writerow([
                    row.employee_display_name,
                    row.provider_external_employee_key or "",
                    row.provider_mapping_status,
                    row.location_name or "",
                    row.legal_entity_name,
                    row.period_start.date().isoformat(),
                    row.period_end.date().isoformat(),
                    row.expected_pay_date.isoformat() if row.expected_pay_date else "",
                    row.regular_hours,
                    row.overtime_hours if row.overtime_hours is not None else "",
                    row.regular_pay,
                    row.tips_amount if row.tips_amount is not None else "",
                    row.tips_status,
                    row.incentive_recognized_amount,
                    row.tip_credit_makeup_amount if row.tip_credit_makeup_amount is not None else "TO COMPLETE",
                    row.bonus_amount,
                    row.gross_pay,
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
            if snapshot.location_id is not None:
                # COMPENSATION_PER_LOCATION_001: the Restaurant is the one of
                # the snapshot's Location, never chosen freely.
                try:
                    _le, restaurant_id = engine_service.legal_entity_for_location(db, snapshot.location_id)
                except engine_service.RunLocationError as exc:
                    flash(str(exc), "error")
                    return redirect(url_for("compensation_snapshot_detail", snapshot_id=snapshot_id))
            source_system_id = request.form.get("source_system_id", type=int)
            # The Provider result covers the snapshot's period (a different
            # period is refused by `reconcile`).
            period_start = _parse_date(request.form.get("period_start")) or snapshot.period_start
            period_end = _parse_date(request.form.get("period_end")) or snapshot.period_end
            pay_date = _parse_date(request.form.get("pay_date"))
            run_type = request.form.get("run_type", "REGULAR")
            provider_reference = request.form.get("provider_reference", "").strip() or None

            if not restaurant_id or not source_system_id or pay_date is None:
                flash("Restaurant, source system and actual pay date are required.", "error")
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
                    location_id=snapshot.location_id,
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
            if recon.pay_date_status == reconciliation_service.PAY_DATE_DIFFERENT:
                flash(
                    f"Actual pay date {recon.actual_pay_date} differs from the expected pay date "
                    f"{recon.expected_pay_date}.", "error",
                )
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
