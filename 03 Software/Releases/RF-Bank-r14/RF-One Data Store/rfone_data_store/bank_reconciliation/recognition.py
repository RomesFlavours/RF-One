"""Bank Reconciliation decisions (BANK_RECONCILIATION_EXPERT_SYSTEM_001).

The ONE place a reconciliation decision row is written — WHO
(`BankOccurrence`), WHY (`BankTransactionReason`) and the WHAT derived from
that WHY — for a person (`record_human_decision`, `reclassify_transaction`)
and for an AI rule (`ai_rule_operations`, through `_create_decision_row`).

Since BANK_RULES_RESET_001 Bank classifies only through AI Rules and by a
person. The old deterministic recognition engine that used to live here
(recognition rules learned from confirmations, rule matching, the automatic
proposal at import) was removed with the rest of the old rule system; the
text normalization below is kept because the AI rules and the WHO tools
still read it.

This module never derives cost family, cost type, or purchase composition
— those remain exclusively an invoice-side concern (Invoice Intake/
Purchased); `BankOccurrence`/`BankTransactionReason` carry no such field.

Phase 4B (Product Owner Decision 1): every decision row also captures an
immutable Kermali export snapshot (Decision 8) and keeps
`FinancialTransaction.explanation_id` pointed at whichever row is current
(Decision 6); the decision history is append-only.

BANK_RECONCILIATION_WHO_WHY_WHAT_001 — hierarchical classification:

* WHO never determines WHY (BANK_WHO_WHY_INVARIANT_001): a person chooses
  the WHY of each transaction, and `BankOccurrence.default_transaction_
  reason_id` is never applied as the resolution;
* every decision row snapshots the WHY name and the WHAT (id, code, name,
  statement type) alongside the Occurrence/Kermali snapshot, so an
  already-confirmed transaction never changes meaning when the vocabulary
  is edited;
* a human may apply an updated chain to a historical transaction only
  through `reclassify_transaction`, which appends a new HUMAN_RECLASSIFIED
  decision and never rewrites the one it supersedes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from . import classification as classification_service
from . import why_catalog

UTC = timezone.utc

EXACT_NORMALIZED_DESCRIPTION = "EXACT_NORMALIZED_DESCRIPTION"
CONTAINS_TEXT = "CONTAINS_TEXT"
PREFIX = "PREFIX"

DEBIT = "DEBIT"
CREDIT = "CREDIT"

# Exportable/resolved decision states — everything else blocks export.
RESOLVED_DECISION_STATUSES = (
    "AUTO_APPLIED", "HUMAN_CONFIRMED", "HUMAN_OVERRIDDEN", "HUMAN_RECLASSIFIED",
)

# "Prudent" punctuation normalization: characters that vary between export
# formats of the SAME merchant/description (Chase inserts `*`, `#`, extra
# dots/commas inconsistently — spec §3, observed real-file evidence) are
# collapsed to a single space. Digits are never touched — an order number,
# invoice number, or store number may be exactly what distinguishes two
# otherwise-identical descriptions.
_PUNCTUATION_NOISE_RE = re.compile(r"[^A-Z0-9 ]+")
_WHITESPACE_RE = re.compile(r"\s+")


# Which text a rule reads (BANK_MEMO_PURPOSE_CLASSIFICATION_001).
DESCRIPTION = "DESCRIPTION"
MEMO = "MEMO"


def normalize_memo_for_recognition(raw: str | None) -> str:
    """The same normalization the description gets, applied to the memo.

    Separate function so the two are never accidentally concatenated: a
    memo rule must match memo text and nothing else."""
    return normalize_description_for_recognition(raw or "")


def normalize_description_for_recognition(raw: str) -> str:
    """Deterministic, testable normalization used ONLY for recognition
    matching (spec §3 of this task) — a DIFFERENT function from
    `service.normalize_description` (duplicate-detection fingerprinting),
    which must keep its own existing behavior unchanged. The original
    `description_original` on the transaction is never modified by this
    function or its caller."""
    text = (raw or "").strip().upper()
    text = _PUNCTUATION_NOISE_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


def direction_for_amount(amount_minor: int) -> str:
    return DEBIT if amount_minor < 0 else CREDIT


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


def _capture_snapshot(
    session: Session, *, occurrence_id: int | None, transaction_reason_id: int | None,
    accounting_classification_id: int | None = None,
) -> dict:
    """Canonical Financial Model Convergence — Phase 4B (Product Owner
    Decision 8). Reads `BankOccurrence.canonical_name` and the selected
    Reason's `BankTransactionReasonExportMapping` (if any) ONCE, at
    decision time, and returns them as plain values to be stored on the
    new decision row. Never re-read from those tables afterward — a later
    rename/edit of either must never change an already-decided
    transaction's historical Kermali output. Absence of a value (no
    Occurrence, or a Reason with no configured Export Mapping yet) is
    preserved as NULL, never guessed.

    BANK_RECONCILIATION_WHO_WHY_WHAT_001 extends the same rule to the
    WHY name and the WHAT: the accounting classification's id, code,
    name and statement type are captured here too, so editing the
    WHO -> WHY or WHY -> WHAT association later changes only FUTURE
    classifications. An absent WHAT stays NULL and is never invented.

    BANK_RECONCILIATION_STANDARDS_001: `accounting_classification_id`, when
    given, is the EFFECTIVE destination a human chose for this transaction or
    a Standard supplied — snapshotted instead of the WHY's own mapping, which
    is never modified. The caller records which of the two it is in
    `accounting_destination_source`."""
    chosen_destination_id = accounting_classification_id
    occurrence_name_snapshot = None
    if occurrence_id is not None:
        occurrence = session.get(m.BankOccurrence, occurrence_id)
        if occurrence is not None:
            occurrence_name_snapshot = occurrence.canonical_name

    food_cost_snapshot = operative_snapshot = deductible_snapshot = what_label_snapshot = None
    transaction_reason_name_snapshot = None
    accounting_classification_id = None
    accounting_classification_code_snapshot = None
    accounting_classification_name_snapshot = None
    accounting_statement_type_snapshot = None
    if transaction_reason_id is not None:
        mapping = session.scalars(
            select(m.BankTransactionReasonExportMapping).where(
                m.BankTransactionReasonExportMapping.bank_transaction_reason_id == transaction_reason_id,
            )
        ).first()
        if mapping is not None:
            food_cost_snapshot = mapping.food_cost
            operative_snapshot = mapping.operative
            deductible_snapshot = mapping.deductible
            what_label_snapshot = mapping.what_label

        reason = session.get(m.BankTransactionReason, transaction_reason_id)
        if reason is not None:
            transaction_reason_name_snapshot = reason.name
            destination_id = (chosen_destination_id if chosen_destination_id is not None
                              else reason.accounting_classification_id)
            what = (
                session.get(m.BankAccountingClassification, destination_id)
                if destination_id is not None else None
            )
            if what is not None:
                accounting_classification_id = what.id
                accounting_classification_code_snapshot = what.code
                accounting_classification_name_snapshot = what.name
                accounting_statement_type_snapshot = what.statement_type

    return {
        "occurrence_name_snapshot": occurrence_name_snapshot,
        "food_cost_snapshot": food_cost_snapshot,
        "operative_snapshot": operative_snapshot,
        "deductible_snapshot": deductible_snapshot,
        "what_label_snapshot": what_label_snapshot,
        "transaction_reason_name_snapshot": transaction_reason_name_snapshot,
        "accounting_classification_id": accounting_classification_id,
        "accounting_classification_code_snapshot": accounting_classification_code_snapshot,
        "accounting_classification_name_snapshot": accounting_classification_name_snapshot,
        "accounting_statement_type_snapshot": accounting_statement_type_snapshot,
    }


def _create_decision_row(
    session: Session, txn: "m.FinancialTransaction", *,
    occurrence_id: int | None, transaction_reason_id: int | None,
    decision_source: str, decision_status: str, confidence: str | None, explanation_notes: str,
    confirmed_by_account_id: int | None = None, confirmed_at: datetime | None = None,
    accounting_classification_id: int | None = None,
    accounting_destination_source: str = m.DESTINATION_SOURCE_WHY,
) -> "m.BankTransactionExplanation":
    """Always INSERTs a new row — never updates an existing one in place.
    This is what makes the decision history an audit trail: a transaction's
    "current" decision is simply its highest-id row (`get_current_explanation`).

    Canonical Financial Model Convergence — Phase 4B (Product Owner
    Decision 6): this is the ONE place a canonical decision row is ever
    created, for both RULE and HUMAN decisions — so it is also the ONE
    place that captures the immutable snapshot (Decision 8) and keeps
    `FinancialTransaction.explanation_id` pointed at whichever row is now
    current (Decision 6). No prior row is ever updated."""
    snapshot = _capture_snapshot(
        session, occurrence_id=occurrence_id, transaction_reason_id=transaction_reason_id,
        accounting_classification_id=accounting_classification_id,
    )
    row = m.BankTransactionExplanation(
        financial_transaction_id=txn.id,
        occurrence_id=occurrence_id,
        transaction_reason_id=transaction_reason_id,
        decision_source=decision_source,
        decision_status=decision_status,
        confidence=confidence,
        explanation_notes=explanation_notes,
        confirmed_by_account_id=confirmed_by_account_id,
        confirmed_at=confirmed_at,
        accounting_destination_source=accounting_destination_source,
        **snapshot,
    )
    session.add(row)
    session.flush()
    txn.explanation_id = row.id
    if decision_source == "HUMAN" and confirmed_at is not None:
        session.info["bank_confirmed_pending"] = True
    session.flush()
    return row


def get_current_explanation(
    session: Session, *, financial_transaction_id: int,
) -> "m.BankTransactionExplanation | None":
    """The transaction's current decision — the most recently created
    per-decision row, if any. Older rows are never deleted or updated;
    they remain queryable as history (spec: "conserva evidenza della
    regola precedente")."""
    return session.scalars(
        select(m.BankTransactionExplanation)
        .where(m.BankTransactionExplanation.financial_transaction_id == financial_transaction_id)
        .order_by(m.BankTransactionExplanation.id.desc())
    ).first()


@dataclass
class HumanDecisionRequest:
    """A human decision on one transaction. The human names the WHO, and the
    WHY when they choose one; the WHAT always derives from that Why. A Who's
    default Why is never applied (BANK_FINAL_RELEASE_BLOCKERS_001): with no
    Why chosen the decision records the Who and leaves the Why open."""

    transaction_id: int
    occurrence_id: int
    confirmed_by_account_id: int | None
    # BANK_CANONICAL_WHY_AND_WHO_RELATIONSHIPS_001 §21-§23 — the WHY the
    # operator chose for THIS transaction.
    #
    # When set, that Why is used and the WHO <-> WHY association is
    # recorded, so the same Why is offered first next time. The WHAT then
    # DERIVES from the Why and is never chosen separately: if the mapping
    # is wrong the central Why definition is fixed, not this transaction.
    #
    # When None, only the Who is recorded; the Why stays for a human.
    transaction_reason_id: int | None = None
    # BANK_RECONCILIATION_STANDARDS_001 — the EFFECTIVE accounting destination
    # the operator chose for THIS transaction, if any. When it equals the
    # WHY's own mapping the decision is recorded as WHY-derived; when it
    # differs it is a transaction-level exception (TRANSACTION). The WHY's
    # master mapping is never changed by it.
    accounting_classification_id: int | None = None
    notes: str | None = None


def record_human_decision(session: Session, request: HumanDecisionRequest) -> "m.BankTransactionExplanation":
    """The single entry point for every human confirm/correct action (spec
    FASE 5). Determines CONFIRMED vs OVERRIDDEN by comparing to the
    transaction's current decision; never edits a prior row, never
    retroactively touches any other transaction."""
    txn = session.get(m.FinancialTransaction, request.transaction_id)
    if txn is None:
        raise ValueError(f"FinancialTransaction {request.transaction_id} not found")
    occurrence = session.get(m.BankOccurrence, request.occurrence_id)
    if occurrence is None:
        raise ValueError(f"BankOccurrence {request.occurrence_id} not found")
    if occurrence.status != "ACTIVE":
        raise ValueError(
            f"Who {occurrence.canonical_name!r} is inactive. Reactivate it in Bank > "
            "Classification, or choose another Who."
        )

    # The WHY is either the one the operator chose for this transaction, or
    # the Who's default chain. The WHAT is DERIVED from that Why in both
    # cases — never chosen independently, and never taken from the Who.
    if request.transaction_reason_id is not None:
        reason = session.get(m.BankTransactionReason, request.transaction_reason_id)
        if reason is None:
            raise ValueError(f"Why {request.transaction_reason_id} does not exist.")
        if reason.status != "ACTIVE":
            raise ValueError(f"Why {reason.code} — {reason.name} is inactive.")
        # Read by id, not through the relationship: a mapping edited earlier
        # in this same session must be the one used.
        what = (session.get(m.BankAccountingClassification, reason.accounting_classification_id)
                if reason.accounting_classification_id is not None else None)
        # BANK_WHY_WITHOUT_WHAT_001 — a WHY with no accounting destination yet
        # is a complete Bank answer (WHO + WHY); the decision's WHAT stays NULL
        # until bookkeeping assigns one. Never invented.
        if what is not None and not what.is_posting_account:
            raise ValueError(
                f"Why {reason.code} resolves to {what.code}, a reporting group, which "
                "nothing may be posted to."
            )
        # An explicit choice IS the human confirming this purpose for this
        # counterparty: recorded additively, never replacing another.
        why_catalog.associate(
            session, occurrence_id=request.occurrence_id,
            transaction_reason_id=reason.id, source="HUMAN",
        )
        destination_source = m.DESTINATION_SOURCE_WHY
        if (request.accounting_classification_id is not None
                and (what is None or request.accounting_classification_id != what.id)):
            chosen = session.get(m.BankAccountingClassification, request.accounting_classification_id)
            if chosen is None:
                raise ValueError(f"WHAT {request.accounting_classification_id} does not exist.")
            current = get_current_explanation(session, financial_transaction_id=txn.id)
            keeps_current = (current is not None
                             and current.accounting_classification_id == chosen.id)
            # A transaction-level choice is a P&L WHAT. The only other value
            # accepted is the destination this transaction ALREADY has (e.g. a
            # preserved Balance Sheet destination), so nothing is converted.
            if not (chosen.is_what or keeps_current):
                raise ValueError(
                    f"{chosen.code} — {chosen.name} is not a P&L WHAT that can be chosen for a "
                    "transaction."
                )
            what = chosen
            destination_source = m.DESTINATION_SOURCE_TRANSACTION
        chain = classification_service.ResolvedChain(
            occurrence, transaction_reason=reason, accounting_classification=what,
        )
    else:
        # BANK_FINAL_RELEASE_BLOCKERS_001 — WHO DOES NOT DETERMINE WHY. With
        # no Why chosen, the human has confirmed WHO the counterparty is and
        # nothing else: the Who's default Why is never applied. The decision
        # records the Who and leaves the Why for a human (NEEDS_HUMAN_REVIEW).
        reason = what = None
        destination_source = m.DESTINATION_SOURCE_WHY

    previous = get_current_explanation(session, financial_transaction_id=txn.id)

    # "Confirm" = the human's chosen Who matches what was already proposed
    # (whether that proposal was a firm AUTO_APPLIED result or merely
    # SUGGESTED) — HUMAN_CONFIRMED either way.
    # "Correct" = previous had a concrete proposed Who (i.e. was not
    # NEEDS_HUMAN_REVIEW, which proposes nothing) and the human chose a
    # DIFFERENT one — HUMAN_OVERRIDDEN.
    same_outcome_as_previous = (
        previous is not None and previous.occurrence_id == request.occurrence_id
    )
    is_correction = (
        previous is not None
        and not same_outcome_as_previous
        and previous.occurrence_id is not None
    )

    decision_status = "HUMAN_OVERRIDDEN" if is_correction else "HUMAN_CONFIRMED"
    if reason is None:
        decision_status = "NEEDS_HUMAN_REVIEW"

    notes_parts = [request.notes] if request.notes else []
    if previous is not None:
        notes_parts.append(
            f"Previous decision: id={previous.id}, source={previous.decision_source}, "
            f"status={previous.decision_status}, occurrence={previous.occurrence_id}, "
            f"reason={previous.transaction_reason_id}."
        )
    else:
        notes_parts.append("No previous decision existed for this transaction.")

    confirmed_at = datetime.now(UTC)

    if reason is not None:
        notes_parts.append(
            f"Chosen: Who {occurrence.canonical_name!r} -> Why {reason.name!r} "
            + (f"-> What {what.code} ({what.name}, {what.statement_type})." if what is not None
               else "-> no accounting destination yet (bookkeeping pending).")
        )
    else:
        notes_parts.append(
            f"Who {occurrence.canonical_name!r} confirmed. No Why was chosen and none is taken "
            "from the Who: the Why of this transaction still needs a human decision."
        )

    return _create_decision_row(
        session, txn, occurrence_id=request.occurrence_id,
        transaction_reason_id=reason.id if reason is not None else None,
        decision_source="HUMAN", decision_status=decision_status,
        confidence="HIGH" if reason is not None else None, explanation_notes=" ".join(notes_parts),
        confirmed_by_account_id=request.confirmed_by_account_id, confirmed_at=confirmed_at,
        # An explicit destination only for a TRANSACTION exception; otherwise
        # the snapshot derives it from the WHY exactly as before.
        accounting_classification_id=(what.id if destination_source == m.DESTINATION_SOURCE_TRANSACTION
                                      else None),
        accounting_destination_source=destination_source,
    )


# ---------------------------------------------------------------------------
# Explicit reclassification of an already-decided transaction
# ---------------------------------------------------------------------------


def reclassify_transaction(
    session: Session, *, transaction_id: int, confirmed_by_account_id: int | None,
    occurrence_id: int | None = None, notes: str | None = None,
) -> "m.BankTransactionExplanation":
    """BANK_RECONCILIATION_WHO_WHY_WHAT_001 — the `Reclassify` action.

    Editing a Who -> Why or a Why -> What association changes FUTURE
    classifications only; an already-confirmed transaction keeps the
    snapshot it was decided with, and nothing ever changes it silently.
    This function is the one explicit way a human applies the CURRENT
    chain to a historical transaction — and it does so by APPENDING a new
    `HUMAN_RECLASSIFIED` decision row, leaving the superseded decision
    exactly as it was, still queryable as history.

    `occurrence_id` defaults to the transaction's current Who: the normal
    case is "same Who, re-resolved through the chain as it is now".
    Passing a different Who is a correction, which
    `record_human_decision` already covers — so it is refused here, to
    keep the two actions distinguishable in the audit trail."""
    txn = session.get(m.FinancialTransaction, transaction_id)
    if txn is None:
        raise ValueError(f"FinancialTransaction {transaction_id} not found")

    previous = get_current_explanation(session, financial_transaction_id=txn.id)
    if previous is None or previous.occurrence_id is None:
        raise ValueError(
            "This transaction has no confirmed Who to reclassify. Select a Who first."
        )
    if occurrence_id is not None and occurrence_id != previous.occurrence_id:
        raise ValueError(
            "Reclassify re-resolves the SAME Who through the current chain. "
            "To change the Who itself, confirm a different Who instead."
        )
    # BANK_RECONCILIATION_STANDARDS_001 — only a destination DERIVED from the
    # WHY may be re-derived. One a human chose for this transaction is never
    # reset silently to the WHY's mapping.
    if previous.accounting_destination_source != m.DESTINATION_SOURCE_WHY:
        raise ValueError(
            "This transaction's accounting destination was chosen explicitly for this transaction; "
            "Reclassify only re-derives a destination that came from the WHY, so it was left unchanged."
        )

    occurrence = session.get(m.BankOccurrence, previous.occurrence_id)
    if occurrence is None:
        raise ValueError(f"BankOccurrence {previous.occurrence_id} no longer exists")

    # BANK_FINAL_RELEASE_BLOCKERS_001 — the Why is the one ALREADY decided
    # for this transaction; only its CURRENT Why -> What mapping is re-read.
    # The Who's default Why is never consulted.
    reason = (session.get(m.BankTransactionReason, previous.transaction_reason_id)
              if previous.transaction_reason_id is not None else None)
    if reason is None:
        raise ValueError(
            "This transaction has no Why yet. Choose its Why — a Who's default is never applied."
        )
    what = reason.accounting_classification
    if reason.status != "ACTIVE" or what is None or not what.is_posting_account:
        raise ValueError(
            f"Why {reason.code} — {reason.name} is inactive or has no postable accounting "
            "destination; fix the Why before reclassifying."
        )

    notes_parts = [notes] if notes else []
    notes_parts.append(
        f"Explicit reclassification of the existing Why {reason.name!r} (Who "
        f"{occurrence.canonical_name!r}) through its current mapping: What {what.code} ({what.name})."
    )
    notes_parts.append(
        f"Superseded decision: id={previous.id}, status={previous.decision_status}, "
        f"reason={previous.transaction_reason_id}, "
        f"what={previous.accounting_classification_code_snapshot or '—'}. That row is unchanged."
    )

    return _create_decision_row(
        session, txn, occurrence_id=occurrence.id, transaction_reason_id=reason.id,
        decision_source="HUMAN", decision_status="HUMAN_RECLASSIFIED",
        confidence="HIGH", explanation_notes=" ".join(notes_parts),
        confirmed_by_account_id=confirmed_by_account_id, confirmed_at=datetime.now(UTC),
    )


def propose_history(session, *, batch_id=None, ids=None):
    return learn_confirmed(session,batch_id=batch_id,ids=ids)
def reconcile_zelle(session):
    """Apply linked, completed outbound evidence as reviewable proposals."""
    import json
    from collections import defaultdict
    from sqlalchemy import inspect, text
    tables = inspect(session.connection())
    if not all(tables.has_table(n) for n in ('bank_enrichment_files','bank_enrichment_links')):
        return {}
    def norm(value):
        return ' '.join((value or '').upper().split())
    from .dynamic_why import migrate_pdf
    migrate_pdf(session)
    payments = {}
    for fid, raw in session.execute(text("SELECT id,parsed_json FROM bank_enrichment_files WHERE kind='zelle'")):
        for p in json.loads(raw).get('payments', []):
            if p.get('direction')=='OUT' and p.get('status')=='Completed' and not p.get('doubt') and not p.get('conflict') and p.get('recipient') and p.get('id') is not None:
                payments[fid,str(p['id'])] = p
    if not payments:
        return {}
    links = defaultdict(list)
    used = set()
    for tid,fid,ref in session.execute(text("""SELECT transaction_id,file_id,source_ref FROM bank_enrichment_links
            JOIN bank_enrichment_files ON file_id=bank_enrichment_files.id WHERE kind='zelle'""")):
        links[tid].append((fid,ref))
        used.add((fid,ref))
    T,E = m.FinancialTransaction,m.BankTransactionExplanation
    txns = list(session.scalars(select(T).where(T.description_original.ilike('Zelle payment to %'),
        T.amount_minor<0,T.accounting_status=='CANONICAL',T.duplicate_status.in_(['NONE','CONFIRMED_DISTINCT']))))
    by_key, by_tx = defaultdict(list),defaultdict(list)
    for ref,p in payments.items():
        by_key[p['sent_on'],p['amount_minor'],norm(p['recipient'])].append(ref)
    for t in txns:
        name = re.sub(r'\s+(?:JPM\w+|\d{8,})$', '',norm(t.description_original)[17:])
        by_tx[str(t.posting_date),-t.amount_minor,name].append(t.id)
    for key, tids in by_tx.items():
        refs = by_key.get(key,[])
        if len(tids)!=1 or len(refs)!=1 or tids[0] in links or refs[0] in used:
            continue
        fid,ref = refs[0]
        p = payments[fid,ref]
        detail = f"Zelle · {p['sent_on']} · {p['recipient']} · {p.get('memo') or ''} · pag. {p.get('page','')}"
        session.execute(text("""INSERT INTO bank_enrichment_links(transaction_id,file_id,source_ref,method,detail)
            VALUES (:t,:f,:r,'AUTO',:d)"""),dict(t=tids[0],f=fid,r=ref,d=detail))
        links[tids[0]].append(refs[0])
    names = defaultdict(list)
    for o in session.scalars(select(m.BankOccurrence).where(m.BankOccurrence.status=='ACTIVE')):
        names[norm(o.canonical_name)].append(o.id)
    protected = set(session.scalars(select(E.financial_transaction_id).where(E.decision_source=='HUMAN')))
    protected.update(session.scalars(select(m.BankTransactionAllocation.financial_transaction_id).where(
        m.BankTransactionAllocation.status=='COMPLETE')))
    from .zelle_adp_plus7 import ZelleADPIndex
    adp_index = ZelleADPIndex.load(session)
    if tables.has_table('bank_consolidations'):
        version=session.execute(text('SELECT max(id) FROM bank_consolidations')).scalar_one_or_none()
        if version is not None:
            protected.update(session.scalars(text('SELECT transaction_id FROM bank_consolidation_records WHERE consolidation_id=:v'),{'v':version}))
    eligible=[]
    for t in txns:
        if len(links.get(t.id,[]))!=1:
            continue
        ref=links[t.id][0]
        p=payments.get(ref)
        if not p or p['amount_minor']!=-t.amount_minor:
            continue
        ids=names[norm(p['recipient'])]
        if len(ids)!=1:
            continue
        who=ids[0]
        eligible.append((t,ref,who))
    added={}
    for t,ref,who in eligible:
        if t.id in protected or t.review_status=='REVIEWED':
            continue
        e=session.get(E,t.explanation_id) if t.explanation_id else None
        if e and (e.decision_source!='RULE' or e.decision_status!='NEEDS_HUMAN_REVIEW' or
                  e.occurrence_id!=who or e.confirmed_by_account_id or
                  e.accounting_destination_source=='TRANSACTION'):
            continue
        payment=payments.get(ref)
        proposed=adp_index.decide(
            recipient=payment.get('recipient') if payment else None,
            memo=payment.get('memo') if payment else None,
            transaction_date=t.posting_date)
        why,why_evidence=(proposed if proposed else (None,'structured recipient'))
        # A RULE proposal may be refreshed from the now complete ADP
        # evidence. HUMAN and consolidated decisions were excluded above.
        if e and (why is None or e.transaction_reason_id==why):
            continue
        _create_decision_row(session,t,occurrence_id=who,transaction_reason_id=why,
            decision_source='RULE',decision_status='NEEDS_HUMAN_REVIEW',confidence=None,
            explanation_notes=f"Zelle file {ref[0]} payment {ref[1]}: {why_evidence or 'WHO and memo evidence'}; review required")
        added[t.id]=why
    session.flush()
    if links and not session.info.get("bank_full_scan"):learn_confirmed(session,ids=set(links))
    return added


# The current confirmed decisions are the persistent alias register. Rebuild
# this small index per unit of work so superseded decisions cannot train it.
_LEARNED = "Confirmed history: "


def _identity(t):
    desc = ' '.join((t.description_original or '').upper().split())
    if not desc or not t.amount_minor:
        return None
    side = t.amount_minor > 0
    ach = re.search(r'\bORIG CO NAME: *(.+?) ORIG ID: *([A-Z0-9_-]{5,40})\b',desc)
    if ach:
        if ach[1] in ('PAYPAL','VENMO','ZELLE'):
            return None
        return ('ach',side,ach[1],ach[2])
    zelle = re.fullmatch(r'ZELLE PAYMENT (TO|FROM) (.+?) (?:JPM\w+|\d{8,})',desc)
    if zelle:
        return ('zelle',side,zelle[1],zelle[2])
    if re.match(r'^(CHECK|WITHDRAWAL|ONLINE TRANSFER|PAYPAL|ZELLE|VENMO)\b',desc):
        return None
    return ('exact',side,desc,' '.join((t.source_memo or '').upper().split()))


from .dynamic_why import manual as _manual_choices


def unique_purpose(confirmed, observed, valid):
    if len(confirmed)==1 and confirmed==observed:
        candidate=next(iter(confirmed))
        if candidate in valid:
            return candidate
    return None


def payer_purpose(w, company, choices, evidence, valid):
    if company is None:
        return None
    key=(w,company)
    return unique_purpose(choices.get(key,set()),evidence.get(key,set()),valid)


def paypal_identities(session, rows, canonical, active, instruments):
    """Resolve the merchant, never the PayPal ACH originator."""
    import json
    from collections import defaultdict
    from sqlalchemy import inspect, text
    if not all(inspect(session.connection()).has_table(n) for n in
               ('bank_enrichment_files','bank_enrichment_links')):
        return {}
    def key(s):
        name=' '.join((s or '').upper().split())
        name=re.sub(r'(?:,?\s+(?:INC\.?|LLC|CORPORATION|LTD\.?))+$','',name)
        return re.sub(r'\.COM$','',name).strip()
    names=defaultdict(set)
    for oid,name in canonical.items():
        if oid in active and name!='PAYPAL':
            names[key(name)].add(oid)
    for alias in session.scalars(select(m.BankOccurrenceAlias)):
        if alias.occurrence_id in active:
            names[key(alias.alias_text)].add(alias.occurrence_id)
    events={}
    ambiguous=set()
    for fid,raw in session.execute(text("SELECT id,parsed_json FROM bank_enrichment_files WHERE kind='paypal' ORDER BY id")):
        data=json.loads(raw)
        for ev in data.get('events',[]):
            ref=ev.get('transaction_id')
            kind=(ev.get('type') or '').lower()
            if not ref or not ev.get('name') or not ev.get('total_minor'):
                continue
            if ev.get('status')!='Completed' and not (data.get('format')=='PDF' and ev.get('status') is None):
                continue
            if not ('payment' in kind or 'refund' in kind or 'purchase' in kind) or any(
                    word in kind for word in ('deposit','authorization','conversion','hold','reversal')):
                continue
            if ref in events:
                if any(events[ref][1].get(k)!=ev.get(k) for k in ('name','currency','total_minor','date')):
                    ambiguous.add(ref)
                continue
            events[ref]=(fid,ev)
    links=defaultdict(list)
    used=set()
    for tid,raw in session.execute(text("""SELECT transaction_id,source_ref FROM bank_enrichment_links
            JOIN bank_enrichment_files ON file_id=bank_enrichment_files.id WHERE kind='paypal'""")):
        ref=raw.split(':')[-1]
        links[tid].append(ref)
        used.add(ref)
    candidates=defaultdict(list)
    reverse=defaultdict(list)
    for ref,(_,ev) in events.items():
        if ref not in ambiguous:
            candidates[ev['date'],ev['total_minor'],key(ev['name'])].append(ref)
    for t,e in rows:
        desc=' '.join((t.description_original or '').upper().split())
        if 'PAYPAL' not in desc or t.id in links:
            continue
        match=re.search(r'\bIND ID:\s*(.+?)\s+IND NAME:',desc) or re.search(r'PAYPAL\s*\*\s*(.+)$',desc)
        if not match:
            continue
        payee=key(re.sub(r'\s+[0-9]{6,}$','',match[1]))
        date=re.search(r'DESC DATE:\s*(\d{6})\b',desc)
        day=str(t.transaction_date or t.posting_date)
        if date:
            day='20'+date[1][:2]+'-'+date[1][2:4]+'-'+date[1][4:]
        hits=candidates.get((day,t.amount_minor,payee),[])
        if len(hits)==1 and hits[0] not in used:
            reverse[hits[0]].append(t)
    for ref,matches in reverse.items():
        if len(matches)!=1:
            continue
        t=matches[0]
        fid,ev=events[ref]
        currency=getattr(instruments.get(t.payment_instrument_id),'currency',None)
        if (currency or 'USD')!=ev['currency']:
            continue
        session.execute(text("""INSERT INTO bank_enrichment_links(transaction_id,file_id,source_ref,method,detail)
            VALUES (:t,:f,:r,'AUTO',:d)"""),dict(t=t.id,f=fid,r='bank_paypal_transactions:'+ref,
            d=f"PayPal · {ev['date']} · {ev['name']} — {ev['type']}"))
        links[t.id].append(ref)
    result={}
    for t,e in rows:
        refs=links.get(t.id,[])
        if len(refs)!=1 or refs[0] in ambiguous or refs[0] not in events:
            continue
        ev=events[refs[0]][1]
        if ev['total_minor']*t.amount_minor<=0:
            continue
        merchant=key(ev['name'])
        if merchant and merchant!='PAYPAL':
            result[t.id]=(('paypal',t.amount_minor>0,merchant),names[merchant])
    return result


def _bank_context(session,active,canonical):
    from sqlalchemy import inspect,text
    from collections import defaultdict
    tables=set(inspect(session.connection()).get_table_names())
    names=defaultdict(set)
    for w in active:
        names[canonical[w]].add(w)
    if 'bank_occurrence_aliases' in tables:
        for w,name in session.execute(text("select occurrence_id,alias_text from bank_occurrence_aliases where source='HUMAN'")):
            if w in active:
                names[' '.join(name.upper().split())].add(w)
    links=defaultdict(set)
    if {'bank_enrichment_files','bank_enrichment_links'}<=tables:
        from .dynamic_why import structured
        parsed=structured(session)
        for tid,fid,ref in session.execute(text('select transaction_id,file_id,source_ref from bank_enrichment_links')):
            pair=parsed.get((fid,str(ref)))
            if pair and pair[1]:links[tid].add(pair)
    invoices=defaultdict(set)
    if {'bank_invoice_matches','purchase_documents','bank_occurrence_suppliers'}<=tables:
        for tid,w in session.execute(text("""SELECT i.financial_transaction_id,o.occurrence_id
            FROM bank_invoice_matches i JOIN purchase_documents d ON d.id=i.purchase_document_id
            LEFT JOIN bank_occurrence_suppliers o ON o.supplier_id=d.supplier_id
            WHERE i.status='CONFIRMED'""")):
            invoices[tid].add(w)
    def operation(t):
        desc=' '.join((t.description_original or '').upper().split())
        ach=re.search(r'ORIG CO NAME: *(.+?) ORIG ID: *([A-Z0-9_-]+) .*?CO ENTRY DESCR: *(.+?) *SEC:',desc)
        if ach:
            if ach[1]=='PAYPAL':
                vendor=re.search(r'IND ID: *(.+?) IND NAME:',desc)
                if not vendor:return None
                return ('paypal',vendor[1],ach[3])
            return ('ach',ach[1],ach[2],ach[3])
        if len(links[t.id])==1:
            return next(iter(links[t.id]))
        return None
    return names,invoices,operation


def learn_confirmed(session, *, batch_id=None, ids=None, affected=None):
    from collections import defaultdict
    session.flush()
    T,E,A=m.FinancialTransaction,m.BankTransactionExplanation,m.BankTransactionAllocation
    stmt=select(T,E).outerjoin(E,T.explanation_id==E.id).where(
        T.accounting_status=='CANONICAL',T.duplicate_status.in_(['NONE','CONFIRMED_DISTINCT']))
    if affected is not None:
        from sqlalchemy import or_
        stmt=stmt.where(or_(E.occurrence_id.in_(list(affected.values())),E.occurrence_id.is_(None),T.id.in_(list(affected))))
    rows=session.execute(stmt).all()
    active=set(session.scalars(select(m.BankOccurrence.id).where(m.BankOccurrence.status=='ACTIVE')))
    valid=set(session.scalars(select(m.BankTransactionReason.id).where(m.BankTransactionReason.status=='ACTIVE')))
    blocked=set(session.scalars(select(E.financial_transaction_id).where(E.decision_source=='HUMAN')))
    allocated=set()
    seen=set()
    for tid,status,reason in session.execute(select(A.financial_transaction_id,A.status,A.transaction_reason_id)):
        if tid in seen or status=='COMPLETE' or reason:
            allocated.add(tid)
        seen.add(tid)
    manual=_manual_choices(session)
    canonical={o.id:' '.join(o.canonical_name.upper().split()) for o in session.scalars(select(m.BankOccurrence))}
    from .economic_allocation import resolve_payer
    payer_cache = {}
    instruments = {i.id:i for i in session.scalars(select(m.PaymentInstrument))}
    def payer(t):
        instrument=instruments.get(t.payment_instrument_id)
        if not instrument:
            return None
        date_key=(t.posting_date or t.transaction_date) if instrument.instrument_type=='CREDIT_CARD' else None
        cache_key=(instrument.id,date_key)
        if cache_key not in payer_cache:
            payer_cache[cache_key]=resolve_payer(session,financial_transaction=t).legal_entity_id
        return payer_cache[cache_key]

    names,invoices,operation=_bank_context(session,active,canonical)
    valid &= {r.id for r in session.scalars(select(m.BankTransactionReason)) if r.accounting_classification_id}
    op_choices=defaultdict(set)
    def remember(t,w,y):
        op=operation(t)
        if op and y in valid and payer(t) is not None:
            op_choices[w,t.amount_minor>0,payer(t),op].add(y)
    local_choices=defaultdict(set)
    local_seen=defaultdict(set)
    why,possible,who,observed=map(lambda _:defaultdict(set),range(4))
    pp=paypal_identities(session,rows,canonical,active,instruments) if affected is None else {}
    catalog=defaultdict(set)
    confirmed_links=defaultdict(set)
    directions=defaultdict(set)
    for a in session.scalars(select(m.BankOccurrenceReasonAssociation)):
        if a.active and a.transaction_reason_id in valid:
            catalog[a.occurrence_id].add(a.transaction_reason_id)
            if (a.confirmation_count or 0)>0:confirmed_links[a.occurrence_id].add(a.transaction_reason_id)
    def identity(t):
        return pp[t.id][0] if t.id in pp else _identity(t)
    for t,e in rows:
        if e and e.occurrence_id and e.transaction_reason_id in valid and (e.explanation_notes or '').startswith(_LEARNED):
            possible[e.occurrence_id,t.amount_minor>0].add(e.transaction_reason_id)
            local_seen[(e.occurrence_id,t.amount_minor>0),payer(t)].add(e.transaction_reason_id)
        if not e or not e.occurrence_id or (e.explanation_notes or '').startswith(_LEARNED):
            continue
        key=identity(t)
        if e.transaction_reason_id in valid:
            directions[e.occurrence_id,e.transaction_reason_id].add(t.amount_minor>0)
            possible[e.occurrence_id,t.amount_minor>0].add(e.transaction_reason_id)
            local_seen[(e.occurrence_id,t.amount_minor>0),payer(t)].add(e.transaction_reason_id)
        if key:
            observed[key].add(e.occurrence_id)
        if e.decision_source=='HUMAN' and e.decision_status=='NEEDS_HUMAN_REVIEW':
            parts=(e.explanation_notes or '').split(' · ',2)
            if len(parts)>=2 and parts[0]=='Movimenti':
                mw,my=manual.get((parts[1],t.id),(None,None))
                if my in valid and my==e.transaction_reason_id:
                    remember(t,e.occurrence_id,my)
                    why[e.occurrence_id,t.amount_minor>0].add(my)
                    local_choices[(e.occurrence_id,t.amount_minor>0),payer(t)].add(my)
                    # A WHY alone is not a WHO choice. Independently verify
                    # structured ACH names against the canonical WHO.
                    if key and key[0]=='ach' and key[2]==canonical.get(e.occurrence_id):
                        who[key].add(e.occurrence_id)
                if key and mw==e.occurrence_id:
                    who[key].add(mw)
                continue
        if e.decision_source!='HUMAN' or not e.confirmed_at:
            continue
        if e.decision_status not in ('HUMAN_CONFIRMED','HUMAN_OVERRIDDEN','HUMAN_RECLASSIFIED') and not (
                e.decision_status=='NEEDS_HUMAN_REVIEW' and not e.transaction_reason_id):
            continue
        if key:
            who[key].add(e.occurrence_id)
        if e.transaction_reason_id in valid:
            remember(t,e.occurrence_id,e.transaction_reason_id)
            why[e.occurrence_id,t.amount_minor>0].add(e.transaction_reason_id)
            local_choices[(e.occurrence_id,t.amount_minor>0),payer(t)].add(e.transaction_reason_id)
    # Undirected catalog entries can block ambiguity but cannot teach a sign.
    for oid, reasons in catalog.items():
        for rid in reasons:
            for sign in directions[oid,rid] or (True,False):
                possible[oid,sign].add(rid)
    changes=[]
    for t,e in rows:
        if batch_id is not None and t.import_batch_id!=batch_id or ids is not None and t.id not in ids:
            continue
        if affected is not None and t.id not in affected and e and e.occurrence_id and e.occurrence_id not in affected.values():
            continue
        if t.id in allocated or t.review_status!='REQUIRES_REVIEW':
            continue
        parts=(e.explanation_notes or '').split(' · ',2) if e else []
        partial=bool(e and e.decision_source=='HUMAN' and e.decision_status=='NEEDS_HUMAN_REVIEW'
                     and e.occurrence_id and not e.transaction_reason_id and not e.confirmed_at
                     and e.accounting_destination_source=='WHY' and len(parts)>=2 and parts[0]=='Movimenti'
                     and manual.get((parts[1],t.id))==(e.occurrence_id,None))
        if t.id in blocked and not partial:
            continue
        if e and not partial and (e.decision_source!='RULE' or e.decision_status!='NEEDS_HUMAN_REVIEW'
                  or e.confirmed_by_account_id or e.accounting_destination_source=='TRANSACTION'):
            continue
        note=(e.explanation_notes or '') if e else ''
        own=note.startswith(_LEARNED)
        if e and e.transaction_reason_id:
            continue
        key=identity(t)
        original=e.occurrence_id if e else None
        w=original
        if affected is not None and (not w or not e or e.transaction_reason_id):continue
        if not w and key and len(who[key])==1 and len(observed[key])==1:
            w=next(iter(who[key]))
        if not w and t.id in pp:
            candidates=pp[t.id][1] | observed[key]
            if len(candidates)==1 and (pp[t.id][1] or who[key]):
                w=next(iter(candidates))
        op=operation(t)
        linked=invoices.get(t.id,set())
        if linked:
            if len(linked)!=1 or not linked<=active or (w and w not in linked):continue
            w=next(iter(linked))
        if not w and key and key[0] in ('ach','zelle') and not observed[key]:
            label=key[2] if key[0]=='ach' else key[3]
            if len(names[label])==1:
                candidate=next(iter(names[label]))
                w=candidate
        if w not in active:
            if original:
                continue
            w=None
        reason=None
        signed=(w,t.amount_minor>0)
        scope='global'
        if w and len(possible[signed])>1:
            company=payer(t)
            scope=f'payer {company}'
            reason=payer_purpose(signed, company, local_choices, local_seen, valid)
        elif w:
            reason=unique_purpose(why[signed],possible[signed],valid)
        if w and not reason and len(catalog[w])==1 and possible[signed]==catalog[w]:
            candidate=next(iter(catalog[w]))
            if t.amount_minor>0:
                allowed=True in directions[w,candidate]
            else:
                allowed=False in directions[w,candidate]
            if allowed and candidate in confirmed_links[w]:
                reason=candidate
                scope='confirmed catalog and direction'
        if w and op and not linked and payer(t) is not None:
            evidence=op_choices[w,t.amount_minor>0,payer(t),op]
            if evidence:
                reason=next(iter(evidence)) if len(evidence)==1 else None
                scope='operation and payer'
        if op and op[0] in ('zelle','historical_purpose') and not op_choices.get((w,t.amount_minor>0,payer(t),op)) and len(possible[signed])>1:
            reason=None
        if linked and not (e and e.transaction_reason_id):
            reason=None # invoice matching alone does not prove an AP posting
        if partial:
            if reason and w==e.occurrence_id:
                _create_decision_row(session,t,occurrence_id=w,transaction_reason_id=reason,
                    decision_source='HUMAN',decision_status='NEEDS_HUMAN_REVIEW',confidence=None,
                    confirmed_by_account_id=e.confirmed_by_account_id,
                    explanation_notes=note+f' · Automatic WHY proposal {reason} ({scope}), previous {e.id}')
                changes.append(t.id)
            continue
        if own and e.transaction_reason_id in valid and not reason and (not w or w==e.occurrence_id):
            # Keep pre-existing pending evidence, never use it as training.
            continue
        if own and e.occurrence_id in active and not w:
            continue
        if (w,reason)==((e.occurrence_id,e.transaction_reason_id) if e else (None,None)):
            continue
        _create_decision_row(session,t,occurrence_id=w,transaction_reason_id=reason,
            decision_source='RULE',decision_status='NEEDS_HUMAN_REVIEW',confidence=None,
            explanation_notes=f'{_LEARNED}alias={int(not original)}; WHO={w}; unique WHY={reason}; scope={scope}; positive={t.amount_minor>0}')
        changes.append(t.id)
    return changes


from sqlalchemy import event as _event


@_event.listens_for(Session,'before_commit')
def _propagate_confirmations(session):
    if not session.in_nested_transaction() and session.info.pop('bank_confirmed_pending',False):
        learn_confirmed(session)


