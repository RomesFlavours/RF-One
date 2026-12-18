"""Registry -> Clover, one site at a time (HIRE_FLOW_001, Product Owner 2026-12-03).

/admin/roles/clover-sync shows, for the chosen site, what the sync would do (read-only): Clover role names to
rename or create, the people whose Clover roles change with the roles that would be removed and added, and the
links to verify. «Apply to Clover» runs it for that site only. Administrators only.
Local installations show Italian (RFONE_UI_LANGUAGE=it), shared ones English.
"""
import os

from flask import current_app, flash, redirect, render_template, request, url_for

from rfone_data_store import hire_flow as hf, clover_role_sync as sync
from rfone_data_store.technical.connectors.clover import employee_writer as clover


def tr(en, it):
    return it if os.environ.get("RFONE_UI_LANGUAGE") == "it" else en


def sync_person_after_save(db, card_id, companies, actor_id):
    it = os.environ.get('RFONE_UI_LANGUAGE') == 'it'
    try:
        results = sync.sync_saved_person(db, card_id, companies, actor_id=actor_id)
        db.commit()
    except Exception:
        db.rollback()
        current_app.logger.exception("Registry card %s saved, Clover sync incomplete", card_id)
        flash("Registry salvato; sincronizzazione Clover non completata. Salva di nuovo per riprovare."
              if it else "Registry saved; Clover synchronization incomplete. Save again to retry.", 'error')
        return
    for result in results:
        site, state = result['site'], result['state']
        delta = ""
        if all(key in result for key in ("added", "removed", "preserved")) and state != "MISSING_ROLE":
            labels = ("Ruoli aggiunti", "Rimossi", "Preservati") if it else ("Roles added", "Removed", "Preserved")
            delta = " " + " · ".join(f"{label}: {', '.join(result[key]) or '—'}"
                                    for label, key in zip(labels, ("added", "removed", "preserved"))) + "."
        if state in ('CREATED', 'LINKED', 'DONE', 'UNCHANGED'):
            flash((f"Registry salvato · {site}: Clover allineato."
                   if it else f"Registry saved · {site}: Clover up to date.") + delta, 'info')
        elif state == 'KEPT':
            # A 2026-12-17 rule keeps the current Clover role (protected, Clover-only, Training): not an error.
            flash((f"Registry salvato · {site}: Clover allineato secondo le regole ({result.get('reason')})."
                   if it else f"Registry saved · {site}: Clover up to date under the rules ({result.get('reason')}).") + delta, 'info')
        else:
            reason = result.get('reason') or state
            flash((f"Registry salvato · {site}: Clover non allineato ({reason})."
                   if it else f"Registry saved · {site}: Clover not synchronized ({reason}).") + delta, 'error')


def register_clover_sync_routes(app, *, SessionFactory, require_admin, require_csrf):
    @app.route("/admin/roles/clover-sync", methods=["GET", "POST"])
    @require_admin
    def registry_clover_sync():
        with SessionFactory() as db:
            sites = hf.sites(db)
            chosen = request.values.get("site", type=int) or (sites[0].restaurant_id if sites else None)
            the_site = hf.site(db, chosen) if chosen else None
            report, error, applied = None, None, False
            if the_site is not None:
                try:
                    writer = clover.get_writer(the_site.merchant_id) if the_site.merchant_id else None
                    if writer is None:
                        raise clover.WriterNotAvailable(tr("This site has no Clover merchant.", "Questa sede non ha un merchant Clover."))
                    if request.method == "POST":
                        require_csrf()
                        report = sync.site_report(db, the_site, writer, apply=True)
                        db.commit(); applied = True
                        flash(tr("Clover updated for this site. Outcomes below.", "Clover aggiornato per questa sede. Esiti qui sotto."),
                              "error" if report.errors else "info")
                    else:
                        report = sync.site_report(db, the_site, writer, apply=False)
                except clover.WriterNotAvailable as exc:
                    error = str(exc)
            return render_template("registry_clover_sync.html", sites=sites, site=the_site, report=report, error=error,
                                   applied=applied, tr=tr, mode=clover.enabled_mode(), help_section="registry_clover_sync")
