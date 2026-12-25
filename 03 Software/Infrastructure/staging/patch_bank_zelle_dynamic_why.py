"""Narrow, fail-closed patch for the deployed Bank staging recognition module.

Only replaces legacy WHY-name lookup within reconcile_zelle; all WHO matching,
payment evidence and human protections stay unchanged.
"""
from __future__ import annotations
import pathlib,sys

def patch(src):
    anchor='def reconcile_zelle(session):'
    end='def _identity(t):'
    if src.count(anchor)!=1 or src.count(end)!=1:
        raise ValueError('Zelle function anchors not unique')
    p=src.index(anchor)
    q=src.index(end,p)
    block=src[p:q]

    a=block.index('    reasons = {r.name:r.id')
    b=block.index('    protected = set(',a)
    block=block[:a]+(
        '    from rfone_data_store.bank_reconciliation.dynamic_why import (\n'
        '        catalog_rows, historical_purpose_index, propose_memo_purpose\n'
        '    )\n'
        '    dynamic_catalog=catalog_rows(session,m)\n'
        '    historical=historical_purpose_index(session,m,dynamic_catalog)\n'
    )+block[b:]

    a='    eligible, tipped = [],set()'
    assert block.count(a)==1
    block=block.replace(a,'    eligible=[]',1)
    a='        if tip:\n            tipped.add(who)\n'
    assert block.count(a)==1
    block=block.replace(a,'',1)

    a=block.index('        why=None\n')
    b=block.index('        if e and not why:',a)
    block=block[:a]+(
        '        why,why_evidence=propose_memo_purpose(\n'
        '            session,m,dynamic_catalog,who,memo,t,historical=historical)\n'
    )+block[b:]

    a='explanation_notes=f"Zelle file {ref[0]} payment {ref[1]}: recipient and memo; review required")'
    assert block.count(a)==1
    block=block.replace(a,
        'explanation_notes=f"Zelle file {ref[0]} payment {ref[1]}: '
        '{why_evidence or \'WHO and memo evidence\'}; review required")',1)

    out=src[:p]+block+src[q:]
    compile(out,'recognition.py','exec')
    if 'reasons.get(' in block:
        raise AssertionError('Legacy hardcoded WHY names remain in Zelle')
    return out

if __name__=='__main__':
    original,destination=map(pathlib.Path,sys.argv[1:3])
    result=patch(original.read_text(encoding='utf-8'))
    destination.write_text(result,encoding='utf-8')
    print('DYNAMIC_ZELLE_PATCH_OK',destination.stat().st_size)
