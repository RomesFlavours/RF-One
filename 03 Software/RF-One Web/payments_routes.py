"""RF-One Web: Payments (PAYMENTS_MERCURY_001, Product Owner approval 2 Dec 2026).

Pay a registered employee an amount with a description and a period, for
Winter Park or Mount Dora, from the central Mercury account. RF-One only
queues each payment with Mercury's request-to-send-money; a Mercury user
approves it in Mercury before any money moves. All rules live in
`rfone_data_store.payments.mercury_requests`; this module only renders and
forwards. The requester is always the logged-in account.

Registered from `app.py` with its collaborators passed in, like
`compensation_routes.py`.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select

from rfone_data_store import models as m
from rfone_data_store.payments import mercury_requests as pay
from rfone_data_store.technical.connectors.mercury import client as mercury

LINE_SLOTS = 12


def _date(value):
    try:
        return datetime.strptime((value or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _mercury():
    """(client, problem). Never raises: a page still renders without Mercury."""
    try:
        return mercury.payments_client(), None
    except mercury.MercuryConnectorError as exc:
        return None, str(exc)


def register_payments_routes(app, *, require_domain_access, SessionFactory, load_current_account, require_csrf):
    gate = require_domain_access("PAYMENTS")

    def _account(db):
        account = load_current_account(db)
        if account is None:
            abort(403)
        return account

    def _names(db, ids):
        ids = {i for i in ids if i}
        return {e.id: e.legal_name for e in db.scalars(select(m.LegalEntity).where(m.LegalEntity.id.in_(ids)))} if ids else {}

    @app.route("/payments")
    @gate
    def payments_home():
        with SessionFactory() as db:
            account = _account(db)
            batches = list(db.scalars(select(pay.PaymentRequestBatch).order_by(pay.PaymentRequestBatch.id.desc()).limit(100)))
            totals = {}
            for batch_id, status, total, count in db.execute(select(
                    pay.PaymentRequestLine.batch_id, pay.PaymentRequestLine.status,
                    func.sum(pay.PaymentRequestLine.amount_minor), func.count())
                    .group_by(pay.PaymentRequestLine.batch_id, pay.PaymentRequestLine.status)):
                row = totals.setdefault(batch_id, {"total": 0, "count": 0, "statuses": {}})
                if status not in ("CANCELLED", "FAILED"):
                    row["total"] += total or 0
                row["count"] += count
                row["statuses"][status] = count
            return render_template("payments_home.html", batches=batches, totals=totals, source=pay.active_source(db),
                                   is_admin=account.is_admin, money=pay.money)

    @app.route("/payments/new", methods=["GET", "POST"])
    @gate
    def payments_new():
        with SessionFactory() as db:
            account = _account(db)
            form = request.form if request.method == "POST" else {}
            if request.method == "POST":
                require_csrf()
                lines = [pay.LineInput(form.get(f"payee_{i}", ""), form.get(f"amount_{i}", ""),
                                       form.get(f"description_{i}", "")) for i in range(LINE_SLOTS)]
                try:
                    batch = pay.create_batch(db, actor_id=account.id, client_token=form.get("client_token", ""),
                        period_start=_date(form.get("period_start")), period_end=_date(form.get("period_end")),
                        lines=lines, note=form.get("note"))
                    db.commit()
                    flash("Saved. Check the lines, then send them to Mercury for approval.", "info")
                    return redirect(url_for("payments_batch", batch_id=batch.id))
                except pay.PaymentError as exc:
                    db.rollback()
                    flash(str(exc), "error")
            source = pay.active_source(db)
            return render_template("payments_new.html", payees=pay.payees(db), slots=range(LINE_SLOTS), form=form,
                                   client_token=form.get("client_token") or uuid.uuid4().hex, source=source,
                                   money=pay.money)

    @app.route("/payments/from-tips", methods=["GET", "POST"])
    @gate
    def payments_from_tips():
        with SessionFactory() as db:
            account = _account(db)
            if request.method == "POST":
                require_csrf()
                try:
                    batch, skipped = pay.prepare_from_tip_run(db, actor_id=account.id,
                        client_token=request.form.get("client_token", ""), run_id=int(request.form.get("run_id") or 0))
                    db.commit()
                    flash("Prepared from the Tips calculation. Check the lines, then send them to Mercury for approval.", "info")
                    if skipped:
                        flash("Left out: " + " ".join(skipped), "error")
                    return redirect(url_for("payments_batch", batch_id=batch.id))
                except (pay.PaymentError, ValueError) as exc:
                    db.rollback()
                    flash(str(exc), "error")
            runs = pay.tip_runs_ready(db)
            restaurants = {r.id: r.name for r in db.scalars(select(m.Restaurant))}
            totals = dict(db.execute(select(m.TipEntitlement.calculation_run_id, func.sum(m.TipEntitlement.payable_amount_minor))
                                     .where(m.TipEntitlement.calculation_run_id.in_([r.id for r in runs] or [0]),
                                            m.TipEntitlement.payable_amount_minor > 0)
                                     .group_by(m.TipEntitlement.calculation_run_id)).all())
            return render_template("payments_from_tips.html", runs=runs, restaurants=restaurants, totals=totals,
                                   client_token=uuid.uuid4().hex, money=pay.money)

    @app.route("/payments/<int:batch_id>")
    @gate
    def payments_batch(batch_id):
        with SessionFactory() as db:
            _account(db)
            batch = db.get(pay.PaymentRequestBatch, batch_id) or abort(404)
            lines = pay.batch_lines(db, batch_id)
            employees = {e.id: e.display_name for e in db.scalars(select(m.Employee).where(m.Employee.id.in_([l.employee_id for l in lines if l.employee_id] or [0])))}
            suppliers = {x.id: x.name for x in db.scalars(select(m.Supplier).where(m.Supplier.id.in_([l.supplier_id for l in lines if l.supplier_id] or [0])))}
            entities = _names(db, [batch.paying_legal_entity_id] + [l.beneficiary_legal_entity_id for l in lines])
            open_total = sum(l.amount_minor for l in lines if l.status not in ("CANCELLED", "FAILED"))
            sendable = [l for l in lines if l.status in pay.SENDABLE]
            balance, problem = None, None
            client, problem = _mercury()
            if client is not None:
                source = pay.active_source(db)
                try:
                    account_row = next((a for a in client.get_accounts() if source and a.id == source.provider_account_id), None)
                    balance = account_row.available_balance if account_row else None
                except mercury.MercuryConnectorError as exc:
                    problem = f"Mercury balance not available: {exc}"
            return render_template("payments_batch.html", batch=batch, lines=lines, employees=employees, suppliers=suppliers,
                                   entities=entities, open_total=open_total, sendable=sendable,
                                   sendable_total=sum(l.amount_minor for l in sendable), balance=balance,
                                   mercury_problem=problem, money=pay.money)

    @app.route("/payments/<int:batch_id>/send", methods=["POST"])
    @gate
    def payments_send(batch_id):
        require_csrf()
        with SessionFactory() as db:
            account = _account(db)
            db.get(pay.PaymentRequestBatch, batch_id) or abort(404)
            client, problem = _mercury()
            if client is None:
                flash(f"Nothing was sent. {problem}", "error")
                return redirect(url_for("payments_batch", batch_id=batch_id))
            counts = pay.send_batch(db, batch_id=batch_id, actor_id=account.id, client=client)
        parts = [f"{counts['requested']} waiting for approval in Mercury"]
        if counts["attention"]:
            parts.append(f"{counts['attention']} need attention")
        if counts["failed"]:
            parts.append(f"{counts['failed']} refused by Mercury")
        flash(". ".join(parts) + ".", "error" if counts["attention"] or counts["failed"] else "info")
        return redirect(url_for("payments_batch", batch_id=batch_id))

    @app.route("/payments/lines/<int:line_id>/cancel", methods=["POST"])
    @gate
    def payments_cancel_line(line_id):
        require_csrf()
        with SessionFactory() as db:
            _account(db)
            line = db.get(pay.PaymentRequestLine, line_id) or abort(404)
            try:
                pay.cancel_line(db, line_id=line_id)
                db.commit()
                flash("Payment cancelled. Nothing was sent.", "info")
            except pay.PaymentError as exc:
                db.rollback()
                flash(str(exc), "error")
            return redirect(url_for("payments_batch", batch_id=line.batch_id))

    @app.route("/payments/recipients")
    @gate
    def payments_recipients():
        with SessionFactory() as db:
            _account(db)
            client, problem = _mercury()
            recipients = []
            if client is not None:
                try:
                    recipients = sorted(client.get_recipients(), key=lambda r: r.name.casefold())
                except mercury.MercuryConnectorError as exc:
                    problem = f"Mercury recipients not available: {exc}"
            names = {r.id: r.name for r in recipients}
            return render_template("payments_recipients.html", payees=pay.employee_payees(db),
                                   supplier_payees=pay.supplier_payees(db), recipients=recipients,
                                   recipient_names=names, mercury_problem=problem)

    @app.route("/payments/recipients/link", methods=["POST"])
    @gate
    def payments_link_recipient():
        require_csrf()
        with SessionFactory() as db:
            account = _account(db)
            client, problem = _mercury()
            if client is None:
                flash(f"Not linked. {problem}", "error")
                return redirect(url_for("payments_recipients"))
            try:
                known = {r.id for r in client.get_recipients()}
                if request.form.get("supplier_id"):
                    pay.link_supplier_recipient(db, actor_id=account.id, supplier_id=int(request.form["supplier_id"]),
                                                provider_recipient_id=request.form.get("recipient_id", ""), known_recipient_ids=known)
                else:
                    pay.link_recipient(db, actor_id=account.id, employee_id=int(request.form.get("employee_id", "0")),
                                       provider_recipient_id=request.form.get("recipient_id", ""), known_recipient_ids=known)
                db.commit()
                flash("Linked.", "info")
            except (pay.PaymentError, ValueError, mercury.MercuryConnectorError) as exc:
                db.rollback()
                flash(f"Not linked. {exc}", "error")
            return redirect(url_for("payments_recipients"))

    @app.route("/payments/settings", methods=["GET", "POST"])
    @gate
    def payments_settings():
        with SessionFactory() as db:
            account = _account(db)
            if not account.is_admin:
                abort(403)
            client, problem = _mercury()
            accounts = []
            if client is not None:
                try:
                    accounts = client.get_accounts()
                except mercury.MercuryConnectorError as exc:
                    problem = f"Mercury accounts not available: {exc}"
            if request.method == "POST":
                require_csrf()
                try:
                    pay.set_source(db, actor_id=account.id, provider_account_id=request.form.get("provider_account_id", ""),
                        paying_legal_entity_id=int(request.form.get("paying_legal_entity_id") or 0),
                        max_line_amount_minor=pay.parse_amount_minor(request.form.get("max_amount", "")),
                        label=request.form.get("label"), known_account_ids={a.id for a in accounts})
                    db.commit()
                    flash("Payments account saved.", "info")
                    return redirect(url_for("payments_settings"))
                except (pay.PaymentError, ValueError) as exc:
                    db.rollback()
                    flash(str(exc), "error")
            entities = list(db.scalars(select(m.LegalEntity).where(m.LegalEntity.status == "ACTIVE").order_by(m.LegalEntity.legal_name)))
            source = pay.active_source(db)
            return render_template("payments_settings.html", accounts=accounts, entities=entities, source=source,
                                   entity_names={e.id: e.legal_name for e in entities}, mercury_problem=problem,
                                   money=pay.money)
