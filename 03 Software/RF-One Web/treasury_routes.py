"""RF-Treasury staging HTTP UI.

Only mounts with RFONE_STAGING=1 AND RFONE_TREASURY_ENABLED=1.
Reuses RF-One signed session + CSRF. No provider dispatch endpoint; no live ACH.
Tables are provisioned explicitly using the Treasury SQL staging schema.
"""
from __future__ import annotations

import os
import tip_batches as batches
import treasury_sources as sources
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
        app.logger.warning("treasury_scope active=%s admin=%s owner=%s",
            bool(account and account.status == "ACTIVE"), bool(account and account.is_admin), bool(account and account.is_owner))
        if account is None or account.status != "ACTIVE" or not (account.is_admin or account.is_owner):
            abort(403, "Treasury requires an active Admin or Owner account.")
        if db.get_bind().url.host != os.environ["RFONE_STAGING_DB_HOST"]:
            abort(503, "Staging database mismatch")
        if db.execute(text("SELECT to_regclass('treasury_payment_events')")).scalar() is None:
            from pathlib import Path
            db.execute(text("SELECT pg_advisory_xact_lock(79261731)"))
            ddl = Path(__file__).with_name("schema_staging.sql").read_text()
            for statement in "\n".join(line for line in ddl.splitlines() if not line.startswith("--")).split(";"):
                if statement.strip():
                    db.execute(text(statement))
            db.commit()
        return account

    @app.context_processor
    def treasury_link():
        if not _enabled() or not request.path.startswith(("/compensation/snapshots/", "/tips")):
            return {}
        with SessionFactory() as db:
            actor = load_current_account(db)
            domain = "TIPS" if request.path.startswith("/tips") else "COMPENSATION"
            return dict(treasury_module_access=bool(actor and actor.status=="ACTIVE" and
                (actor.is_admin or actor.is_owner) and domain in sources.grants(db,actor)))

    @app.get("/treasury")
    @require_login
    def treasury_home():
        if not _enabled():
            abort(404)
        with SessionFactory() as db:
            user = _scope(db)
            domains = sources.grants(db,user)
            history = db.execute(text("""
                SELECT * FROM treasury_payment_events WHERE request_id IN
                (SELECT id FROM treasury_payment_requests
                    WHERE source_module='MANUAL' OR source_module=ANY(:domains)
                    ORDER BY created_at DESC LIMIT 100)
                ORDER BY occurred_at DESC
            """),dict(domains=domains)).mappings().all()
            try:
                rows = db.execute(text("""
                    SELECT id, payer_company_id, source_module, source_reference,
                           beneficiary_reference, purpose, amount, currency, status,
                           requested_by_id, approved_by_id, created_at
                    FROM treasury_payment_requests
                    WHERE source_module='MANUAL' OR source_module=ANY(:domains)
                    ORDER BY created_at DESC LIMIT 100
                """),dict(domains=domains)).mappings().all()
            except SQLAlchemyError:
                app.logger.exception("Treasury schema not available")
                abort(503, "Treasury staging schema not provisioned")
            out = render_template("treasury.html", entries=rows, treasury_view=True, tips_access="TIPS" in domains, demo_token=str(uuid4()), batches=batches.view(db) if "TIPS" in domains else [], inbox=sources.inbox(db,domains), history=history, user=user,
                ready={k: bool(config(k)) for k in ("WP","MD")})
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
        if source == "TIPS_DEMO":
            from uuid import UUID
            with SessionFactory() as db:
                actor = _scope(db)
                if not actor.is_owner or "TIPS" not in sources.grants(db, actor):
                    abort(403)
                try:
                    token=str(UUID(request.form.get("token","")))
                except ValueError:
                    abort(400)
                batches.examples(db,token)
                db.commit()
            return redirect("/treasury#TIPS")
        if source in sources.QUERIES:
            with SessionFactory() as db:
                sources.submit(db,_scope(db),source,request.form.get("source_id",""))
            return redirect(url_for("treasury_home"))
        reference = request.form.get("source_reference", "").strip()
        beneficiary = request.form.get("beneficiary_reference", "").strip()
        purpose = request.form.get("purpose", "").strip()
        amount_str = request.form.get("amount", "").strip()
        if source not in {"MANUAL", "TIPS", "PAYROLL", "PURCHASING"}:
            abort(400, "Invalid source")
        if not all((company, reference, beneficiary, purpose)) or any(len(s) > 200 for s in (company, reference, beneficiary, purpose)):
            abort(400, "Missing or invalid fields")
        if company not in ("WP","MD") or len(source) > 40:
            abort(400, "Invalid company or module")
        try:
            amount = Decimal(amount_str)
            if not amount.is_finite() or amount <= 0 or amount > 9999999999999999 or amount.as_tuple().exponent < -2:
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
                if str(row["id"]) != rid:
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
        if request.form.get("batch") == "1":
            with SessionFactory() as db:
                actor=_scope(db)
                if not actor.is_owner or "TIPS" not in sources.grants(db,actor):
                    abort(403)
                try:
                    if action=="RESUBMIT" and not db.scalar(text("select demo from rf_tip_batches where id=:id"),dict(id=payment_id)):
                        abort(403)
                    batches.decide(db,payment_id,actor.id,action,request.form.get("reason",""),"fail" in request.form)
                    db.commit()
                except PermissionError:
                    abort(403)
                except ValueError as err:
                    abort(409,str(err))
            return redirect("/treasury#TIPS")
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
                SELECT * FROM treasury_payment_requests
                WHERE id=:id FOR UPDATE
            """), {"id":str(payment_id)}).mappings().first()
            if not row:
                abort(404)
            if row["status"] != "PENDING_APPROVAL":
                abort(409, "Payment is no longer pending approval")
            if row["requested_by_id"] == account.id:
                abort(403, "Cannot approve or reject your own request")
            if row["source_module"]=="TIPS" and action=="APPROVE":
                abort(409,"Use Tips batches")
            sources.check_source(db,account,row,action)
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


    def config(company):
        from uuid import UUID
        if company not in ("WP","MD"):
            return None
        token = os.getenv("MERCURY_SANDBOX_API_TOKEN") or os.getenv("MERCURY_SANDBOX_TOKEN")
        try:
            source = str(UUID(os.getenv("MERCURY_SANDBOX_ACCOUNT_" + company, "")))
        except ValueError:
            return None
        return (token, source) if token else None

    @app.post("/treasury/requests/<uuid:payment_id>/sandbox")
    @require_login
    def treasury_sandbox(payment_id):
        from uuid import UUID
        import requests
        if not _enabled():
            abort(404)
        require_csrf()
        pid = str(payment_id)
        with SessionFactory() as db:
            owner = _scope(db)
            if not owner.is_owner:
                abort(403)
            actor = owner.id
            row = db.execute(text("SELECT * FROM treasury_payment_requests WHERE id=:id FOR UPDATE"),
                             {"id":pid}).mappings().one_or_none()
            if not row or row["status"] != "APPROVED" or row["approved_by_id"] != actor or row["requested_by_id"] == actor:
                abort(409)
            if row["source_module"] != "MANUAL":
                abort(409,"Module requests are review-only in staging")
            settings = config(row["payer_company_id"])
            if not settings:
                abort(503)
            token, source = settings
            try:
                recipient = str(UUID(row["beneficiary_reference"]))
            except ValueError:
                abort(400, "Use a sandbox recipient UUID")
            amount = row["amount"]
            if Decimal(str(float(amount))) != amount:
                abort(400)
            def transition(old, new, note):
                args = dict(id=pid, old=old, new=new, actor=actor, note=note, eid=str(uuid4()))
                if db.execute(text("""UPDATE treasury_payment_requests SET status=:new,
                    version=version+1, updated_at=CURRENT_TIMESTAMP WHERE id=:id AND status=:old"""),args).rowcount != 1:
                    abort(409)
                db.execute(text("""INSERT INTO treasury_payment_events
                    (id,request_id,event_type,actor_account_id,from_status,to_status,notes)
                    VALUES (:eid,:id,'MERCURY_SANDBOX',:actor,:old,:new,:note)"""),args)
                db.commit()
            transition("APPROVED","EXECUTING","Sandbox ACH from "+source)
            status, note = "REVIEW_REQUIRED", "Unconfirmed. Check Mercury before any further action."
            try:
                res = requests.post("https://api-sandbox.mercury.com/api/v1/account/"+source+"/transactions",
                    headers={"Authorization":"Bearer "+token},
                    json={"recipientId":recipient,"amount":float(amount),"paymentMethod":"ach","idempotencyKey":pid},
                    timeout=(3,8), allow_redirects=False)
                note = "HTTP "+str(res.status_code)
                if 200 <= res.status_code < 300:
                    data = res.json()
                    tx = str(UUID(str(data["id"])))
                    state = str(data.get("status","unknown"))[:40]
                    note = tx+" / "+state
                    status = {"failed":"FAILED","cancelled":"FAILED","reversed":"REVERSED"}.get(state,"SUBMITTED")
            except (requests.RequestException, ValueError, KeyError, TypeError):
                pass
            transition("EXECUTING",status,note)
        return redirect(url_for("treasury_home"))
