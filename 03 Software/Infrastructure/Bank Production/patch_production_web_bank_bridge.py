"""Minimal, fail-closed production RF-One Web patch: retire old Bank UI/API routes,
launch the separately deployed production Bank using one-time authenticated SSO.

Production base image stays pinned. No Registry/Compensation/Training code changes.
"""
from pathlib import Path
import sys

ANCHOR = """register_bank_routes(
    app, require_domain_access=require_domain_access, SessionFactory=SessionFactory,
    load_current_account=load_current_account, require_csrf=require_csrf,
)
"""

BRIDGE = '''# RF-BANK-PRODUCTION-CUTOVER-20261226
# Only Bank requests are moved. All other modules keep their existing routes.
from markupsafe import escape as _bank_escape
import production_bank_sso as _bank_production_sso


@app.before_request
def _retire_legacy_bank_20261226():
    path = request.path
    if path == "/bank/launch" or not (path == "/bank" or path.startswith("/bank/")):
        return None
    if request.method in ("GET", "HEAD"):
        return redirect(url_for("bank_production_launch"), code=303)
    return ("Il vecchio Bank è stato disattivato. Riapri Bank dalla Home RF-One.", 410)


@app.route("/bank/launch", methods=["GET"])
@require_domain_access("BANK")
def bank_production_launch():
    """Verify the real RF-One account and mint a short-lived, one-use SSO ticket."""
    with SessionFactory() as db:
        account = load_current_account(db)
        if account is None or account.status != "ACTIVE":
            abort(403)
        identity = _bank_production_sso.AuthorizedBankUser(
            username=account.username,
            display_name=account.display_name or account.username,
            source_account_id=account.id,
            bank_enabled=True,
            account_active=True,
        )
    shared_secret = os.environ.get("BANK_PRODUCTION_SSO_SECRET")
    bank_base = os.environ.get("BANK_PRODUCTION_URL", "").rstrip("/")
    if not shared_secret or not bank_base.startswith("https://"):
        raise RuntimeError("Production Bank SSO destination is not configured")
    ticket = _bank_production_sso.issue(shared_secret, identity)
    target = bank_base + "/sso/launch"
    # POST-only handoff: ticket never enters URL/browser history/referrers.
    markup = (
        "<!doctype html><html lang='it'><head><meta charset='utf-8'>"
        "<meta name='referrer' content='no-referrer'>"
        "<title>Accedi a RF Bank</title></head><body>"
        "<p>Accesso sicuro a RF Bank…</p>"
        "<form id='bank-handoff' method='post' action='"
        + str(_bank_escape(target)) + "'>"
        "<input type='hidden' name='ticket' value='"
        + str(_bank_escape(ticket)) + "'>"
        "<button type='submit'>Apri RF Bank</button>"
        "</form><script>document.getElementById('bank-handoff').submit();</script>"
        "</body></html>"
    )
    response = app.response_class(markup, mimetype="text/html")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; base-uri 'none'; frame-ancestors 'none';"
        " script-src 'unsafe-inline'; style-src 'none';"
        " form-action " + bank_base
    )
    return response


'''

def patch(original):
    if original.count(ANCHOR) != 1:
        raise AssertionError(f"Expected one production Bank registration, found {original.count(ANCHOR)}")
    if "RF-BANK-PRODUCTION-CUTOVER-20261226" in original:
        raise AssertionError("Production Bank bridge already installed")
    rewritten = original.replace(ANCHOR, BRIDGE + ANCHOR, 1)
    compile(rewritten, "app.py", "exec")
    assert rewritten[:original.index(ANCHOR)] == original[:original.index(ANCHOR)]
    assert "register_compensation_routes(" in rewritten
    assert "register_tips_validation_routes(" in rewritten
    assert "register_organizational_responsibility_routes(" in rewritten
    return rewritten


if __name__ == "__main__":
    src, dst = [Path(p) for p in sys.argv[1:3]]
    changed = patch(src.read_text(encoding="utf-8"))
    dst.write_text(changed, encoding="utf-8")
    print("BANK_PRODUCTION_WEB_BRIDGE_PATCH_PASS", len(changed))
