"""Authoritative export status for WHOLE-BANK consolidations.

The accepted version is immutable. A movement may be used by the monthly
export only while its current bank/accounting identity still matches the
LATEST consolidation record. Individual confirmation is not required.
"""
from __future__ import annotations

import json
from hashlib import sha256
from sqlalchemy import inspect, select, text

from .. import models as m


def _active_catalog_hash(session):
    """Reproduce the exact Bank catalog version fingerprint used on consolidation."""
    accounts={x.id:x for x in session.scalars(select(m.BankAccountingClassification))}
    whos={x.id:x.canonical_name for x in session.scalars(select(m.BankOccurrence))
          if x.status == "ACTIVE"}
    reasons={}
    for x in session.scalars(select(m.BankTransactionReason)):
        dest=accounts.get(x.accounting_classification_id)
        if x.status=="ACTIVE" and (dest is None or dest.is_posting_account):
            reasons[x.id]={"name":x.name,"code":x.code,
                           "description":x.description,
                           "what":dest.name if dest else None}
    companies={x.id:x.name for x in session.scalars(select(m.ReportingEntity))
               if x.status=="ACTIVE"}
    payload=json.dumps({"who":whos,"why":reasons,"company":companies},
                       sort_keys=True,ensure_ascii=False)
    return sha256(payload.encode()).hexdigest()


def valid_consolidated_ids(session, transactions, explanations=None, allocations=None):
    if not transactions:
        return set()
    if not inspect(session.connection()).has_table("bank_consolidations"):
        return set()
    latest = session.execute(text("""
        SELECT id, catalog_hash FROM bank_consolidations
        ORDER BY id DESC LIMIT 1
    """)).mappings().first()
    if latest is None:
        return set()
    if inspect(session.connection()).has_table("bank_occurrences"):
        if latest["catalog_hash"] != _active_catalog_hash(session):
            # A renamed, removed or remapped WHY invalidates the approved version.
            return set()
    ids = {t.id for t in transactions}
    rows = session.execute(text("""
        SELECT transaction_id, row_json FROM bank_consolidation_records
        WHERE consolidation_id = :version
    """), {"version": latest["id"]}).all()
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
