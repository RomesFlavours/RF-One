"""Dry-run WHY propagation against a DISPOSABLE copy of Bank staging SQLite.

This script must never receive the live S3 state file and never commit.
The caller makes a local copy; the test itself rolls back everything.
"""
from __future__ import annotations
import json
import sqlite3
import sys
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from rfone_data_store import models as m
from rfone_data_store.bank_reconciliation import recognition

# Load the snapshot into MEMORY; the file stays strictly read-only.
# No test can modify any file or S3 object even if the session flushes.
db_path=sys.argv[1]
source=sqlite3.connect('file:'+db_path+'?mode=ro',uri=True)
memory=sqlite3.connect(':memory:')
source.backup(memory)
source.close()
engine=create_engine('sqlite://',creator=lambda:memory,poolclass=StaticPool,future=True)
targets={1102:'SOFTWARE_POS_TECHNOLOGY',2576:'FOOD_PURCHASES',2581:'FOOD_PURCHASES'}
refund=2630
with Session(engine,autoflush=False) as db:
    whys={r.code:r.id for r in db.scalars(select(m.BankTransactionReason)
          .where(m.BankTransactionReason.status=='ACTIVE'))}
    old={}
    for id in set(targets)|{refund}:
        t=db.get(m.FinancialTransaction,id)
        e=db.get(m.BankTransactionExplanation,t.explanation_id) if t and t.explanation_id else None
        old[id]={'who':e.occurrence_id if e else None,'why':e.transaction_reason_id if e else None,
                 'source':e.decision_source if e else None}
    candidates=set(targets)|{refund}
    changed=recognition.learn_confirmed(db,ids=candidates)
    db.flush()
    after={}
    for id in candidates:
        t=db.get(m.FinancialTransaction,id)
        e=db.get(m.BankTransactionExplanation,t.explanation_id) if t and t.explanation_id else None
        after[id]={'who':e.occurrence_id if e else None,
                   'why':e.transaction_reason_id if e else None,
                   'status':e.decision_status if e else None,
                   'source':e.decision_source if e else None}
    for id,code in targets.items():
        assert after[id]['why']==whys[code],f"{id}: wanted {code}; got {after[id]}"
        assert after[id]['status']=='NEEDS_HUMAN_REVIEW',after[id]
        assert after[id]['source'] in ('RULE','HUMAN'),after[id]
    assert after[refund]['why'] is None,f"Refund erroneously classified: {after[refund]}"
    assert all(not old[id]['why'] for id in targets),old
    print('BANK_WHY_DRY_RUN_PASS',json.dumps({'changed_count':len(changed),
          'target_results':after,'old_why':{i:x['why'] for i,x in old.items()}},sort_keys=True))
    db.rollback()
