"""Fail-closed stage patch for legacy confirm endpoints and export gates."""
from pathlib import Path
import sys


def once(src, old, new, label):
    count = src.count(old)
    if count != 1:
        raise AssertionError(f"{label}: expected one anchor; found {count}: {old[:100]!r}")
    return src.replace(old, new, 1)


def patch_routes(src):
    s = once(src,
        "import json\n", "import json\nimport re\n", "bank_movements.py")
    s = once(s,
        "from flask import request, jsonify, render_template",
        "from flask import request, jsonify, render_template, redirect", "bank_movements.py")
    hook = """    @app.before_request
    def legacy_row_confirmation_retired():
        # Block the old per-row and selected-row CONFIRM/SAVE workflow,
        # not import confirmation, matching of transfers or other Bank tasks.
        path = request.path
        if request.method == 'GET' and path == '/bank/reconciliation':
            return redirect('/bank/movimenti', code=303)
        if request.method != 'POST':
            return None
        obsolete = (
            re.fullmatch(r'/bank/reconciliation/\\d+/(confirm|save|for-whom|reopen)', path)
            or re.fullmatch(r'/bank/transactions/\\d+/(who-why|reclassify)', path)
            or path == '/bank/transactions/who-why/bulk'
        )
        if obsolete:
            return jsonify(
                error='Le conferme per singolo movimento o selezione non esistono più. '
                      'Modifica i dati in Movimenti; poi usa Consolida Bank.'
            ),410
        return None

"""
    s = once(s,
        "def install(app,gate,current_account):\n",
        "def install(app,gate,current_account):\n" + hook, "bank_movements.py")
    compile(s, "bank_movements.py", "exec")
    return s


def patch_status(src):
    label = "reconciliation_status.py"
    old = """    return {
        t.id: status_of(t, explanations.get(t.explanation_id), allocations.get(t.id, []))
        for t in transactions
    }"""
    new = """    current = {
        t.id: status_of(t, explanations.get(t.explanation_id), allocations.get(t.id, []))
        for t in transactions
    }
    # A BANK consolidation approves the complete version, not each row.
    # Only records still identical to that latest version are exportable.
    from .consolidation_export import valid_consolidated_ids
    for transaction_id in valid_consolidated_ids(
            session, transactions, explanations, allocations):
        current[transaction_id] = CONFIRMED
    return current"""
    s = once(src, old, new, label)
    compile(s, label, "exec")
    return s


def patch_export(src):
    label = "export.py"
    old = """    return set(session.scalars(
        select(m.BankTransactionExplanation.id).where(
            m.BankTransactionExplanation.id.in_(explanation_ids),
            m.BankTransactionExplanation.decision_status.in_(recognition.RESOLVED_DECISION_STATUSES),
        )
    ).all())"""
    new = """    decided = set(session.scalars(
        select(m.BankTransactionExplanation.id).where(
            m.BankTransactionExplanation.id.in_(explanation_ids),
            m.BankTransactionExplanation.decision_status.in_(recognition.RESOLVED_DECISION_STATUSES),
        )
    ).all())
    from .consolidation_export import valid_consolidated_ids
    approved = valid_consolidated_ids(session, transactions)
    decided.update(t.explanation_id for t in transactions
                   if t.id in approved and t.explanation_id is not None)
    return decided"""
    s = once(src, old, new, label)
    compile(s, label, "exec")
    return s


if __name__ == "__main__":
    if len(sys.argv) != 7:
        raise SystemExit("usage: patch PY_IN PY_OUT STATUS_IN STATUS_OUT EXPORT_IN EXPORT_OUT")
    pi, po, si, so, ei, eo = map(Path, sys.argv[1:])
    po.write_text(patch_routes(pi.read_text(encoding="utf-8")), encoding="utf-8")
    so.write_text(patch_status(si.read_text(encoding="utf-8")), encoding="utf-8")
    eo.write_text(patch_export(ei.read_text(encoding="utf-8")), encoding="utf-8")
    print("BANK_CONSOLIDATION_LEGACY_ROUTES_AND_EXPORT_PATCH_OK")
