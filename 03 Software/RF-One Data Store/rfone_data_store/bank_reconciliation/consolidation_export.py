"""Authoritative export status for WHOLE-BANK consolidations.

The accepted version is immutable. A movement may be used by the monthly
export only while its current bank/accounting identity still matches the
LATEST consolidation record. Individual confirmation is not required.
"""
from __future__ import annotations

import json
from sqlalchemy import inspect, select, text

from .. import models as m


def valid_consolidated_ids(session, transactions, explanations=None, allocations=None):
    if not transactions:
        return set()
    if not inspect(session.connection()).has_table("bank_consolidations"):
        return set()
    latest = session.execute(text("""
        SELECT id FROM bank_consolidations ORDER BY id DESC LIMIT 1
    """)).scalar_one_or_none()
    if latest is None:
        return set()
    ids = {t.id for t in transactions}
    rows = session.execute(text("""
        SELECT transaction_id, row_json FROM bank_consolidation_records
        WHERE consolidation_id = :version
    """), {"version": latest}).all()
    stored = {}
    for tid, raw in rows:
        if tid in ids:
            stored[tid] = json.loads(raw)
    if not stored:
        return set()
    if explanations is None:
        exids = {t.explanation_id for t in transactions if t.explanation_id}
        explanations = {e.id: e for e in session.scalars(
            select(m.BankTransactionExplanation).where(
                m.BankTransactionExplanation.id.in_(exids)))}
    if allocations is None:
        allocations = {}
        for a in session.scalars(select(m.BankTransactionAllocation).where(
                m.BankTransactionAllocation.financial_transaction_id.in_(list(ids)))):
            allocations.setdefault(a.financial_transaction_id, []).append(a)

    approved = set()
    for t in transactions:
        original = stored.get(t.id)
        if not original:
            continue
        e = explanations.get(t.explanation_id)
        if not e or not e.occurrence_id or not e.transaction_reason_id:
            continue
        assignments = allocations.get(t.id, [])
        if len(assignments) != 1:
            continue
        a = assignments[0]
        if original.get("version") != [t.explanation_id, [a.id]]:
            continue
        date = str(t.posting_date or t.transaction_date or "")
        if (original.get("date") != date
                or original.get("amount") != t.amount_minor
                or original.get("accountId") != t.payment_instrument_id
                or original.get("description") != (t.description_original or "")
                or original.get("whoId") != e.occurrence_id
                or original.get("whyId") != e.transaction_reason_id
                or original.get("companyId") != a.reporting_entity_id
                or original.get("payerId") != a.payer_legal_entity_id):
            continue
        if original.get("what") != e.accounting_classification_name_snapshot:
            continue
        if original.get("memo") != t.source_memo:
            continue
        if original.get("reference") != (t.reference or t.external_transaction_id):
            continue
        # Reject records modified in place, despite retaining their id.
        if (original.get("intercompany") != a.intercompany_outcome
                or original.get("dueFrom") != a.intercompany_due_from_code_snapshot
                or original.get("dueTo") != a.intercompany_due_to_code_snapshot):
            continue
        approved.add(t.id)
    return approved
