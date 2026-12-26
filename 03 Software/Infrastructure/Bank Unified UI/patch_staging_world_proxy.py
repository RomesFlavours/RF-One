"""Keep RF1 World staging Bank on the same parent host under /bank/...

The staging launcher already controls access to the exact, configured
stage- owner. Preserve that authorization; replace only its final
cross-origin HTML handoff with a server-side one-time SSO + proxy.
"""
from pathlib import Path
import sys


def patch(original):
    anchor="    @app.before_request\n    def rf1_world_bank_launcher():"
    if original.count(anchor)!=1:
        raise AssertionError("RF1 World Bank launcher anchor changed")
    start=original.index(anchor)
    # The Bank launcher was the final function in stage_world_bank.py.
    prior=original[:start]
    trailing=original[start:]
    if "sso.issue(secret, owner)" not in trailing or "launch_page(bank_url, ticket)" not in trailing:
        raise AssertionError("Unexpected stage SSO launcher implementation")
    replacement='''    import bank_origin_proxy as bank_proxy

    @app.before_request
    def rf1_world_bank_launcher():
        if not bank_path(request.path):
            return None
        if not configured:
            return Response("Bank non è disponibile in RF1 World.", 503,
                            {"Cache-Control":"no-store"})
        with SessionFactory() as db:
            account = auth.load_current_account(db)
            if account is None:
                if request.method in ("GET", "HEAD"):
                    return redirect("/login?next=/bank")
                return Response("Login RF1 World richiesto", 401)
            owner = authorize(
                account, access.account_may_enter_domain(db, account, "BANK"),
                allowed,
            )
        if owner is None:
            abort(403)
        path = request.path
        if path in ("/bank", "/bank/", "/bank/launch"):
            if request.method != "GET":
                return Response("Metodo non consentito", 405)
            try:
                ticket = sso.issue(secret, owner)
            except PermissionError:
                abort(403)
            return bank_proxy.launch_bank(bank_url, ticket, "rf1world_bank")
        if not request.cookies.get("rf1world_bank"):
            if request.method in ("GET", "HEAD"):
                return redirect("/bank/launch", code=303)
            return Response("Sessione Bank scaduta; riapri Bank da RF1 World.", 401)
        return bank_proxy.forward_bank(bank_url, "rf1world_bank")
'''
    updated=prior+replacement
    compile(updated,"stage_world_bank.py","exec")
    assert updated[:start]==original[:start]
    assert "sso.issue(secret, owner)" in updated
    assert "bank_proxy.forward_bank" in updated
    assert "launch_page(bank_url, ticket)" not in updated
    return updated

if __name__=="__main__":
    source,target=map(Path,sys.argv[1:3])
    out=patch(source.read_text(encoding="utf8"))
    target.write_text(out,encoding="utf8")
    print("BANK_STAGE_WORLD_PROXY_PATCH_OK",len(out))
