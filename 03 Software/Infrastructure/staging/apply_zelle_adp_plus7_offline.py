"""Apply tested Zelle+ADP +7 decisions to an OFFLINE COPY of staging SQLite.

Never accepts production DBs; caller must provide copied staging snapshot path.
We compare every bank row before/after and fail closed on unexpected changes.
"""
import json,sqlite3,sys
from sqlalchemy import create_engine,text
from sqlalchemy.orm import Session

from rfone_data_store.bank_reconciliation import recognition
from rfone_data_store.bank_reconciliation.zelle_adp_purpose_data import provision
from rfone_data_store.bank_reconciliation.zelle_adp_plus7 import zelle_pay_memo


def state(db):
    return {r[0]:tuple(r[1:]) for r in db.execute(text("""
       SELECT t.id,t.explanation_id,e.occurrence_id,e.transaction_reason_id,
              e.decision_source,e.decision_status
       FROM financial_transactions t
       LEFT JOIN bank_transaction_explanations e ON e.id=t.explanation_id
    """)).all()}


def verify_and_write(input_path,output_path):
    engine=create_engine("sqlite:///"+input_path,future=True)
    with Session(engine) as db:
        before=state(db)
        existing_catalog=db.execute(text(
            "SELECT count(*) FROM bank_transaction_reasons")).scalar_one()
        original_adp={r[0]:r[1] for r in db.execute(text(
            "SELECT id,parsed_json FROM bank_enrichment_files WHERE kind='adp'"))}
        original_count=db.execute(text(
            "SELECT count(*) FROM financial_transactions")).scalar_one()
        purpose=provision(db)
        assert purpose["contract_why"]!=purpose["payroll_why"]
        memo_by_id={}
        for txn,fid,ref,raw in db.execute(text("""
          SELECT l.transaction_id,l.file_id,l.source_ref,f.parsed_json
          FROM bank_enrichment_links l JOIN bank_enrichment_files f ON f.id=l.file_id
          WHERE f.kind='zelle'
        """)):
            data=json.loads(raw)
            p=next((r for r in data.get('payments',[])
                    if str(r.get('id'))==ref),None)
            if p:
                memo_by_id[txn]=p.get('memo')
        pay_ids={tid for tid,mem in memo_by_id.items() if zelle_pay_memo(mem)}
        tip_ids={tid for tid,mem in memo_by_id.items()
                 if str(mem or '').upper().strip().endswith((' TIP',' TIPS'))}
        assert len(pay_ids)>=100 and len(tip_ids)>=300
        legacy_human={tid:row for tid,row in before.items() if row[3]=='HUMAN'}
        recognition.reconcile_zelle(db)
        db.flush()
        after=state(db)
        assert set(before)==set(after)
        changed_why={tid for tid in before if before[tid][2]!=after[tid][2]}
        assert changed_why and changed_why<=pay_ids, (
            'Unexpected WHY changes',sorted(changed_why-pay_ids)[:20])
        assert all(before[tid][2]==after[tid][2] for tid in tip_ids)
        assert all(after[tid]==row for tid,row in legacy_human.items()), 'Human decisions overwritten'
        assert {r[0]:r[1] for r in db.execute(text(
            "SELECT id,parsed_json FROM bank_enrichment_files WHERE kind='adp'"))}==original_adp
        assert db.execute(text("SELECT count(*) FROM financial_transactions")).scalar_one()==original_count
        assert after[1404][2]==purpose['contract_why']
        assert all(after[tid][3]=='RULE' and after[tid][4]=='NEEDS_HUMAN_REVIEW'
                   for tid in changed_why)
        outcome={
          'zelle_pay':len(pay_ids),'tips_unchanged':len(tip_ids),
          'changed_why':len(changed_why),
          'pay_missing_before':sum(before[x][2] is None for x in pay_ids),
          'pay_missing_after':sum(after[x][2] is None for x in pay_ids),
          'payroll_classified':sum(after[x][2]==purpose['payroll_why'] for x in pay_ids),
          'contract_classified':sum(after[x][2]==purpose['contract_why'] for x in pay_ids),
          'manual_decisions_protected':len(legacy_human),
          'previous_why_count':existing_catalog,
          'current_why_count':db.execute(text("SELECT count(*) FROM bank_transaction_reasons")).scalar_one(),
          'fosterr_1404_why':after[1404][2],
        }
        assert outcome['pay_missing_after']==0, outcome
        db.commit()

    # Create a full, self-contained SQLite snapshot, including all journaling
    # state, to safely transport the result back into staging storage.
    with sqlite3.connect(input_path) as source,sqlite3.connect(output_path) as dst:
        source.backup(dst)
        assert dst.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
        bad=dst.execute('PRAGMA foreign_key_check').fetchall()
        assert not bad, ('Foreign key violations',bad[:5])
        assert dst.execute("SELECT count(*) FROM financial_transactions").fetchone()[0]==original_count
        assert dst.execute("SELECT count(*) FROM bank_zelle_pay_purpose_mapping").fetchone()[0]==2
    print('BANK_ZELLE_ADP_PLUS7_STAGING_COPY_COMMITTED',json.dumps(outcome,sort_keys=True))
    engine.dispose()


if __name__=='__main__':
    if len(sys.argv)!=3:
        raise SystemExit("Usage: apply.py COPIED_STAGING_INPUT SQLITE_OUTPUT")
    verify_and_write(sys.argv[1],sys.argv[2])
