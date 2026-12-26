"""Load corroborated historical purpose rows into Bank enrichment provenance.

Accepts a minimal JSON extract with exact date/name/amount from an earlier
user-provided accounting document. Never assumes all rows in that document
were manually confirmed or that a memo 'Pay' means W-2.
"""
from __future__ import annotations
from datetime import datetime,timezone
from hashlib import sha256
import json
from sqlalchemy import text


def import_exact_historical_ledger(db, rows, *, source_filename):
    if not rows:
        return {'imported':0,'linked':0,'unmatched':[]}
    normalized=[]
    verified=[]
    for row in rows:
        obj={k:row[k] for k in ('ref','date','recipient','amount_minor','purpose')}
        obj['recipient']=' '.join(obj['recipient'].upper().split())
        obj['ref']=str(obj['ref'])
        if not obj['purpose'] or obj['amount_minor']>=0:
            raise ValueError('Historical evidence requires an explicit debit and purpose label')
        hits=db.execute(text("""
            SELECT t.id,e.occurrence_id FROM financial_transactions t
            JOIN bank_transaction_explanations e ON e.id=t.explanation_id
            JOIN bank_occurrences o ON o.id=e.occurrence_id
            WHERE t.posting_date=:d AND t.amount_minor=:amount
              AND upper(o.canonical_name)=:who
              AND upper(t.description_original) LIKE 'ZELLE PAYMENT TO %'
              AND t.accounting_status='CANONICAL'
        """),dict(d=obj['date'],amount=obj['amount_minor'],who=obj['recipient'])).all()
        if len(hits)!=1:
            verified.append({'ref':obj['ref'],'matches':len(hits)})
        else:
            normalized.append((obj,hits[0][0]))
    if verified:
        # Fail entire import to avoid creating a partial, uncorroborated corpus.
        raise ValueError('Historical evidence rows failed unique bank match: '+json.dumps(verified))
    payload=json.dumps({
        'source':'historical_ledger_exact_match',
        'source_filename':source_filename,
        'records':[x for x,_ in normalized]},ensure_ascii=False,sort_keys=True)
    digest=sha256(payload.encode()).hexdigest()
    existing=db.execute(text(
        "SELECT id FROM bank_enrichment_files WHERE digest=:d"),dict(d=digest)).scalar_one_or_none()
    if existing is None:
        account=db.execute(text(
            "SELECT account_id FROM bank_enrichment_files WHERE kind='zelle' ORDER BY id LIMIT 1")).scalar_one()
        db.execute(text("""INSERT INTO bank_enrichment_files
            (kind,filename,digest,summary,created_at,account_id,original,parsed_json)
            VALUES ('historical_purpose',:name,:digest,:summary,:created,:account,:original,:parsed)
        """),dict(name=source_filename,digest=digest,
                  summary=f"{len(normalized)} exact Zelle bank-to-ledger purpose matches",
                  created=datetime.now(timezone.utc).isoformat(),
                  account=account,original=payload.encode(),parsed=payload))
        existing=db.execute(text(
            "SELECT id FROM bank_enrichment_files WHERE digest=:d"),dict(d=digest)).scalar_one()
    n=0
    for row,tid in normalized:
        exists=db.execute(text(
            "SELECT COUNT(*) FROM bank_enrichment_links WHERE transaction_id=:t AND file_id=:f AND source_ref=:r"),
            dict(t=tid,f=existing,r=row['ref'])).scalar_one()
        if exists:
            continue
        db.execute(text("""INSERT INTO bank_enrichment_links
            (transaction_id,file_id,source_ref,method,detail)
            VALUES (:t,:f,:r,'HISTORICAL_EXACT',:detail)
        """),dict(t=tid,f=existing,r=row['ref'],
                  detail=f"Historic control · {row['date']} · {row['recipient']} · {row['purpose']} · row {row['ref']}"))
        n+=1
    return {'imported':len(normalized),'linked':n,'unmatched':[]}
