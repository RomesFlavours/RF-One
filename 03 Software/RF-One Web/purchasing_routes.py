"""RF-One Purchasing Supplier Master pilot, staged under MyRF.

Purchasing owns its independent supplier catalog. Bank can optionally obtain
supplier *evidence* when its own WHO recognition has failed, but Purchasing
never reads, creates, or stores a Bank WHO or WHY.
"""
from __future__ import annotations

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import func, select

from rfone_data_store import models as m
from purchasing_master import (
    PurchasingSupplierMaster as Master,
    PurchasingSupplierAlias as Alias,
    PurchasingSupplierCompany as Company,
    PurchasingSupplierLegacy as Legacy,
    add_master, add_alias, add_company, link_legacy, supplier_candidates,
)


def register_purchasing_routes(app, *, SessionFactory, require_domain_access,
                                load_current_account, require_csrf):
    # Purchasing has its OWN access grant, not BANK access.
    access = require_domain_access("PURCHASING")

    def _admin(db):
        account = load_current_account(db)
        if account is None or not account.is_admin:
            abort(403)
        return account

    @app.get("/purchasing")
    @access
    def purchasing_home():
        with SessionFactory() as db:
            stats = {
                "masters": db.scalar(select(func.count()).select_from(Master)) or 0,
                "aliases": db.scalar(select(func.count()).select_from(Alias)) or 0,
                "companies": db.scalar(select(func.count()).select_from(Company)) or 0,
                "unlinked_legacy": (db.scalar(select(func.count()).select_from(m.Supplier)) or 0)
                    - (db.scalar(select(func.count()).select_from(Legacy)) or 0),
            }
            return render_template("purchasing/home.html", stats=stats)

    @app.get("/purchasing/suppliers")
    @access
    def purchasing_suppliers():
        with SessionFactory() as db:
            masters = db.scalars(select(Master).order_by(Master.canonical_name)).all()
            legacy = db.scalars(select(m.Supplier).where(
                ~m.Supplier.id.in_(select(Legacy.supplier_id))
            ).order_by(m.Supplier.name).limit(100)).all()
            return render_template("purchasing/suppliers.html", suppliers=masters,
                unlinked=legacy, can_write=bool((_a := load_current_account(db)) and _a.is_admin))

    @app.post("/purchasing/suppliers")
    @access
    def purchasing_supplier_create():
        require_csrf()
        with SessionFactory.begin() as db:
            _admin(db)
            try:
                supplier = add_master(db, request.form.get("name", ""),
                                      request.form.get("notes", ""))
                sid = supplier.id
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("purchasing_suppliers"))
        return redirect(url_for("purchasing_supplier_detail", supplier_id=sid))

    @app.get("/purchasing/suppliers/<int:supplier_id>")
    @access
    def purchasing_supplier_detail(supplier_id):
        with SessionFactory() as db:
            supplier = db.get(Master, supplier_id)
            if supplier is None:
                abort(404)
            companies = db.execute(select(Company, m.LegalEntity).join(
                m.LegalEntity, Company.legal_entity_id == m.LegalEntity.id
            ).where(Company.master_id == supplier_id)).all()
            aliases = db.scalars(select(Alias).where(Alias.master_id == supplier_id)).all()
            legacy = db.execute(select(Legacy, m.Supplier).join(
                m.Supplier, Legacy.supplier_id == m.Supplier.id
            ).where(Legacy.master_id == supplier_id)).all()
            legal_entities = db.scalars(select(m.LegalEntity).order_by(m.LegalEntity.legal_name)).all()
            legacy_options = db.scalars(select(m.Supplier).where(
                ~m.Supplier.id.in_(select(Legacy.supplier_id))
            ).order_by(m.Supplier.name).limit(700)).all()
            account = load_current_account(db)
            return render_template("purchasing/supplier_detail.html", supplier=supplier,
                companies=companies, aliases=aliases, legacy=legacy,
                legal_entities=legal_entities,
                legacy_options=legacy_options, can_write=bool(account and account.is_admin))

    @app.post("/purchasing/suppliers/<int:supplier_id>/<action>")
    @access
    def purchasing_supplier_action(supplier_id, action):
        require_csrf()
        if action not in ("alias", "company", "legacy"):
            abort(404)
        with SessionFactory.begin() as db:
            account = _admin(db)
            try:
                if action == "alias":
                    add_alias(db, supplier_id, request.form.get("alias", ""))
                elif action == "company":
                    add_company(db, supplier_id, int(request.form["legal_entity_id"]),
                        request.form.get("customer_number"), request.form.get("terms"))
                elif action == "legacy":
                    link_legacy(db, supplier_id, int(request.form["legacy_supplier_id"]))
            except (ValueError, KeyError) as exc:
                flash(str(exc), "error")
        return redirect(url_for("purchasing_supplier_detail", supplier_id=supplier_id))

    @app.get("/purchasing/supplier-lookup")
    @access
    def purchasing_supplier_lookup():
        q=(request.args.get("q") or "").strip()[:255]
        with SessionFactory() as db:
            result=supplier_candidates(db, q) if q else None
            return render_template("purchasing/who_lookup.html", query=q, result=result)

    @app.get("/purchasing/api/supplier-candidates")
    @access
    def purchasing_supplier_candidates_api():
        # Product-neutral evidence API. Access restricted to PURCHASING users.
        # For separate Bank deployment use an authorized service connector;
        # absence of Purchasing means Bank must not call this endpoint.
        q=(request.args.get("q") or "").strip()[:255]
        with SessionFactory() as db:
            return jsonify(supplier_candidates(db, q))

    @app.get("/purchasing/legacy-invoices")
    @access
    def purchasing_invoices():
        with SessionFactory() as db:
            invoices=db.execute(
                select(m.PurchaseDocument, m.Supplier.name)
                .join(m.Supplier, m.PurchaseDocument.supplier_id == m.Supplier.id)
                .order_by(m.PurchaseDocument.id.desc()).limit(100)
            ).all()
            return render_template("purchasing/invoices.html", invoices=invoices)
