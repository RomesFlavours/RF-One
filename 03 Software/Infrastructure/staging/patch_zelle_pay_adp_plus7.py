"""Guarded patch of ONLY recognition.reconcile_zelle on pinned AWS staging code."""
from pathlib import Path
import sys


def once(src, before, after):
    n=src.count(before)
    if n!=1:
        raise AssertionError(f"Expected one unique anchor, got {n}: {before[:150]!r}")
    return src.replace(before,after,1)


def patch(raw):
    start="def reconcile_zelle(session):"
    end="\n\n# The current confirmed decisions are the persistent alias register."
    a=raw.index(start)
    b=raw.index(end,a)
    current=raw[a:b]
    current=once(current,
        "    eligible=[]\n",
        "    from .zelle_adp_plus7 import ZelleADPIndex\n"
        "    adp_index = ZelleADPIndex.load(session)\n"
        "    if tables.has_table('bank_consolidations'):\n"
        "        version=session.execute(text('SELECT max(id) FROM bank_consolidations')).scalar_one_or_none()\n"
        "        if version is not None:\n"
        "            protected.update(session.scalars(text('SELECT transaction_id FROM bank_consolidation_records WHERE consolidation_id=:v'),{'v':version}))\n"
        "    eligible=[]\n")
    current=once(current,
        "        if e and (e.decision_source!='RULE' or e.decision_status!='NEEDS_HUMAN_REVIEW' or\n"
        "                  e.transaction_reason_id or e.occurrence_id!=who or e.confirmed_by_account_id or\n"
        "                  e.accounting_destination_source=='TRANSACTION'):\n"
        "            continue\n"
        "        if e:continue\n"
        "        why=None\n"
        "        why_evidence='structured recipient'\n",
        "        if e and (e.decision_source!='RULE' or e.decision_status!='NEEDS_HUMAN_REVIEW' or\n"
        "                  e.occurrence_id!=who or e.confirmed_by_account_id or\n"
        "                  e.accounting_destination_source=='TRANSACTION'):\n"
        "            continue\n"
        "        payment=payments.get(ref)\n"
        "        proposed=adp_index.decide(\n"
        "            recipient=payment.get('recipient') if payment else None,\n"
        "            memo=payment.get('memo') if payment else None,\n"
        "            transaction_date=t.posting_date)\n"
        "        why,why_evidence=(proposed if proposed else (None,'structured recipient'))\n"
        "        # A RULE proposal may be refreshed from the now complete ADP\n"
        "        # evidence. HUMAN and consolidated decisions were excluded above.\n"
        "        if e and (why is None or e.transaction_reason_id==why):\n"
        "            continue\n")
    out=raw[:a]+current+raw[b:]
    compile(out,'recognition.py','exec')
    # Mechanical isolation: no source outside the Zelle function can change.
    assert out[:a]==raw[:a]
    assert out[a+len(current):]==raw[b:]
    return out


if __name__=="__main__":
    original,target=map(Path,sys.argv[1:3])
    result=patch(original.read_text(encoding="utf8"))
    target.write_text(result,encoding="utf8")
    print("BANK_ZELLE_ADP_ONLY_PATCH_OK", target.stat().st_size)
