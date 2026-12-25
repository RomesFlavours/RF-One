"""Apply a guarded, narrowly scoped WHY-learning patch to current staging image.

Input and output are exact copies of the active recognition.py. Every anchor
must match once; otherwise refuse to patch and refuse deployment.
"""
from __future__ import annotations
import pathlib
import sys

def patch(raw: str) -> str:
    eol = '\r\n' if '\r\n' in raw else '\n'
    src = raw.replace('\r\n', '\n')
    def change(before: str, after: str) -> None:
        nonlocal src
        n = src.count(before)
        if n != 1:
            raise ValueError(f'Expected one unique anchor; found {n}: {before[:110]!r}')
        src = src.replace(before, after, 1)

    change(
        'def learn_confirmed(session, *, batch_id=None, ids=None):',
        'from .vendor_why_proposals import same_payment_confirmed_why, semantic_vendor_hint\n\n\n'
        'def learn_confirmed(session, *, batch_id=None, ids=None):',
    )
    change(
        '    local_choices=defaultdict(set)\n    local_seen=defaultdict(set)',
        '    local_choices=defaultdict(set)\n'
        '    confirmed_by_fingerprint=defaultdict(set)\n'
        '    local_seen=defaultdict(set)',
    )
    change(
        '                    local_choices[(e.occurrence_id,t.amount_minor>0),payer(t)].add(my)\n',
        '                    local_choices[(e.occurrence_id,t.amount_minor>0),payer(t)].add(my)\n'
        "                    if key and key[0] in ('ach','exact'):\n"
        '                        confirmed_by_fingerprint[e.occurrence_id,t.amount_minor>0,payer(t),key].add(my)\n',
    )
    change(
        '            local_choices[(e.occurrence_id,t.amount_minor>0),payer(t)].add(e.transaction_reason_id)\n',
        '            local_choices[(e.occurrence_id,t.amount_minor>0),payer(t)].add(e.transaction_reason_id)\n'
        "            if key and key[0] in ('ach','exact'):\n"
        '                confirmed_by_fingerprint[e.occurrence_id,t.amount_minor>0,payer(t),key].add(e.transaction_reason_id)\n',
    )
    change(
        '        if linked and not (e and e.transaction_reason_id):\n'
        '            reason=None # invoice matching alone does not prove an AP posting',
        '        # Verified HUMAN evidence for this exact ACH/exact payment identity and payer.\n'
        '        # Never infer every transaction of a vendor from one unrelated purchase.\n'
        '        if w and reason is None and not linked and t.amount_minor<0:\n'
        "            history=(confirmed_by_fingerprint.get((w,False,payer(t),key),set())\n"
        "                     if key and key[0] in ('ach','exact') else set())\n"
        '            proposal=same_payment_confirmed_why(history,valid)\n'
        '            if proposal is None and not history and not why[signed]:\n'
        '                proposal=semantic_vendor_hint(\n'
        '                    who_name=canonical.get(w), description=t.description_original,\n'
        '                    is_outgoing=True, active_code_ids=codes,\n'
        '                    has_conflicting_confirmed_purposes=len(why[signed])>1)\n'
        '            if proposal is not None:\n'
        '                reason=proposal.reason_id\n'
        "                scope=proposal.evidence+' (requires human review)'\n"
        '        if linked and not (e and e.transaction_reason_id):\n'
        '            reason=None # invoice matching alone does not prove an AP posting',
    )
    compile(src, 'recognition.py', 'exec')
    return src.replace('\n',eol) if eol=='\r\n' else src

if __name__=='__main__':
    original,target=map(pathlib.Path,sys.argv[1:3])
    target.write_text(patch(original.read_text(encoding='utf-8')),encoding='utf-8')
    print('PATCHED_RECOGNITION_OK',target.stat().st_size)
