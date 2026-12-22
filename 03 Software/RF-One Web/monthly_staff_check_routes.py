"""/staff-check: where the people in charge say who still works here (MONTHLY_STAFF_CHECK_001, 22 Dec 2026).

Open to those who can already do it on the Employees page (its administrators, and RF-One's). They can answer only for
people on the month's no-shift list; everything else in the Registry stays with administrators.
"""
import time

from flask import abort, flash, redirect, render_template, request, url_for

from rfone_data_store import monthly_staff_check as check


def register_monthly_staff_check_routes(app, *, SessionFactory, load_current_account, require_csrf):
    @app.before_request
    def monthly_staff_check_email():
        if app.testing and not app.config.get("RFONE_MONTHLY_STAFF_CHECK_IN_TESTS"):
            return None
        try:
            from rfone_data_store.public_entry import public_base_url
            check.maybe_start(SessionFactory, base=(public_base_url() or request.host_url or "").rstrip("/"), logger=app.logger)
        except Exception:
            app.logger.warning("Monthly staff check could not start")
        return None

    @app.route("/staff-check", methods=["GET", "POST"])
    def monthly_staff_check():
        now = time.time()
        month = check.month_before(now)
        with SessionFactory() as db:
            account = load_current_account(db)
            if account is None:
                return redirect(url_for("login", next=request.path))
            if not check.may_answer(db, account):
                abort(403)
            if not check.available(db):
                abort(404)
            if request.method == "POST":
                require_csrf()
                choice = request.form.get("answer")
                if choice not in ("works", "gone") or not (request.form.get("card_id") or "").isdigit():
                    abort(400)
                try:
                    name = check.answer(db, month=month, card_id=int(request.form["card_id"]), works_here=choice == "works",
                                        account_id=account.id, today=check.local(now).date().isoformat())
                    db.commit()
                except ValueError as exc:
                    db.rollback()
                    flash(str(exc), "error")
                else:
                    flash(check._t(f"{name} stays.", f"{name} resta.") if choice == "works" else
                          check._t(f"{name} is marked as no longer working here.", f"{name} è segnato come non più al lavoro qui."), "info")
                return redirect(url_for("monthly_staff_check"))
            return render_template("monthly_staff_check.html", people=check.no_shift(db, month),
                                   month=check.month_name(month), t=check._t)
