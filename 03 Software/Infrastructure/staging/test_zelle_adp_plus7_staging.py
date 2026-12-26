"""Dry-run Zelle-only +7 classification on in-memory copy of staging RF Bank.

No writes can reach the staging file or any production database.
"""
import json,sqlite3,sys
from collections import defaultdict
from sqlalchemy import create_engine,select,text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from rfone_data_store import models as m
from rfone_data_store.bank_reconciliation import recognition
from rfone_data_store.bank_reconciliation.zelle_adp_purpose_data import provision
from rfone_data_store.bank_reconciliation.zelle_adp_plus7 import ZelleADPIndex,zelle_pay_memo


def snap(db):
    return {r[0]:tuple(r[1:]) for r in db.execute(text("""
        SELECT t.id,t.explanation_id,e.occurrence_id,e.transaction_reason_id,
               e.decision_source,e.decision_status
        FROM financial_transactions t
        LEFT JOIN bank_transaction_explanations e ON e.id=t.explanation_id
    """)).all()}


def test(path):
    source=sqlite3.connect("file:"+path+"?mode=ro",uri=True)
    memory=sqlite3.connect(":memory:")
    source.backup(memory);source.close()
    engine=create_engine("sqlite://",creator=lambda:memory,poolclass=StaticPool,future=True)
    with Session(engine,autoflush=False) as db:
        initial=snap(db)
        json_before={r[0]:r[1] for r in db.execute(text(
            "SELECT id,parsed_json FROM bank_enrichment_files WHERE kind='adp'"))}
        original_link_count=db.execute(text("SELECT count(*) FROM bank_enrichment_links")).scalar_one()
        original_adp_count=len(json_before)
        purpose=provision(db)
        assert purpose["payroll_why"]!=purpose["contract_why"]
        assert len({purpose["payroll_why"],purpose["contract_why"]})==2
        resolver=ZelleADPIndex.load(db)
        assert resolver.person_dates and resolver.coverage_start and resolver.coverage_end

        memo_by_id={}
        for tid,fid,ref,raw in db.execute(text("""
            SELECT l.transaction_id,l.file_id,l.source_ref,f.parsed_json
            FROM bank_enrichment_links l JOIN bank_enrichment_files f ON f.id=l.file_id
            WHERE f.kind='zelle'
        """)):
            data=json.loads(raw)
            payment=next((x for x in data.get('payments',[]) if str(x.get('id'))==ref),None)
            if payment:
                memo_by_id[tid]=payment.get('memo')

        pay_ids={tid for tid,memo in memo_by_id.items() if zelle_pay_memo(memo)}
        tip_ids={tid for tid,memo in memo_by_id.items() if str(memo or '').strip().upper().endswith((' TIP',' TIPS'))}
        assert 100<=len(pay_ids)<=400,len(pay_ids)
        tip_before={tid:initial.get(tid) for tid in tip_ids}
        changed=recognition.reconcile_zelle(db)
        db.flush()
        final=snap(db)
        updated={tid for tid in final if final[tid]!=initial[tid]}
        altered_nonzelle=updated-pay_ids
        # Existing non-Pay rules may discover WHO, but no WHY outside Pay may
        # be reclassified; most are already linked and should be stable.
        improper_why={tid for tid in updated-pay_ids
            if initial.get(tid) and initial[tid][2]!=final[tid][2]}
        assert not improper_why,dict(unexpected=sorted(improper_why)[:20])
        assert all(initial[tid][2]==final[tid][2] for tid in tip_ids), "Tips reclassified"
        assert all(
            final[tid]==entry for tid,entry in initial.items()
            if entry[3]=='HUMAN'
        ),"HUMAN decision overwritten"
        assert {r[0]:r[1] for r in db.execute(text(
            "SELECT id,parsed_json FROM bank_enrichment_files WHERE kind='adp'"))}==json_before
        assert len(json_before)==original_adp_count

        txn=db.get(m.FinancialTransaction,1404)
        explanation=db.get(m.BankTransactionExplanation,txn.explanation_id)
        assert explanation.transaction_reason_id==purpose["contract_why"],(
            explanation.transaction_reason_id,purpose)
        assert explanation.decision_status=='NEEDS_HUMAN_REVIEW'
        assert explanation.decision_source=='RULE'
        assert txn.source_memo is None
        current=db.execute(text(
            "SELECT count(*) FROM bank_enrichment_links")).scalar_one()
        # Original linked PDF is preserved.
        assert current>=original_link_count

        before_unclassified=sum(initial[t][2] is None for t in pay_ids if t in initial)
        after_unclassified=sum(final[t][2] is None for t in pay_ids if t in final)
        changed_why={t for t in updated if final[t][2]!=initial[t][2]}
        assert after_unclassified <= before_unclassified
        assert len(changed_why)>=1, "No Zelle Pay classifications updated"
        assert 1404 in changed_why, "Fosterr movement #1404 was not reclassified"
        assert all(final[t][3]=='RULE' and final[t][4]=='NEEDS_HUMAN_REVIEW'
                   for t in changed_why)
        print('BANK_ZELLE_ADP_PLUS7_REAL_DATA_PASS',json.dumps({
            'pay_movement_count':len(pay_ids),
            'pay_missing_before':before_unclassified,
            'pay_missing_after':after_unclassified,
            'changed_why':len(changed_why),
            'payroll_assignments':sum(final[t][2]==purpose['payroll_why'] for t in pay_ids),
            'contract_assignments':sum(final[t][2]==purpose['contract_why'] for t in pay_ids),
            'tips_unchanged':len(tip_ids),
            'human_protected':sum(v[3]=='HUMAN' for v in initial.values()),
            'non_pay_why_unchanged':not improper_why,
            'adp_documents_unchanged':True,
            'fosterr_1404_why':explanation.transaction_reason_id,
            'neutral_contract_reason':purpose['contract_why'],
            'new_or_updated_link_count':current-original_link_count,
            'changed_only_Zelle_pay_why':len(changed_why-{t for t in pay_ids}),
        },sort_keys=True))
        db.rollback()
    memory.close()


if __name__=='__main__':
    test(sys.argv[1])
