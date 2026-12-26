"""Replace only the existing production Bank redirect bridge with same-origin proxy.

Production app.py is extracted from the exact currently-running prod image.
No non-Bank view registration, database function or module is edited.
"""
from __future__ import annotations

from pathlib import Path
import sys

START = "# RF-BANK-PRODUCTION-CUTOVER-20261226"
END = "register_bank_routes(\n"

BRIDGE = '''# RF-BANK-PRODUCTION-CUTOVER-20261226 — SAME-ORIGIN BANK PROXY
# Bank-only paths remain under rfone.romesflavours.com/bank/... .
# Non-Bank RF-One app routes and database are unchanged.
import bank_origin_proxy as _bank_proxy
import production_bank_sso as _bank_production_sso
from rfone_data_store import rfone_web_session as _bank_web_permissions


def _bank_production_url():
    base = os.environ.get("BANK_PRODUCTION_URL", "").rstrip("/")
    _bank_proxy._base_url(base)  # fail closed when misconfigured
    return base


@app.before_request
def _bank_same_origin_20261226():
    path = request.path
    if path == "/bank/launch" or not (path == "/bank" or path.startswith("/bank/")):
        return None
    with SessionFactory() as db:
        account = load_current_account(db)
        if account is None:
            if request.method in ("GET", "HEAD"):
                return redirect("/login?next=/bank", code=302)
            return ("Login RF-One richiesto", 401)
        if account.status != "ACTIVE" or not _bank_web_permissions.account_may_enter_domain(
                db, account, "BANK"):
            return ("Accesso Bank non autorizzato", 403)
    if path in ("/bank", "/bank/"):
        return redirect("/bank/movimenti" if request.cookies.get("rfone_production_bank")
                        else "/bank/launch", code=303)
    if not request.cookies.get("rfone_production_bank"):
        if request.method in ("GET", "HEAD"):
            return redirect("/bank/launch", code=303)
        return ("Sessione Bank mancante. Riapri Bank da RF-One.", 401)
    return _bank_proxy.forward_bank(_bank_production_url(), "rfone_production_bank")


@app.route("/bank/launch", methods=["GET"])
@require_domain_access("BANK")
def bank_production_launch():
    """Signed single-use server-side Bank handoff; browser never leaves RF-One."""
    with SessionFactory() as db:
        account = load_current_account(db)
        if account is None or account.status != "ACTIVE" or not (
                _bank_web_permissions.account_may_enter_domain(db, account, "BANK")):
            abort(403)
        user = _bank_production_sso.AuthorizedBankUser(
            username=account.username,
            display_name=account.display_name or account.username,
            source_account_id=account.id,
            bank_enabled=True,
            account_active=True,
        )
    shared_secret = os.environ.get("BANK_PRODUCTION_SSO_SECRET")
    if not shared_secret:
        raise RuntimeError("Production Bank SSO secret is not configured")
    ticket = _bank_production_sso.issue(shared_secret, user)
    return _bank_proxy.launch_bank(
        _bank_production_url(), ticket, "rfone_production_bank")


'''


def patch(original: str) -> str:
    if original.count(START) != 1:
        raise AssertionError("Existing production Bank bridge not unique")
    start = original.index(START)
    end = original.find(END, start)
    if end < 0:
        raise AssertionError("Production Bank registration boundary missing")
    old = original[start:end]
    assert "def bank_production_launch()" in old
    assert "RF-BANK-PRODUCTION-CUTOVER-20261226" in old
    updated = original[:start] + BRIDGE + original[end:]
    compile(updated, "app.py", "exec")
    assert updated[:start] == original[:start]
    assert updated[start + len(BRIDGE):] == original[end:]
    assert updated.count("register_bank_routes(") == original.count("register_bank_routes(")
    for item in ("register_compensation_routes(", "register_tips_validation_routes(",
                 "register_organizational_responsibility_routes("):
        assert updated.count(item) == original.count(item)
    assert "def _bank_same_origin_20261226" in updated
    assert "bank_origin_proxy" in updated
    return updated


if __name__ == "__main__":
    old,new = map(Path,sys.argv[1:3])
    out=patch(old.read_text(encoding="utf8"))
    new.write_text(out,encoding="utf8")
    print("BANK_PROD_SAME_ORIGIN_PATCH_OK",len(out))
