"""Registry > possible duplicate people (REGISTRY_DUPLICATE_WATCH_001, 21 Dec 2026).

The daily check (rfone_data_store/registry_duplicate_watch.py) starts from normal web requests: the first one
after 07:00 New York starts it in a background thread, once a day for all workers. Administrators see a banner on
Registry > People when the last result has something unresolved, a list page, and "Run check now" (at most once a
minute for everybody). Nothing here changes a card or Clover. RFONE_REGISTRY_DUPLICATE_WATCH=0 switches it off.
"""
import time

from flask import abort, flash, redirect, render_template, request, url_for

from rfone_data_store import registry_duplicate_watch as watch


def _base():
    from rfone_data_store.public_entry import public_base_url
    return (public_base_url() or request.host_url or "").rstrip("/")


def banner(db, account):
    """What the Registry People tab shows an administrator, or None."""
    if account is None or account.status != "ACTIVE" or not (account.is_admin or account.is_owner):
        return None
    result = watch.latest(db)
    if not result or result["unresolved"] <= 0:
        return None
    n = result["people"] or result["unresolved"]
    return {"people": n, "date": result["date"],
            "text": watch._t(f"{n} possible duplicate {'person' if n == 1 else 'people'} found on {result['date']}.",
                             f"{n} {'possibile persona doppia trovata' if n == 1 else 'possibili persone doppie trovate'} il {result['date']}."),
            "link": watch._t("Review", "Controlla")}


def register_duplicate_watch_routes(app, *, SessionFactory, require_admin, load_current_account, require_csrf):
    @app.before_request
    def registry_duplicate_watch_daily():
        # Tests of other features build this app too: the daily thread starts there only when a test asks for it.
        if app.testing and not app.config.get("RFONE_DUPLICATE_WATCH_IN_TESTS"):
            return None
        try:
            watch.maybe_start(SessionFactory, base=_base(), logger=app.logger)
        except Exception:
            app.logger.warning("Registry duplicate check could not start")
        return None

    def admin_only(db):
        account = load_current_account(db)
        if account is None or account.status != "ACTIVE" or not (account.is_admin or account.is_owner):
            abort(403)
        return account

    @app.route("/admin/registry/duplicates")
    @require_admin
    def registry_duplicates_list():
        if not watch.enabled():
            abort(404)
        with SessionFactory() as db:
            admin_only(db)
            result = watch.latest(db)
            ready = watch.available(db)
        groups = (result or {}).get("groups") or []
        return render_template("registry_duplicates.html", result=result, ready=ready, base=_base(),
                               open_groups=[g for g in groups if not g.get("marked_different")],
                               marked_groups=[g for g in groups if g.get("marked_different")],
                               card_url=lambda card_id: url_for("role_profiles_home", tab="people", person=f"employee:{card_id}"),
                               it=watch._it(), t=watch._t)

    @app.route("/admin/registry/duplicates/run", methods=["POST"])
    @require_admin
    def registry_duplicates_run():
        if not watch.enabled():
            abort(404)
        require_csrf()
        with SessionFactory() as db:
            admin_only(db)
            if not watch.available(db):
                flash(watch._t("The duplicate check is not installed on this database yet.",
                               "Il controllo dei doppioni non è ancora installato su questo database."), "error")
            elif not watch.claim_run_now(db, time.time()):
                flash(watch._t("The check ran less than a minute ago. Try again in a minute.",
                               "Il controllo è stato eseguito meno di un minuto fa. Riprova tra un minuto."), "error")
            else:
                result = watch.run_check(db)
                flash(watch._t(f"Check done: {result['unresolved']} unresolved, {result['total'] - result['unresolved']} marked as different people.",
                               f"Controllo fatto: {result['unresolved']} da risolvere, {result['total'] - result['unresolved']} segnate come persone diverse."), "info")
        return redirect(url_for("registry_duplicates_list"))
