"""Fix Bank Movimenti details panel layout on the current immutable staging image.

The wide ledger must scroll INSIDE its column. It must not spill into the
right-hand details panel. The details title/close control remains visible while
the user scrolls a long movement description or enrichment evidence.
"""
from pathlib import Path
import sys

def once(value, old, new, label):
    count=value.count(old)
    if count!=1:
        raise AssertionError(f"{label}: expected one anchor, found {count}: {old[:100]!r}")
    return value.replace(old,new,1)

def patch_template(src):
    s=once(src,
        '#area{display:block;min-width:0}',
        '#area{display:block;min-width:0;max-width:100%;width:100%}',
        'area bounds')
    s=once(s,
        '#area:has(#drawer:not([hidden])){display:grid;grid-template-columns:minmax(0,1fr) minmax(280px,340px);gap:10px;align-items:start}',
        '#area:has(#drawer:not([hidden])){display:grid;grid-template-columns:minmax(0,1fr) minmax(280px,340px);gap:10px;align-items:start}',
        'grid selector')
    s=once(s,
        '#viewport{min-width:0;overflow:visible;background:transparent;border:0;border-radius:0;position:relative}',
        '#viewport{min-width:0;max-width:100%;overflow-x:auto;overflow-y:auto;'
        'background:transparent;border:0;border-radius:0;position:relative;'
        'overscroll-behavior-x:contain}',
        'ledger overflow')
    s=once(s,
        'aside{width:auto;background:white;border:1px solid var(--olive-300);border-radius:8px;overflow:auto;padding:14px;overflow-wrap:anywhere;position:sticky;top:10px;max-height:calc(100vh - 20px)}',
        '#drawer{width:100%;min-width:0;max-width:100%;box-sizing:border-box;'
        'background:white;border:1px solid var(--olive-300);border-radius:8px;'
        'overflow-x:hidden;overflow-y:auto;overflow-wrap:anywhere;'
        'padding:14px;position:sticky;top:10px;max-height:calc(100dvh - 28px);'
        'overscroll-behavior:contain;z-index:5}',
        'detail drawer')
    s=once(s,
        '.source-tag{background:var(--olive-150);',
        '#drawer .detail-header{position:sticky;top:-14px;z-index:2;'
        'background:white;margin:-14px -14px 12px;padding:14px;'
        'border-bottom:1px solid var(--olive-300)}'
        '#drawer .detail-header h2{min-width:0;overflow-wrap:anywhere}'
        '#drawer .detail-header #closeDetail{flex:0 0 auto}'
        '.source-tag{background:var(--olive-150);',
        'detail sticky header')
    s=once(s,
        '@media(max-width:1100px){#area:has(#drawer:not([hidden])){display:block}aside{position:static;max-height:none;margin-top:10px}}',
        '@media(max-width:1100px){#area:has(#drawer:not([hidden])){display:block}'
        '#drawer{position:relative;top:auto;max-height:min(72dvh,720px);margin-top:10px}}',
        'mobile drawer')
    return s

def patch_js(src):
    s=once(src,
        "$('drawer').innerHTML='<div class=\"line\"><h2>Movimento #'+id+'</h2><button id=\"closeDetail\">Chiudi</button></div>",
        "$('drawer').innerHTML='<div class=\"line detail-header\"><h2>Movimento #'+id+'</h2><button id=\"closeDetail\">Chiudi</button></div>",
        'drawer header markup')
    s=once(s,
        " $('closeDetail').onclick=closeDetails;\n",
        " $('drawer').scrollTop=0;\n $('closeDetail').onclick=closeDetails;\n",
        'reset drawer scroll')
    return s

if __name__=='__main__':
    ti,to,ji,jo=map(Path,sys.argv[1:])
    to.write_text(patch_template(ti.read_text(encoding='utf8')),encoding='utf8')
    jo.write_text(patch_js(ji.read_text(encoding='utf8')),encoding='utf8')
    print('BANK_DRAWER_LAYOUT_PATCH_OK',to.stat().st_size,jo.stat().st_size)
