"""Legal Entity dossier — production routes.

This module installs on the existing RF-One Web application. Every route is
admin-only with the existing RF-One session and CSRF controls. No UAT token,
staging bypass or extra credentials are accepted.
"""
from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select

from rfone_data_store import legal_entity_service, legal_entity_registry as reg, models as m
from rfone_data_store.payroll_calculation import workweek as workweek_service
from workweek_settings_routes import workweek_rows_for_legal_entity


def dossier(db, entity_id):
    """Dossier for one Legal Entity using explicit operational relationships."""
    links = db.execute(
        select(m.Restaurant, m.Location)
        .select_from(m.Restaurant)
        .join(m.RestaurantLocation, m.RestaurantLocation.restaurant_id == m.Restaurant.id)
        .join(m.Location, m.Location.id == m.RestaurantLocation.location_id)
        .where(m.Restaurant.legal_entity_id == entity_id,
               m.RestaurantLocation.valid_to.is_(None))
        .order_by(m.Restaurant.name, m.Location.name)
    ).all()
    seen = set()
    sites = []
    for restaurant, location in links:
        if location.id in seen:
            continue
        seen.add(location.id)
        sites.append({
            "restaurant": restaurant, "location": location,
            "profile": reg.location_profile(db, location.id),
            "hours": reg.hours_by_location(db, location.id),
        })
    return {
        "company_profile": reg.company_profile(db, entity_id),
        "site_profiles": sites,
        "compliance_records": reg.records_for_entity(db, entity_id),
        "unlinked_restaurants": list(db.scalars(
            select(m.Restaurant).where(m.Restaurant.legal_entity_id.is_(None))
            .order_by(m.Restaurant.name, m.Restaurant.id))),
        "weekdays": reg.WEEKDAYS,
        "workweek_rows": workweek_rows_for_legal_entity(db, entity_id),
        "weekday_names": workweek_service.WEEKDAY_NAMES,
    }


def _location_belongs_to(db, entity_id, location_id):
    return db.scalar(
        select(m.RestaurantLocation.id)
        .join(m.Restaurant, m.Restaurant.id == m.RestaurantLocation.restaurant_id)
        .where(
            m.Restaurant.legal_entity_id == entity_id,
            m.RestaurantLocation.location_id == location_id,
            m.RestaurantLocation.valid_to.is_(None)
        ).limit(1)
    ) is not None


def activate_legal_entity_dossier(app, *, SessionFactory, require_admin, require_csrf):
    """Attach to the existing app once. This preserves unrelated deployed routes."""
    if app.config.get("RFONE_LEGAL_ENTITY_DOSSIER_INSTALLED"):
        return
    app.config["RFONE_LEGAL_ENTITY_DOSSIER_INSTALLED"] = True

    def redirect_to(entity_id, anchor="company"):
        return redirect(url_for("admin_legal_entity_edit", entity_id=entity_id) + "#" + anchor)

    def find(db, entity_id):
        obj = legal_entity_service.get_legal_entity(db, entity_id)
        if obj is None:
            abort(404)
        return obj

    @require_admin
    def admin_legal_entity_edit_dossier(entity_id):
        with SessionFactory() as db:
            entity = find(db, entity_id)
            if request.method == "POST":
                require_csrf()
                try:
                    legal_entity_service.update_legal_entity(
                        db, entity,
                        legal_name=request.form.get("legal_name", "").strip(),
                        status=request.form.get("status") or "ACTIVE")
                    reg.save_company(db, entity_id, request.form)
                    db.commit()
                    flash("Legal Entity and Company information updated.", "info")
                except (ValueError, TypeError) as err:
                    db.rollback()
                    flash(str(err), "error")
                return redirect_to(entity_id)
            details = dossier(db, entity_id)
        return render_template(
            "admin_legal_entity_form.html", mode="edit", entity=entity,
            **details, preview=False,
        )

    # Retain the original URL rule and endpoint. No route-shadowing, redirects
    # or duplicate Flask URL rules. Only replace the view callable itself.
    if "admin_legal_entity_edit" not in app.view_functions:
        raise RuntimeError("Missing original Legal Entity edit route")
    app.view_functions["admin_legal_entity_edit"] = admin_legal_entity_edit_dossier

    @app.post("/admin/legal-entities/<int:entity_id>/locations/<int:location_id>", endpoint="admin_legal_entity_location")
    @require_admin
    def legal_entity_location(entity_id, location_id):
        require_csrf()
        with SessionFactory() as db:
            find(db, entity_id)
            if not _location_belongs_to(db, entity_id, location_id):
                abort(404)
            try:
                reg.save_location(db, location_id, request.form)
                db.commit()
                flash("Location and weekly opening hours saved.", "info")
            except (ValueError, TypeError) as err:
                db.rollback()
                flash(str(err), "error")
        return redirect_to(entity_id, "locations")

    @app.post("/admin/legal-entities/<int:entity_id>/compliance", endpoint="admin_legal_entity_compliance")
    @require_admin
    def legal_entity_compliance(entity_id):
        require_csrf()
        with SessionFactory() as db:
            find(db, entity_id)
            allowed = [entry["location"].id for entry in dossier(db, entity_id)["site_profiles"]]
            try:
                reg.save_record(db, entity_id, request.form, allowed)
                db.commit()
                flash("License, insurance or document record saved.", "info")
            except (ValueError, TypeError) as err:
                db.rollback()
                flash(str(err), "error")
        anchor = {
            "LICENSE": "licenses", "INSURANCE": "insurance",
            "CONTRACT": "contracts", "DOCUMENT": "documents",
        }.get(request.form.get("kind"), "licenses")
        return redirect_to(entity_id, anchor)

    @app.post("/admin/legal-entities/<int:entity_id>/link-restaurant", endpoint="admin_legal_entity_link_restaurant")
    @require_admin
    def legal_entity_link_restaurant(entity_id):
        require_csrf()
        with SessionFactory() as db:
            find(db, entity_id)
            try:
                restaurant_id = request.form.get("restaurant_id", type=int)
                if not restaurant_id or request.form.get("confirm_link") != "yes":
                    raise ValueError("Select and confirm the Restaurant relationship.")
                restaurant = db.scalar(select(m.Restaurant)
                                       .where(m.Restaurant.id == restaurant_id)
                                       .with_for_update())
                if restaurant is None or restaurant.legal_entity_id is not None:
                    raise ValueError("Only an unassigned Restaurant can be linked here.")
                restaurant.legal_entity_id = entity_id
                db.commit()
                flash("Restaurant linked to Legal Entity.", "info")
            except ValueError as err:
                db.rollback()
                flash(str(err), "error")
        return redirect_to(entity_id, "locations")
