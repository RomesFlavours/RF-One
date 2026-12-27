"""Owner-authorized conversion of a REAL source exception into a Management task.

This is a deliberate user action. Nothing is created from passive queries.
Source records stay in place; no bank posting, payroll, purchase, Inventory,
Clover or Selection decision is made. The Management activity retains the
source reference, evidence expectations and a confirmed responsible person.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import abort, flash, redirect, request, url_for
from sqlalchemy import select

from rfone_data_store import models as m
from rfone_data_store import management_service as mg
from rfone_data_store import rfone_web_session as access
from management_routes import can_control
from myrf_operational_collector import _all_signals, _domain_allowed

LOCAL = ZoneInfo("America/New_York")
EXCLUDED_FROM_FOLLOWUP = frozenset({"TIPS"})  # Already routes to shared Attention.


def source_reference(domain, table, row_id):
    return f"MYRF:{domain}:{table}:{row_id}"


def assignees(db, domain):
    """Require BOTH Management Personal and source-domain access.

    Assignment never silently confers a broader Domain permission.
    """
    eligible = mg.participants(db)
    if not eligible:
        return []
    granted = set()
    for account in db.scalars(select(m.RFOneAccount).where(
            m.RFOneAccount.status == "ACTIVE")):
        pid = mg.person_id(db, account)
        if pid not in eligible:
            continue
        if not _domain_allowed(db, account, domain):
            continue
        granted.add(pid)
    return [dict(id=pid, name=eligible[pid]) for pid in eligible if pid in granted]


def _case_selector(domain, check_index):
    for source in _all_signals():
        if source["code"] == domain:
            if domain in EXCLUDED_FROM_FOLLOWUP:
                return None
            if 0 <= check_index < len(source["checks"]):
                label, model, predicate = source["checks"][check_index]
                return source, label, model, predicate
    return None


def source_cases(db, account, *, per_check=5):
    """Fresh limited source references, not copied source work records."""
    if not getattr(account,"is_owner",False) or not can_control(db,account):
        return {}
    from sqlalchemy import inspect
    existing = set(inspect(db.get_bind()).get_table_names())
    result = {}
    for source in _all_signals():
        domain = source["code"]
        if domain in EXCLUDED_FROM_FOLLOWUP or not _domain_allowed(db, account, domain):
            continue
        recipients = assignees(db, domain)
        values = []
        for index,(label,model,predicate) in enumerate(source["checks"]):
            if model.__tablename__ not in existing:
                continue
            ids = db.scalars(select(model.id).where(predicate)
                             .order_by(model.id.desc()).limit(per_check)).all()
            for item_id in ids:
                ref = source_reference(domain,model.__tablename__,item_id)
                activity = db.scalar(select(m.ManagementActivity.id).where(
                    m.ManagementActivity.reference == ref).limit(1))
                values.append(dict(
                    domain=domain, kind=index, id=item_id,
                    label=label, reference=ref,
                    existing_activity_id=activity,
                ))
        result[domain] = dict(items=values, assignees=recipients)
    return result


def register_source_followup(app, *, session_factory, load_current_account, require_login, require_csrf):
    @app.post("/myrf/operations/assign")
    @require_login
    def myrf_create_source_followup():
        require_csrf()
        with session_factory() as db:
            actor=load_current_account(db)
            if actor is None or not getattr(actor,"is_owner",False) or not can_control(db,actor):
                abort(403)
            domain=(request.form.get("domain") or "").upper()
            try:
                check_index=int(request.form.get("kind",""))
                row_id=int(request.form.get("source_id",""))
                assigned=int(request.form.get("owner_employee_id",""))
            except (TypeError,ValueError):
                abort(400)
            if row_id < 1:
                abort(400)
            resolved=_case_selector(domain,check_index)
            if resolved is None or not _domain_allowed(db,actor,domain):
                abort(404)
            source,label,model,predicate=resolved
            if assigned not in {x["id"] for x in assignees(db,domain)}:
                abort(403)

            # Lock the source row to serialize two concurrent requests for
            # the same event; then check source status and existing reference.
            original = db.scalar(select(model).where(
                model.id == row_id, predicate).with_for_update())
            if original is None:
                flash("The original case no longer needs this review.", "info")
                return redirect(url_for("myrf_operations_home"))
            reference=source_reference(domain,model.__tablename__,row_id)
            previous=db.scalar(select(m.ManagementActivity).where(
                m.ManagementActivity.reference == reference).limit(1))
            if previous is not None:
                flash("A Management assignment already tracks this source case.", "info")
                return redirect(url_for("myrf_operations_home"))

            form={
                "owner_employee_id":str(assigned),
                "title":f"[{source['title']}] {label} #{row_id}"[:200],
                "expected_result":(
                    "Review the original source case, resolve the discrepancy "
                    "or document a justified decision in the source module."),
                "verification":(
                    "An authorized manager checks the source record's updated "
                    "status and the recorded evidence of resolution."),
                "reference":reference,
                "due_date":request.form.get("due_date",""),
                "checkpoint_date":"",
                "priority":request.form.get("priority","NORMAL"),
                "next_action":"Open the source module and investigate the referenced case.",
            }
            try:
                activity=mg.create_activity(db,actor,form)
                db.commit()
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                return redirect(url_for("myrf_operations_home"))
            flash(f"Management task #{activity.id} assigned; source record unchanged.","info")
        return redirect(url_for("myrf_operations_home"))
