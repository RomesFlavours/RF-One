"""Dynamic purpose selection for Bank enrichment evidence.

Zelle (and future enrichers) supply facts, never fixed WHY names/IDs.
Only active DB catalog entries may be proposed. Generic 'Pay' requires
positive WHO-specific evidence (confirmed decision or matching ledger).
Every result remains a reviewable RULE proposal, never a confirmation.
"""
from __future__ import annotations

from collections import defaultdict
import json
import re
from sqlalchemy import select, text


def norm(value):
    return ' '.join((str(value) if value is not None else '').upper().split())


def catalog_rows(session, models):
    return tuple(session.scalars(select(models.BankTransactionReason).where(
        models.BankTransactionReason.status == 'ACTIVE')))


def _reason_text(reason):
    return norm(' '.join((reason.code or '', reason.name or ''))).replace('_', ' ').replace('/', ' ')


def _unique_top(scored):
    if not scored:
        return None
    best=max(score for score,_ in scored)
    winning={reason_id for score,reason_id in scored if score==best}
    return next(iter(winning)) if len(winning)==1 else None


def explicit_memo_reason(memo, reasons):
    """Match an explicit service description to CURRENT WHY vocabulary.

    Semantic signals are not a list of accounting classifications;
    the catalog is always queried at execution time.
    """
    m=norm(memo)
    tag=None
    if re.search(r'\bTIPS?$',m):
        tag='tip'
    elif 'HOOD CLEANING' in m or 'EXHAUST CLEANING' in m:
        tag='hood'
    elif re.match(r'^(WINDOWS? CLEANING|CLEANING)\b', m):
        tag='cleaning'
    elif re.search(r'\bBONUS\b',m):
        tag='bonus'
    elif re.search(r'\bMARKETING\b',m):
        tag='marketing'
    if not tag:
        return None
    scores=[]
    for r in reasons:
        s=_reason_text(r)
        score=0
        if tag=='tip':
            score=2 if re.search(r'\bTIPS?\b',s) and re.search(r'\b(DISTRIBUTION|SETTLEMENT)\b',s) else 0
        elif tag=='hood':
            score=3 if re.search(r'\b(HOOD|EXHAUST)\b',s) and re.search(r'\bCLEANING\b',s) else 0
        elif tag=='cleaning':
            score=2 if re.search(r'\b(JANITORIAL|CLEANING)\b',s) and not re.search(r'\b(HOOD|EXHAUST)\b',s) else 0
        elif tag=='bonus':
            score=2 if re.search(r'\b(BONUS|INCENTIVE)\b',s) else 0
        elif tag=='marketing':
            score=2 if re.search(r'\b(MARKETING|ADVERTISING)\b',s) else 0
        if score:scores.append((score,r.id))
    return _unique_top(scores)


def pay_memo(memo):
    clean=norm(memo)
    if re.search(r'\b(REFUND|REVERSAL|REPAYMENT|REIMBURSEMENT)\b',clean):
        return False
    return bool(re.search(r'\bPAY(?:ROLL)?(?: - [\d.]+H BY \$[\d.]+)?$',clean))


def _compensation_like(reason):
    s=_reason_text(reason)
    return bool(re.search(r'\b(PAYROLL|WAGE|WAGES|1099|LABOR|CONTRACTOR|CONTRACT)\b',s))


def reason_from_historical_label(label, reasons):
    """Resolve an explicitly documented ledger label to a saved active WHY.

    A 1099 label may distinguish contractual labor from W-2 payroll. A
    cook/kitchen indication breaks a tie with a FOH contractor category.
    """
    label=norm(label)
    is1099=bool(re.search(r'\b1099\b',re.sub(r'(?<=PAY)1099', ' 1099',label)))
    if not is1099:
        return None
    cook=bool(re.search(r'\b(COOK|KITCHEN|BOH|CHEF)\b',label))
    scores=[]
    for r in reasons:
        s=_reason_text(r)
        if not _compensation_like(r):continue
        if not (re.search(r'\b1099\b',s) or
                (re.search(r'\bCONTRACT\b',s) and re.search(r'\bLABOR\b',s))):
            continue
        score=2
        if '1099' in s:score+=2
        if cook and re.search(r'\b(KITCHEN|BOH|COOK|CHEF)\b',s):score+=3
        if cook and re.search(r'\b(FOH|SERVING|FRONT)\b',s):score-=2
        scores.append((score,r.id))
    return _unique_top(scored=scored) if scores else None


def confirmed_who_reasons(session, models, who, reasons, transaction):
    """Only explicit confirmed choices or persisted confirmed associations."""
    valid={r.id:r for r in reasons}
    acceptable=set()
    for assoc in session.scalars(select(models.BankOccurrenceReasonAssociation).where(
            models.BankOccurrenceReasonAssociation.occurrence_id==who,
            models.BankOccurrenceReasonAssociation.active.is_(True))):
        if assoc.confirmation_count and assoc.confirmation_count>0:
            if assoc.transaction_reason_id in valid and _compensation_like(valid[assoc.transaction_reason_id]):
                acceptable.add(assoc.transaction_reason_id)
    for e in session.scalars(select(models.BankTransactionExplanation).where(
            models.BankTransactionExplanation.occurrence_id==who,
            models.BankTransactionExplanation.decision_source=='HUMAN',
            models.BankTransactionExplanation.confirmed_at.is_not(None),
            models.BankTransactionExplanation.transaction_reason_id.is_not(None))):
        if e.transaction_reason_id in valid and _compensation_like(valid[e.transaction_reason_id]):
            acceptable.add(e.transaction_reason_id)
    if len(acceptable)>1:
        return -1
    return next(iter(acceptable)) if acceptable else None


def historical_purpose_index(session, models, reasons):
    """Verified, exact bank-to-ledger links imported as evidence.

    No labels or transaction identities are coded in the engine.
    """
    from sqlalchemy import inspect
    tables=set(inspect(session.connection()).get_table_names())
    if not {'bank_enrichment_files','bank_enrichment_links'}<=tables:
        return {}
    frows=session.execute(text(
        "SELECT id,parsed_json FROM bank_enrichment_files WHERE kind='historical_purpose'")).all()
    if not frows:
        return {}
    values={}
    for fid,raw in frows:
        for row in json.loads(raw).get('records',[]):
            rid=reason_from_historical_label(row.get('purpose'),reasons)
            if rid and row.get('ref') is not None:
                values[fid,str(row['ref'])]=rid
    evidence=defaultdict(set)
    for tid,fid,ref in session.execute(text(
        "SELECT l.transaction_id,l.file_id,l.source_ref FROM bank_enrichment_links l "
        "JOIN bank_enrichment_files f ON f.id=l.file_id WHERE f.kind='historical_purpose'")):
        if (fid,ref) in values:
            tx=session.get(models.FinancialTransaction,tid)
            e=session.get(models.BankTransactionExplanation,tx.explanation_id) if tx and tx.explanation_id else None
            if tx and tx.amount_minor<0 and e and e.occurrence_id:
                evidence[e.occurrence_id].add((tid,values[fid,ref]))
    return evidence


def propose_memo_purpose(session, models, catalog, who, memo, tx, *, historical=None):
    """Return (reason_id, audit_note); never invent a WHY or finalize a transaction."""
    explicit=explicit_memo_reason(memo,catalog)
    if explicit:
        return explicit,'Zelle explicit memo, matched to current WHY catalog'
    if not pay_memo(memo):
        return None,None
    valid={r.id:r for r in catalog}
    saved=confirmed_who_reasons(session,models,who,catalog,tx)
    if saved==-1:
        return None,'conflicting confirmed compensation purposes'
    if saved:
        return saved,'verified WHO-specific confirmed compensation WHY'
    if historical is None:
        historical=historical_purpose_index(session,models,catalog)
    supporting=historical.get(who,set())
    # Two separately matched historical ledger records with the SAME purpose,
    # or one exact current transaction. Different reasons => no inference.
    choices={rid for _,rid in supporting}
    if len(choices)==1:
        reason=next(iter(choices))
        if reason in valid and (len({tid for tid,_ in supporting})>=2 or
                                any(tid==tx.id for tid,_ in supporting)):
            return reason,f'historical ledger evidence: {len(supporting)} exact bank matches'
    return None,None
,clean))


def _compensation_like(reason):
    s=_reason_text(reason)
    return bool(re.search(r'\b(PAYROLL|WAGE|WAGES|1099|LABOR|CONTRACTOR|CONTRACT)\b',s))


def reason_from_historical_label(label, reasons):
    """Resolve an explicitly documented ledger label to a saved active WHY.

    A 1099 label may distinguish contractual labor from W-2 payroll. A
    cook/kitchen indication breaks a tie with a FOH contractor category.
    """
    label=norm(label)
    is1099=bool(re.search(r'\b1099\b',re.sub(r'(?<=PAY)1099', ' 1099',label)))
    if not is1099:
        return None
    cook=bool(re.search(r'\b(COOK|KITCHEN|BOH|CHEF)\b',label))
    scores=[]
    for r in reasons:
        s=_reason_text(r)
        if not _compensation_like(r):continue
        if not (re.search(r'\b1099\b',s) or
                (re.search(r'\bCONTRACT\b',s) and re.search(r'\bLABOR\b',s))):
            continue
        score=2
        if '1099' in s:score+=2
        if cook and re.search(r'\b(KITCHEN|BOH|COOK|CHEF)\b',s):score+=3
        if cook and re.search(r'\b(FOH|SERVING|FRONT)\b',s):score-=2
        scores.append((score,r.id))
    return _unique_top(scored=scored) if scores else None


def confirmed_who_reasons(session, models, who, reasons, transaction):
    """Only explicit confirmed choices or persisted confirmed associations."""
    valid={r.id:r for r in reasons}
    acceptable=set()
    for assoc in session.scalars(select(models.BankOccurrenceReasonAssociation).where(
            models.BankOccurrenceReasonAssociation.occurrence_id==who,
            models.BankOccurrenceReasonAssociation.active.is_(True))):
        if assoc.confirmation_count and assoc.confirmation_count>0:
            if assoc.transaction_reason_id in valid and _compensation_like(valid[assoc.transaction_reason_id]):
                acceptable.add(assoc.transaction_reason_id)
    for e in session.scalars(select(models.BankTransactionExplanation).where(
            models.BankTransactionExplanation.occurrence_id==who,
            models.BankTransactionExplanation.decision_source=='HUMAN',
            models.BankTransactionExplanation.confirmed_at.is_not(None),
            models.BankTransactionExplanation.transaction_reason_id.is_not(None))):
        if e.transaction_reason_id in valid and _compensation_like(valid[e.transaction_reason_id]):
            acceptable.add(e.transaction_reason_id)
    return next(iter(acceptable)) if len(acceptable)==1 else None


def historical_purpose_index(session, models, reasons):
    """Verified, exact bank-to-ledger links imported as evidence.

    No labels or transaction identities are coded in the engine.
    """
    from sqlalchemy import inspect
    tables=set(inspect(session.connection()).get_table_names())
    if not {'bank_enrichment_files','bank_enrichment_links'}<=tables:
        return {}
    frows=session.execute(text(
        "SELECT id,parsed_json FROM bank_enrichment_files WHERE kind='historical_purpose'")).all()
    if not frows:
        return {}
    values={}
    for fid,raw in frows:
        for row in json.loads(raw).get('records',[]):
            rid=reason_from_historical_label(row.get('purpose'),reasons)
            if rid and row.get('ref') is not None:
                values[fid,str(row['ref'])]=rid
    evidence=defaultdict(set)
    for tid,fid,ref in session.execute(text(
        "SELECT l.transaction_id,l.file_id,l.source_ref FROM bank_enrichment_links l "
        "JOIN bank_enrichment_files f ON f.id=l.file_id WHERE f.kind='historical_purpose'")):
        if (fid,ref) in values:
            tx=session.get(models.FinancialTransaction,tid)
            e=session.get(models.BankTransactionExplanation,tx.explanation_id) if tx and tx.explanation_id else None
            if tx and tx.amount_minor<0 and e and e.occurrence_id:
                evidence[e.occurrence_id].add((tid,values[fid,ref]))
    return evidence


def propose_memo_purpose(session, models, catalog, who, memo, tx, *, historical=None):
    """Return (reason_id, audit_note); never invent a WHY or finalize a transaction."""
    explicit=explicit_memo_reason(memo,catalog)
    if explicit:
        return explicit,'Zelle explicit memo, matched to current WHY catalog'
    if not pay_memo(memo):
        return None,None
    valid={r.id:r for r in catalog}
    saved=confirmed_who_reasons(session,models,who,catalog,tx)
    if saved:
        return saved,'verified WHO-specific confirmed compensation WHY'
    if historical is None:
        historical=historical_purpose_index(session,models,catalog)
    supporting=historical.get(who,set())
    # Two separately matched historical ledger records with the SAME purpose,
    # or one exact current transaction. Different reasons => no inference.
    choices={rid for _,rid in supporting}
    if len(choices)==1:
        reason=next(iter(choices))
        if reason in valid and (len({tid for tid,_ in supporting})>=2 or
                                any(tid==tx.id for tid,_ in supporting)):
            return reason,f'historical ledger evidence: {len(supporting)} exact bank matches'
    return None,None
