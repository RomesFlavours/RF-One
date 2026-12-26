"""Pin RF Bank r14 UI to the same shell as RF-One Compensation.

Only Bank templates, bank_movements.js compact preference and the dedicated
Bank server's parent-home URL are modified. Bank logic/data stays identical.
"""
from __future__ import annotations
from pathlib import Path
import sys


def once(src, old, new, label):
    n = src.count(old)
    if n != 1:
        raise AssertionError(f"{label}: unique anchor expected, got {n}")
    return src.replace(old, new, 1)


def base_template(src):
    s = once(src,
        '<a href="{{ url_for(\'home\') }}" class="brand">',
        '<a href="{{ config.get(\'BANK_PARENT_HOME_URL\', \'/\') }}" class="brand">',
        "RF-One global brand link")
    s = once(s, "{% if local_env %}\n",
        "{% if local_env and local_env.kind != 'PRODUCTION' %}\n",
        "hide technical production environment data")
    return s


def nav_macro(src):
    s = src.replace("('RF-One', url_for('home'))",
                    "('RF-One', config.get('BANK_PARENT_HOME_URL', '/'))")
    if s == src or s.count("config.get('BANK_PARENT_HOME_URL', '/')") != 2:
        raise AssertionError("Bank breadcrumbs RF-One link count changed")
    s = once(s,
        '<p class="module-tagline">Monthly bank and card reconciliation.</p>',
        '<p class="module-tagline">Riconciliazione bancaria, classificazione e consolidamento.</p>',
        "module tagline")
    s = once(s,
        '</div>\n</div>\n\n<nav class="module-tabs module-tabs--equal"',
        '''</div>
<a href="{{ url_for('bank_instructions') }}" class="bank-help-link"
   style="margin-left:auto;align-self:center;display:inline-block;padding:.45rem .8rem;
   border:1px solid #c6cdb7;border-radius:6px;color:#3c502f;background:#f3f5ec;
   text-decoration:none;font-weight:600;white-space:nowrap">How works</a>
</div>

<nav class="module-tabs module-tabs--equal"''',
        "Bank How works link")
    return s


def movements_html(src):
    s = once(src,
        ".movements-wrap .site-header { padding:.2rem 0; margin-bottom:.25rem; }",
        ".movements-wrap .site-header { width:min(100%,1100px); margin:.4rem auto 1.25rem;"
        "padding:1.15rem 0 .8rem; border-bottom:1px solid #d8ddc9; }",
        "RF-One page header")
    s = once(s,
        ".movements-wrap .brand-logo { height:34px; }",
        ".movements-wrap .brand-logo { height:76px; width:auto; max-width:95px; object-fit:contain; }",
        "RF-One logo size")
    s = once(s,
        ".movements-wrap .breadcrumb { margin-bottom:.15rem; font-size:12px; }",
        ".movements-wrap .breadcrumb { margin-bottom:.75rem; font-size:14px; }",
        "breadcrumb spacing")
    s = once(s,
        ".movements-wrap .module-header { margin:0 0 .2rem; }",
        ".movements-wrap .module-header { margin:0 0 .65rem; display:flex;"
        "align-items:center; flex-wrap:wrap; gap:12px; }",
        "module header")
    s = once(s,
        ".movements-wrap .module-title { font-size:1.05rem; }",
        ".movements-wrap .module-title { font-size:1.58rem; }",
        "module title size")
    s = once(s,
        ".movements-wrap .module-tabs { margin:0 0 .25rem; }",
        ".movements-wrap .module-tabs { margin:0 0 1rem; }",
        "module tabs spacing")
    s = once(s,
        "color:var(--olive-900); background:var(--olive-050); border-color:var(--olive-300); }",
        "color:var(--olive-900); background:var(--olive-050);"
        " border-color:var(--olive-300); display:none!important; }",
        "remove unusual Movimenti-only chrome toggle")
    s = once(s,
        ".movements-wrap { max-width:none; display:flex; flex-direction:column; }",
        ".movements-wrap { max-width:none; display:flex; flex-direction:column; }"
        ".movements-wrap #mv-navigation{width:min(100%,1100px);margin:0 auto 1rem;}"
        ".movements-wrap .site-header .brand-wordmark{font-size:1.7rem;}"
        ".movements-wrap .site-header .brand-suffix{font-size:.84rem;letter-spacing:.1em;}",
        "normal RF-One brand shell")
    s = once(s, "const key = 'rfbank.movimenti.compactHeader.v2';",
             "const key = 'rfbank.movimenti.compactHeader.v3';",
             "new default header visibility preference")
    s = once(s,
        "compact(saved === null ? true : saved === '1');",
        "compact(false);",
        "show shell on first load and after old compact preferences")
    s = once(s, "} catch { compact(true); }", "} catch { compact(false); }",
             "RF-One shell visibility fallback")
    return s


def movements_js(src):
    # The compact-header controller is inline in the Movimenti HTML, not JS.
    return src


def server_with_home(src):
    needle = "    app = website.app\n"
    return once(src, needle,
                needle + "    app.config['BANK_PARENT_HOME_URL'] = world_url.rstrip('/') + '/'\n",
                "canonical RF-One parent home")


if __name__ == "__main__":
    if len(sys.argv) != 14:
        raise SystemExit(
            "usage: patch BASE_IN BASE_OUT MACRO_IN MACRO_OUT MOV_IN MOV_OUT "
            "JS_IN JS_OUT PROD_SERVER_IN PROD_SERVER_OUT STAGE_SERVER_IN STAGE_SERVER_OUT "
            "INSTRUCTIONS_OUT")
    args = list(map(Path, sys.argv[1:]))
    bp,bo,np,no,mp,mo,jp,jo,pp,po,sp,so,io = args
    bo.write_text(base_template(bp.read_text("utf8")), "utf8")
    no.write_text(nav_macro(np.read_text("utf8")), "utf8")
    mo.write_text(movements_html(mp.read_text("utf8")), "utf8")
    jo.write_text(movements_js(jp.read_text("utf8")), "utf8")
    po.write_text(server_with_home(pp.read_text("utf8")), "utf8")
    so.write_text(server_with_home(sp.read_text("utf8")), "utf8")
    assert io.exists() and io.stat().st_size > 1000
    for file in (bo,no,mo,jo,po,so):
        assert file.stat().st_size > 1000
    compile(po.read_text("utf8"), "production_bank_server.py", "exec")
    compile(so.read_text("utf8"), "staging_bank_server.py", "exec")
    print("BANK_UNIFIED_RFONE_UI_AND_HOME_PATCH_PASS")
