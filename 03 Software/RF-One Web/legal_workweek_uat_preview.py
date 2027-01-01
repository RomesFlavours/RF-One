"""One-click, time-limited Legal Entity / Workweek acceptance-test access.

Staging only; deliberately not an admin RF-One session. The opaque invitation
confers only the narrowly scoped UAT routes below. Normal app routes remain
protected by their existing account authorization.

No production setting can activate this feature.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from datetime import datetime

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import select

from rfone_data_store import legal_entity_service, legal_entity_registry as reg, models as m
from rfone_data_store.payroll_calculation import workweek as workweek_service
from rfone_data_store.tips.distribution_engine import business_date_window_utc
from workweek_settings_routes import workweek_rows_for_legal_entity



def dossier(db, entity_id):
    """Only actual Restaurant -> Location relationships belonging to this entity."""
    restaurants = list(db.scalars(select(m.Restaurant)
        .where(m.Restaurant.legal_entity_id == entity_id)
        .order_by(m.Restaurant.name, m.Restaurant.id)))
    linked = db.execute(
        select(m.Restaurant, m.Location)
        .select_from(m.Restaurant)
        .join(m.RestaurantLocation, m.RestaurantLocation.restaurant_id == m.Restaurant.id)
        .join(m.Location, m.Location.id == m.RestaurantLocation.location_id)
        .where(m.Restaurant.legal_entity_id == entity_id,
               m.RestaurantLocation.valid_to.is_(None))
        .order_by(m.Restaurant.name, m.Location.name)
    ).all()
    known = set()
    sites = []
    for restaurant, location in linked:
        if location.id in known:
            continue
        known.add(location.id)
        sites.append({"restaurant":restaurant, "location":location,
                      "profile":reg.location_profile(db, location.id),
                      "hours":reg.hours_by_location(db, location.id)})
    other = list(db.scalars(
        select(m.Restaurant).where(m.Restaurant.legal_entity_id.is_(None))
        .order_by(m.Restaurant.name, m.Restaurant.id)))
    return {
        "company_profile": reg.company_profile(db, entity_id),
        "site_profiles": sites,
        "compliance_records": reg.records_for_entity(db, entity_id),
        "unlinked_restaurants":other,
        "weekdays":reg.WEEKDAYS,
        "workweek_rows":workweek_rows_for_legal_entity(db, entity_id),
        "weekday_names":workweek_service.WEEKDAY_NAMES,
    }


def location_belongs_to(db, entity_id, location_id):
    return db.scalar(
        select(m.RestaurantLocation.id)
        .join(m.Restaurant, m.Restaurant.id == m.RestaurantLocation.restaurant_id)
        .where(m.Restaurant.legal_entity_id == entity_id,
               m.RestaurantLocation.location_id == location_id,
               m.RestaurantLocation.valid_to.is_(None)).limit(1)
    ) is not None


def register(app, *, SessionFactory, require_csrf):
    def enabled():
        env = os.environ
        return (
            env.get("RFONE_STAGING_WORLD_MODE") == "1"
            and env.get("RFONE_STAGING_MODE") == "management"
            and "staging" in env.get("RFONE_STAGING_DB_HOST", "").lower()
            and env.get("RFONE_LEGAL_WORKWEEK_PREVIEW") == "1"
            and bool(env.get("RFONE_LEGAL_WORKWEEK_PREVIEW_HASH"))
        )

    def expires():
        return int(os.environ.get("RFONE_LEGAL_WORKWEEK_PREVIEW_EXPIRES", "0"))

    def authorized():
        if not enabled():
            abort(404)
        if time.time() > expires() or not session.get("rfone_legal_workweek_uat"):
            abort(403)
        if time.time() > float(session.get("rfone_legal_workweek_uat_expires", 0)):
            session.pop("rfone_legal_workweek_uat", None)
            abort(403)

    def no_cache(content, status=200):
        return content, status, {
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        }

    @app.get("/uat/legal-entities/invite")
    def legal_workweek_uat_invite():
        if not enabled():
            abort(404)
        if time.time() > expires():
            abort(410)
        return no_cache(render_template("legal_workweek_uat_invite.html"))

    @app.post("/uat/legal-entities/invite")
    def legal_workweek_uat_accept():
        if not enabled():
            abort(404)
        if time.time() > expires():
            abort(410)
        supplied = (request.get_json(silent=True) or {}).get("token")
        expected = os.environ.get("RFONE_LEGAL_WORKWEEK_PREVIEW_HASH", "")
        if not isinstance(supplied, str) or len(supplied) > 180:
            abort(403)
        if not hmac.compare_digest(hashlib.sha256(supplied.encode()).hexdigest(), expected):
            abort(403)
        # Deliberately set no RF-One account_id, admin flag, or other login.
        session["rfone_legal_workweek_uat"] = True
        session["rfone_legal_workweek_uat_expires"] = min(time.time() + 3600, expires())
        return no_cache(jsonify(ok=True))

    @app.get("/uat/legal-entities")
    def legal_workweek_preview_index():
        authorized()
        with SessionFactory() as db:
            entities = legal_entity_service.list_legal_entities(db)
            return no_cache(render_template(
                "admin_legal_entities.html", entities=entities, preview=True))

    @app.route("/uat/legal-entities/<int:entity_id>/edit", methods=["GET", "POST"])
    def legal_workweek_preview_edit(entity_id):
        authorized()
        with SessionFactory() as db:
            entity = legal_entity_service.get_legal_entity(db, entity_id)
            if entity is None:
                abort(404)
            if request.method == "POST":
                require_csrf()
                try:
                    legal_entity_service.update_legal_entity(
                        db, entity,
                        legal_name=request.form.get("legal_name", "").strip(),
                        status=request.form.get("status") or "ACTIVE",
                    )
                    db.commit()
                except ValueError as err:
                    db.rollback()
                    flash(str(err), "error")
                    html = render_template(
                        "admin_legal_entity_form.html", mode="edit", entity=entity,
                        **dossier(db, entity_id), preview=True)
                    return no_cache(html, 400)
                flash("Legal Entity updated in staging.", "info")
                return redirect(url_for("legal_workweek_preview_edit", entity_id=entity_id))
            return no_cache(render_template(
                "admin_legal_entity_form.html", mode="edit", entity=entity,
                **dossier(db, entity_id), preview=True))

    @app.post("/uat/legal-entities/<int:entity_id>/workweek/<int:restaurant_id>")
    def legal_workweek_preview_set(entity_id, restaurant_id):
        authorized()
        require_csrf()
        with SessionFactory() as db:
            restaurant = db.get(m.Restaurant, restaurant_id)
            if restaurant is None or restaurant.legal_entity_id != entity_id:
                abort(404)
            target = url_for("legal_workweek_preview_edit", entity_id=entity_id)
            start = request.form.get("start_weekday", type=int)
            date_raw = request.form.get("effective_business_date", "")
            try:
                if start not in range(7):
                    raise ValueError("Choose the Workweek start day.")
                on = datetime.strptime(date_raw, "%Y-%m-%d").date()
                if on.weekday() != start:
                    raise ValueError("The effective Business Date must be the chosen weekday.")
                locations = db.scalars(
                    select(m.Location)
                    .join(m.RestaurantLocation,
                          m.RestaurantLocation.location_id == m.Location.id)
                    .where(m.RestaurantLocation.restaurant_id == restaurant_id,
                           m.RestaurantLocation.valid_to.is_(None))
                ).unique().all()
                if len(locations) != 1 or not locations[0].timezone or locations[0].operating_day_cutoff_time is None:
                    raise ValueError("This Restaurant requires one active Location with timezone and operating-day cutoff.")
                valid_from, _ = business_date_window_utc(locations[0], on, on)
                workweek_service.set_workweek_start(
                    db, restaurant_id=restaurant.id, start_weekday=start,
                    effective_from=valid_from,
                    notes="Configured in isolated RF-One staging/UAT Legal Entity view",
                )
                db.commit()
                flash("Workweek updated in staging.", "info")
            except ValueError as err:
                db.rollback()
                flash(str(err), "error")
            return redirect(target)


    def _entity(db, entity_id):
        entity = legal_entity_service.get_legal_entity(db, entity_id)
        if entity is None:
            abort(404)
        return entity

    def _back(entity_id, section="company"):
        return redirect(url_for("legal_workweek_preview_edit", entity_id=entity_id) + "#" + section)

    @app.post("/uat/legal-entities/<int:entity_id>/company")
    def legal_registry_uat_company(entity_id):
        authorized()
        require_csrf()
        with SessionFactory() as db:
            entity=_entity(db,entity_id)
            try:
                legal_entity_service.update_legal_entity(
                    db, entity, legal_name=request.form.get("legal_name","").strip(),
                    status=request.form.get("status") or "ACTIVE")
                reg.save_company(db, entity_id, request.form)
                db.commit()
                flash("Company information saved in staging.", "info")
            except (ValueError, TypeError) as exc:
                db.rollback()
                flash(str(exc),"error")
        return _back(entity_id)

    @app.post("/uat/legal-entities/<int:entity_id>/locations/<int:location_id>")
    def legal_registry_uat_location(entity_id,location_id):
        authorized()
        require_csrf()
        with SessionFactory() as db:
            _entity(db,entity_id)
            if not location_belongs_to(db,entity_id,location_id):
                abort(404)
            try:
                reg.save_location(db,location_id,request.form)
                db.commit()
                flash("Location and opening hours saved in staging.","info")
            except (ValueError,TypeError) as exc:
                db.rollback()
                flash(str(exc),"error")
        return _back(entity_id,"locations")

    @app.post("/uat/legal-entities/<int:entity_id>/compliance")
    def legal_registry_uat_compliance(entity_id):
        authorized()
        require_csrf()
        with SessionFactory() as db:
            _entity(db,entity_id)
            scope=[row["location"].id for row in dossier(db,entity_id)["site_profiles"]]
            try:
                reg.save_record(db,entity_id,request.form,scope)
                db.commit()
                flash("Compliance record saved in staging.","info")
            except (ValueError,TypeError) as exc:
                db.rollback()
                flash(str(exc),"error")
        section={"LICENSE":"licenses","INSURANCE":"insurance",
                 "CONTRACT":"contracts","DOCUMENT":"documents"}.get(
                     request.form.get("kind"),"licenses")
        return _back(entity_id,section)

    @app.post("/uat/legal-entities/<int:entity_id>/link-restaurant")
    def legal_registry_uat_link_restaurant(entity_id):
        authorized()
        require_csrf()
        with SessionFactory() as db:
            _entity(db,entity_id)
            try:
                rid=request.form.get("restaurant_id",type=int)
                if not rid or request.form.get("confirm_link")!="yes":
                    raise ValueError("Select and confirm the Restaurant relationship.")
                restaurant=db.scalar(select(m.Restaurant).where(m.Restaurant.id==rid).with_for_update())
                if restaurant is None or restaurant.legal_entity_id is not None:
                    raise ValueError("Only a Restaurant without a Legal Entity can be linked here.")
                restaurant.legal_entity_id=entity_id
                db.commit()
                flash("Restaurant linked to Legal Entity in staging.","info")
            except ValueError as exc:
                db.rollback()
                flash(str(exc),"error")
        return _back(entity_id,"locations")
