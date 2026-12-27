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


def create_followup(db, actor, *, domain, check_index, row_id, assigned, due_date, priority):
    """Create one Management commitment for an actual unresolved source case.

    The source row lock serializes two clicks; a second click discovers the
    existing Management reference. Caller is responsible for committing.
    """
    if not getattr(actor,"is_owner",False) or not can_control(db,actor):
        abort(403)
    resolved=_case_selector(domain,check_index)
    if resolved is None or row_id <= 0 or not _domain_allowed(db,actor,domain):
        abort(404)
    source,label,model,predicate=resolved
    if assigned not in {x["id"] for x in assignees(db,domain)}:
        abort(403)
    original=db.scalar(select(model).where(
        model.id == row_id,predicate).with_for_update())
    if original is None:
        return None,False
    reference=source_reference(domain,model.__tablename__,row_id)
    previous=db.scalar(select(m.ManagementActivity).where(
        m.ManagementActivity.reference==reference).limit(1))
    if previous is not None:
        return previous,False
    form={
        "owner_employee_id":str(assigned),
        "title":f"[{source['title']}] {label} #{row_id}"[:200],
        "expected_result":(
            "Review the original source case, resolve the discrepancy "
            "or document a justified decision in the source module."),
        "verification":(
            "An authorized manager checks the original source record's status "
            "and the evidence that the problem was resolved."),
        "reference":reference,
        "due_date":due_date,
        "checkpoint_date":"",
        "priority":priority,
        "next_action":"Open the original source and investigate the referenced case.",
    }
    activity=mg.create_activity(db,actor,form)
    return activity,True


def register_source_followup(app, *, session_factory, load_current_account,
                             require_login, require_csrf):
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
            try:
                activity,created=create_followup(
                    db,actor,domain=domain,check_index=check_index,row_id=row_id,
                    assigned=assigned,due_date=request.form.get("due_date",""),
                    priority=request.form.get("priority","NORMAL"))
                if created:
                    db.commit()
                else:
                    db.rollback()
                if activity is None:
                    flash("The original case no longer requires this review.","info")
                elif not created:
                    flash("A Management task already tracks the original case.","info")
                else:
                    flash(f"Management task #{activity.id} assigned; original source unchanged.","info")
            except ValueError as exc:
                db.rollback()
                flash(str(exc),"error")
        return redirect(url_for("myrf_operations_home"))
