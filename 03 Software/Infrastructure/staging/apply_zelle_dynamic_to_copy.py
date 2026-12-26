"""Apply the previously certified Zelle changes to a disposable staging DB file.

Input must be the staging snapshot, never production. This script refuses
commit if 21 expected changes, historical links, human protections or the
SQLite integrity tests are not satisfied.
"""
import json, sqlite3, sys
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from rfone_data_store import models as m
from rfone_data_store.bank_reconciliation import recognition
from rfone_data_store.bank_reconciliation.historical_purpose_import import import_exact_historical_ledger

path, evidence_path=sys.argv[1:3]
with open(evidence_path,encoding='utf-8') as f:
    evidence=json.load(f)
engine=create_engine('sqlite:///'+path,future=True)

def states(db):
    return {t.id:(e.occurrence_id,e.transaction_reason_id,e.decision_source,e.decision_status)
        for t,e in db.execute(select(m.FinancialTransaction,m.BankTransactionExplanation).
            join(m.BankTransactionExplanation,m.FinancialTransaction.explanation_id==m.BankTransactionExplanation.id).
            where(m.FinancialTransaction.description_original.ilike('Zelle payment to %')))}

with Session(engine) as session:
    before=states(session)
    assert sum(v[1] is None for v in before.values())==52,'Snapshot differs from approved test'
    imported=import_exact_historical_ledger(
        session,evidence['records'],source_filename=evidence['source_filename'])
    assert imported['imported']==4 and imported['linked']==4,imported
    changes=recognition.reconcile_zelle(session)
    session.flush()
    after=states(session)
    changed=[tid for tid in before if before[tid]!=after[tid]]
    assert len(changed)==21,(len(changed),changed)
    assert sum(v[1] is None for v in after.values())==31
    for tid,old in before.items():
        new=after[tid]
        assert old[0]==new[0],f'WHO changed unexpectedly on {tid}'
        if old[1] is not None:
            assert old[1]==new[1],f'Existing WHY altered on {tid}'
        if old[2]=='HUMAN':
            assert old==new,f'Human decision changed on {tid}'
        if old[1] is None and new[1] is not None:
            assert new[2]=='RULE' and new[3]=='NEEDS_HUMAN_REVIEW'
    session.commit()
with sqlite3.connect(path) as db:
    integrity=db.execute('PRAGMA integrity_check').fetchone()[0]
    bad=db.execute('PRAGMA foreign_key_check').fetchall()
    assert integrity=='ok' and not bad,(integrity,bad[:3])
print('BANK_ZELLE_STAGING_PATCH_COMMITTED',json.dumps({
    'new_reviewable_whys':len(changed),
    'historical_exact_links':imported['linked'],
    'missing_before':52,'missing_after':31,
    'sqlite_integrity':integrity,'foreign_key_errors':len(bad)
},sort_keys=True))
