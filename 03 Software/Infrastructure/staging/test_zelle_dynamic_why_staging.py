"""Integration regression against an IN-MEMORY backup of RF Bank staging state.

Absolutely no S3 writes, no commits, no changes to staging/production data.
"""
import sys,sqlite3,json
from collections import Counter
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from rfone_data_store import models as m
from rfone_data_store.bank_reconciliation import recognition
from rfone_data_store.bank_reconciliation.historical_purpose_import import import_exact_historical_ledger

state,history=sys.argv[1:3]
with sqlite3.connect('file:'+state+'?mode=ro',uri=True) as src:
    memory=sqlite3.connect(':memory:')
    src.backup(memory)
engine=create_engine('sqlite://',creator=lambda:memory,poolclass=StaticPool,future=True)

def snapshot(db):
    return {
      t.id:(e.occurrence_id if e else None,
            e.transaction_reason_id if e else None,
            e.decision_source if e else None,
            e.decision_status if e else None)
      for t,e in db.execute(
        select(m.FinancialTransaction,m.BankTransactionExplanation)
        .join(m.BankTransactionExplanation,
              m.FinancialTransaction.explanation_id==m.BankTransactionExplanation.id)
        .where(m.FinancialTransaction.description_original.ilike('Zelle payment to %'))
        ).all()
    }

with open(history,encoding='utf8') as f:payload=json.load(f)
with Session(engine,autoflush=False) as db:
    baseline=snapshot(db)
    rows=payload['records']
    res=import_exact_historical_ledger(db,rows,source_filename=payload['source_filename'])
    assert res['imported']==len(rows) and res['linked']==len(rows),res
    changed=recognition.reconcile_zelle(db)
    db.flush()
    final=snapshot(db)
    original_set=set(baseline)
    assert set(final)==original_set
    changed_final={i for i in baseline if baseline[i]!=final[i]}
    # The reconciling function may return an id for a row which had
    # no decision before; verify the actual current decisions independently.
    expected_changed_ids=set(changed_final)
    assert expected_changed_ids<=set(changed),dict(unknown_updates=sorted(expected_changed_ids-set(changed)))
    assert len(expected_changed_ids)>=15,dict(actual=len(expected_changed_ids))
    for tid,(ow,oy,src,status) in baseline.items():
        nw,ny,ns,nstatus=final[tid]
        assert nw==ow or (ow is None and nw),f'WHO changed unexpectedly: {tid} {ow}->{nw}'
        if oy is not None:
            assert ny==oy, f'Existing WHY overridden for #{tid}: {oy}->{ny}'
        if src=='HUMAN':
            assert final[tid]==baseline[tid],f'Human decision overwritten for #{tid}'
        if ny is not None and oy is None:
            assert ns=='RULE' and nstatus=='NEEDS_HUMAN_REVIEW', f'Unreviewed classification marked final: {tid}'
    result={}
    for payee in ('IGNAS TAMOSAUSKAS','LEONEL ESPINOZA'):
        people=db.execute(select(m.BankOccurrence).where(m.BankOccurrence.canonical_name==payee)).scalars().all()
        assert len(people)==1,payee
        who_id=people[0].id
        affected=[tid for tid in baseline if final[tid][0]==who_id and baseline[tid][1] is None]
        predicted=[tid for tid in affected if final[tid][1] is not None]
        whycodes={r.id:r.code for r in db.scalars(select(m.BankTransactionReason))}
        why_values={whycodes[final[i][1]] for i in predicted}
        assert len(predicted)>=2 and len(why_values)==1,(payee, len(predicted),whycodes)
        assert all('CONTRACT' in v or '1099' in v for v in why_values),(payee,why_values)
        result[payee]={'eligible_without_why':len(affected),'new_proposals':len(predicted),'why_codes':sorted(why_values)}
    unresolved_before=sum(x[1] is None for x in baseline.values())
    unresolved_after=sum(x[1] is None for x in final.values())
    print('BANK_DYNAMIC_ZELLE_DRY_RUN_PASS',json.dumps({
        'historical_exact_links':res['linked'],
        'changed_why':len(expected_changed_ids),
        'zelle_missing_before':unresolved_before,
        'zelle_missing_after':unresolved_after,
        'payees':result,
    },sort_keys=True))
    db.rollback()
memory.close()
