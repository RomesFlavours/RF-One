"""In-memory staging proof that consolidated Bank rows replace row confirmation for export."""
import json
import sqlite3
import sys
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from bank_movements import snapshot
from bank_consolidation import _install, _hash_row, _serialize, _row_payload
from rfone_data_store import models as m
from rfone_data_store.bank_reconciliation import consolidation_export, reconciliation_status

src=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True)
memory=sqlite3.connect(':memory:')
src.backup(memory)
src.close()
engine=create_engine('sqlite://',creator=lambda:memory,poolclass=StaticPool,future=True)

with Session(engine) as db:
    snap=snapshot(db)
    matches=[r for r in snap['rows'] if
             r.get('whoId') and r.get('whyId') and r.get('companyId')
             and r.get('version') and len(r['version'][1])==1
             and r.get('state')=='Classificato']
    assert matches,'No suitable classified Bank row found'
    r=next((row for row in matches
            if reconciliation_status.statuses_for(
                db,[db.get(m.FinancialTransaction,row['id'])])[row['id']]
                    ==reconciliation_status.NEEDS_REVIEW),None)
    assert r is not None,'No unconfirmed but fully classified Bank row found'
    pre_tx=db.get(m.FinancialTransaction,r['id'])
    original=reconciliation_status.statuses_for(db,[pre_tx])[pre_tx.id]
    assert original==reconciliation_status.NEEDS_REVIEW,original
    _install(db)
    db.execute(text("""INSERT INTO bank_consolidations
            (id,consolidated_at,operator_account_id,transaction_count,canonical_count,
             skipped_noncanonical,snapshot_hash,catalog_hash,note)
             VALUES (1,'2026-12-25T23:00:00Z',1,1,1,0,:fingerprint,:catalog,'integration-check')"""),
            {'fingerprint':'test-only','catalog':snap['catalogVersion']})
    db.execute(text("""INSERT INTO bank_consolidation_records
             (consolidation_id,transaction_id,row_hash,row_json)
             VALUES (1,:id,:hash,:payload)"""),
             {'id':r['id'],'hash':_hash_row(r),'payload':_serialize(_row_payload(r))})
    tx=db.get(m.FinancialTransaction,r['id'])
    e=db.get(m.BankTransactionExplanation,tx.explanation_id)
    assert tx and e
    approved=consolidation_export.valid_consolidated_ids(db,[tx])
    assert approved=={tx.id},dict(txid=tx.id,approved=approved,catalog=snap['catalogVersion'],
                                 computed=consolidation_export._active_catalog_hash(db),
                                 payload=_row_payload(r))
    classified=reconciliation_status.statuses_for(db,[tx])[tx.id]
    assert classified==reconciliation_status.CONFIRMED,(original,classified)
    e.transaction_reason_id=None
    db.flush()
    revoked=consolidation_export.valid_consolidated_ids(db,[tx])
    assert not revoked,revoked
    assert reconciliation_status.statuses_for(db,[tx])[tx.id]==reconciliation_status.NEEDS_REVIEW
    db.rollback()
    print('BANK_CONSOLIDATION_EXPORT_REAL_DATA_PASS',{
       'sample_transaction_id':tx.id,
       'status_before':original,'status_with_consolidation':classified,
       'revoked_after_why_edit':not revoked,
    })
memory.close()
