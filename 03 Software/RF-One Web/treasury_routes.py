"""RF-Treasury staging HTTP UI.

Only mounts with RFONE_STAGING=1 AND RFONE_TREASURY_ENABLED=1.
Reuses RF-One signed session + CSRF. No provider dispatch endpoint; no live ACH.
Tables are provisioned explicitly using the Treasury SQL staging schema.
"""
from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation
from uuid import uuid4
from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError


def register_treasury_routes(app, *, SessionFactory, require_login,
                             load_current_account, require_csrf):
    def _enabled():
        return bool(os.environ.get("RFONE_STAGING_MODE")) and bool(os.environ.get("RFONE_STAGING_DB_HOST")) and os.environ.get("RFONE_TREASURY_ENABLED") == "1"

    def _scope(db):
        account = load_current_account(db)
        if account is None or account.status != "ACTIVE" or not (account.is_admin or account.is_owner):
            abort(403)
        return account

    @app.get("/treasury")
    @require_login
    def treasury_home():
        if not _enabled():
            abort(404)
        with SessionFactory() as db:
            _scope(db)
            try:
                rows = db.execute(text("""
                    SELECT id, payer_company_id, source_module, source_reference,
                           beneficiary_reference, purpose, amount, currency, status,
                           requested_by_id, approved_by_id, created_at
                    FROM treasury_payment_requests ORDER BY created_at DESC LIMIT 100
                """)).mappings().all()
            except SQLAlchemyError:
                app.logger.exception("Treasury schema not available")
                abort(503, "Treasury staging schema not provisioned")
            out = render_template("treasury.html", entries=rows)
        from flask import make_response
        response = make_response(out)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

    @app.post("/treasury/requests")
    @require_login
    def treasury_create_request():
        if not _enabled():
            abort(404)
        require_csrf()
        company = request.form.get("payer_company_id", "").strip()
        source = request.form.get("source_module", "").strip().upper()
        reference = request.form.get("source_reference", "").strip()
        beneficiary = request.form.get("beneficiary_reference", "").strip()
        purpose = request.form.get("purpose", "").strip()
        amount_str = request.form.get("amount", "").strip()
        if source not in {"MANUAL", "TIPS", "PAYROLL", "PURCHASING"}:
            abort(400, "Invalid source")
        if not all((company, reference, beneficiary, purpose)) or any(len(s) > 200 for s in (company, reference, beneficiary, purpose)):
            abort(400, "Missing or invalid fields")
        if len(company) > 64 or len(source) > 40:
            abort(400, "Invalid company or module")
        try:
            amount = Decimal(amount_str)
            if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
                raise ValueError()
        except (InvalidOperation, ValueError):
            abort(400, "Invalid USD amount")
        with SessionFactory() as db:
            account = _scope(db)
            # V1 UI: restrict entries to manual staging requests; module contracts pending.
            if source != "MANUAL":
                abort(400, "Modules must submit via their trusted backend integration")
            rid = str(uuid4())
            try:
                db.execute(text("""
                    INSERT INTO treasury_payment_requests
                    (id, payer_company_id, source_module, source_reference,
                     beneficiary_reference, purpose, amount, currency, status, requested_by_id)
                    VALUES (:id,:company,:source,:reference,:beneficiary,:purpose,:amount,'USD',
                            'PENDING_APPROVAL',:actor)
                    ON CONFLICT (payer_company_id, source_module, source_reference) DO NOTHING
                """), dict(id=rid,company=company,source=source,reference=reference,
                           beneficiary=beneficiary,purpose=purpose,amount=amount,actor=account.id))
                row = db.execute(text("""
                    SELECT id, amount, beneficiary_reference, purpose, requested_by_id
                    FROM treasury_payment_requests
                    WHERE payer_company_id=:company AND source_module=:source AND source_reference=:reference
                """), dict(company=company,source=source,reference=reference)).mappings().one()
                if row["id"] != rid:
                    if row["amount"] != amount or row["beneficiary_reference"] != beneficiary or row["purpose"] != purpose:
                        db.rollback()
                        abort(409, "Same source reference with different payment details")
                else:
                    db.execute(text("""
                        INSERT INTO treasury_payment_events
                        (id,request_id,event_type,actor_account_id,to_status,notes)
                        VALUES (:id,:rid,'CREATED',:actor,'PENDING_APPROVAL','Staging manual request')
                    """), dict(id=str(uuid4()),rid=rid,actor=account.id))
                db.commit()
            except SQLAlchemyError:
                db.rollback()
                app.logger.exception("Treasury create failed")
                abort(503, "Treasury database unavailable")
        return redirect(url_for("treasury_home"))

    @app.post("/treasury/requests/<uuid:payment_id>/decision")
    @require_login
    def treasury_decision(payment_id):
        if not _enabled():
            abort(404)
        require_csrf()
        action = request.form.get("decision")
        if action not in ("APPROVE", "REJECT"):
            abort(400)
        reason = request.form.get("reason", "").strip()
        if action == "REJECT" and not reason:
            abort(400, "Rejection requires a reason")
        with SessionFactory() as db:
            account = _scope(db)
            if not account.is_owner:
                abort(403, "Only Owner may authorize staging Treasury requests")
            row = db.execute(text("""
                SELECT id,status,requested_by_id FROM treasury_payment_requests
                WHERE id=:id FOR UPDATE
            """), {"id":str(payment_id)}).mappings().first()
            if not row:
                abort(404)
            if row["status"] != "PENDING_APPROVAL":
                abort(409, "Payment is no longer pending approval")
            if row["requested_by_id"] == account.id:
                abort(403, "Cannot approve or reject your own request")
            newstatus = "APPROVED" if action == "APPROVE" else "REJECTED"
            db.execute(text("""
                UPDATE treasury_payment_requests SET status=:status, approved_by_id=:actor,
                    version=version+1, updated_at=CURRENT_TIMESTAMP
                WHERE id=:id
            """), {"id":str(payment_id),"status":newstatus,"actor":account.id})
            db.execute(text("""
                INSERT INTO treasury_payment_events
                (id,request_id,event_type,actor_account_id,from_status,to_status,notes)
                VALUES (:event_id,:id,:event,:actor,'PENDING_APPROVAL',:status,:notes)
            """), dict(event_id=str(uuid4()),id=str(payment_id),event=action,
                       actor=account.id,status=newstatus,notes=reason[:500]))
            db.commit()
        return redirect(url_for("treasury_home"))
