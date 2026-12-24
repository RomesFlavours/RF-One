"""Carica e riconcilia. All reads and explicit confirmations use the current Bank session."""
from collections import defaultdict
from datetime import date

from flask import flash, redirect, render_template, request, url_for
from sqlalchemy import select, func, text
from rfone_data_store import models as m
from rfone_data_store.bank_reconciliation import (
    bank_work_coverage as coverage, manual_reconciliation, recognition, service,
)


def overview(db):
    check = coverage.completeness(db)
    instruments = {i.id: i for i in db.scalars(select(m.PaymentInstrument))}
    periods = {fp.batch_id: fp for s in check.sources for fp in s.files}
    files = []
    for batch in db.scalars(select(m.BankImportBatch).order_by(
            m.BankImportBatch.uploaded_at.desc(), m.BankImportBatch.id.desc())):
        state = service.compute_batch_review_state(db, batch)
        instrument = instruments.get(batch.payment_instrument_id)
        files.append(dict(id=batch.id, batch_id=batch.id, file_name=batch.original_file_name,
                          kind_label=batch.detected_format, rows=batch.row_count,
                          source_id=batch.payment_instrument_id,
                          source=instrument.display_name if instrument else None,
                          state=state, month=batch.date_range_start or batch.uploaded_at))
    waiting = [f for f in files if f["state"].action]
    t = m.FinancialTransaction
    total, known, reviewed = db.execute(select(func.count(t.id), func.count(t.explanation_id),
        func.count(t.id).filter(t.review_status == "REVIEWED"))).one()
    return dict(check=check, files=files, periods=periods, waiting=waiting,
                ready=check.ready and not waiting, answer_labels=coverage.ANSWER_LABELS,
                total=total, known=known, reviewed=reviewed)


def proposals(db):
    """Only propose for rows with no explanation. Never reinterpret a saved decision."""
    normalize = recognition.normalize_description_for_recognition
    T, E = m.FinancialTransaction, m.BankTransactionExplanation
    who = {w.id: w for w in db.scalars(select(m.BankOccurrence).where(m.BankOccurrence.status == "ACTIVE"))}
    why = {w.id: w for w in db.scalars(select(m.BankTransactionReason).where(m.BankTransactionReason.status == "ACTIVE"))}
    learned = defaultdict(set)
    choices = defaultdict(set)
    def key(t):
        return (t.payment_instrument_id, t.amount_minor < 0, normalize(t.description_original),
                normalize(t.source_memo or ""))
    for t, e in db.execute(select(T, E).join(E, T.explanation_id == E.id).where(
            T.review_status == "REVIEWED", E.decision_source == "HUMAN")):
        if e.occurrence_id in who and e.transaction_reason_id in why:
            learned[key(t)].add((e.occurrence_id, e.transaction_reason_id))
            choices[e.occurrence_id, t.amount_minor < 0].add(e.transaction_reason_id)
    names = [(i, ' '+normalize(w.canonical_name)+' ') for i,w in who.items()
             if len(normalize(w.canonical_name)) >= 5]
    result = []
    for t in db.scalars(select(T).where(T.explanation_id.is_(None),
            T.review_status == "REQUIRES_REVIEW", T.accounting_status == "CANONICAL",
            T.duplicate_status.is_distinct_from("CONFIRMED_DUPLICATE")).order_by(T.posting_date, T.id)):
        history = learned[key(t)]
        if len(history) == 1:
            w, r = next(iter(history))
            origin = "Stessa descrizione e conto"
        elif not history:
            hits = [i for i, name in names if name in ' '+key(t)[2]+' ']
            if len(hits) != 1:
                continue
            w = hits[0]
            reasons = choices[w, t.amount_minor < 0]
            r = next(iter(reasons)) if len(reasons) == 1 else who[w].default_transaction_reason_id
            origin = "Nome WHO nella descrizione"
        else:
            continue
        if r in why:
            result.append(dict(tx=t, who=who[w], why=why[r], origin=origin,
                               key=f"{t.id}:{w}:{r}"))
    return result


def register(app, gate, SessionFactory, current_account, require_csrf):
    import bank_enrichment_routes
    bank_enrichment_routes.register(app, gate, SessionFactory, current_account, require_csrf)

    def show(db, preview=False):
        state = overview(db)
        if preview and not state["ready"]:
            flash("Completa prima le richieste bloccanti.", "error")
            preview = False
        return render_template("bank_work.html", **state, preview=preview,
                               enrichment_sources=bank_enrichment_routes.SOURCES,
                               enrichment_saved=bank_enrichment_routes.history(db),
                               proposals=proposals(db) if preview else [])

    @app.route("/bank/work")
    @gate
    def bank_work():
        with SessionFactory() as db:
            return show(db, request.args.get("preview") == "1")

    @app.route("/bank/work/fact", methods=["POST"])
    @gate
    def bank_work_fact():
        require_csrf()
        with SessionFactory() as db:
            try:
                sid = request.form.get("source_id", type=int)
                fact = request.form.get("fact")
                start = date.fromisoformat(request.form.get("start", ""))
                end = date.fromisoformat(request.form.get("end") or start.isoformat())
                check = coverage.completeness(db)
                allowed = {(g.source_id, a, g.after if a == "IN_USE_SINCE" else g.start,
                            g.after if a == "IN_USE_SINCE" else g.end)
                           for g in check.gaps for a in g.answers}
                allowed.update((u["source_id"], "NO_MOVEMENTS", u["start"], u["end"])
                               for u in check.uncertainties if not u.get("tail"))
                batch = request.form.get("batch_id", type=int)
                if fact == "STATEMENT_PERIOD":
                    if not any(s.source_id == sid and fp.batch_id == batch and fp.basis == "MOVEMENTS"
                               for s in check.sources for fp in s.files):
                        raise ValueError("Verifica il file e il periodo indicato.")
                elif (sid, fact, start, end) not in allowed:
                    raise ValueError("Richiesta scaduta. Ricontrolla le date.")
                coverage.record_fact(db, source_id=sid, fact=fact, start=start, end=end,
                                     batch_id=batch, account_id=current_account(db).id)
                db.commit()
                flash("Copertura aggiornata.", "success")
            except ValueError as error:
                db.rollback()
                flash(str(error), "error")
        return redirect(url_for("bank_work", _anchor="check"))

    @app.route("/bank/work/reconcile", methods=["POST"])
    @gate
    def bank_work_reconcile():
        require_csrf()
        return redirect(url_for("bank_work", preview=1, _anchor="reconcile"))

    @app.route("/bank/work/confirm", methods=["POST"])
    @gate
    def bank_work_confirm():
        require_csrf()
        selected = set(request.form.getlist("proposal"))
        with SessionFactory() as db:
            # Hold the local write lock while we revalidate the selected proposals.
            if db.get_bind().dialect.name == "sqlite":
                db.execute(text("UPDATE financial_transactions SET id=id WHERE 0"))
            options = {p["key"]:p for p in proposals(db)} if overview(db)["ready"] else {}
            if not selected or not selected.issubset(options):
                flash("Seleziona proposte ancora valide.", "error")
            else:
                try:
                    account = current_account(db)
                    for key in sorted(selected):
                        p = options[key]
                        manual_reconciliation.reconcile_who_why(db, transaction_id=p["tx"].id,
                            occurrence_id=p["who"].id, reason_id=p["why"].id, account_id=account.id)
                    db.commit()
                    flash(f"Proposte confermate: {len(selected)}.", "success")
                except ValueError as error:
                    db.rollback()
                    flash(str(error), "error")
        return redirect(url_for("bank_work", preview=1, _anchor="reconcile"))

    return show
