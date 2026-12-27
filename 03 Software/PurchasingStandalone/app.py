"""RF-One Purchasing V1 — fully standalone Flask application.

No MyRF, Bank, Registry, PurchaseOrder or shared database imports.
Staging storage: dedicated DynamoDB and private S3; OpenAI reader responds
asynchronously via the same bucket. All confirmations are operator-signed.
"""
from __future__ import annotations
import hmac
import io
import json
import mimetypes
import os
import re
import secrets
import uuid
from email import policy
from email.parser import BytesParser
from functools import wraps
from pathlib import Path
from flask import (Flask, abort, flash, redirect, render_template, request,
                   Response, session, url_for)
from botocore.exceptions import ClientError
from PIL import Image
from domain import (HEADER_KEYS, HEADER_NAMES, arithmetic, confidence,
                    validate_review, expected_physical_lines, validate_receiving)
from store import Store

FILES = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}
MAX_FILE = 12 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024


def init_app(store=None, testing=False):
    app = Flask(__name__)
    secret = os.environ.get("PURCHASING_SESSION_SECRET", "")
    if len(secret) < 32 and not testing:
        raise RuntimeError("Dedicated Purchasing session secret is missing")
    app.secret_key = secret or "test-secret-standalone-not-for-production-2026"
    app.config.update(MAX_CONTENT_LENGTH=MAX_TOTAL, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SECURE=not testing, SESSION_COOKIE_SAMESITE="Lax")
    db = store or Store()
    app.extensions["purchasing_store"] = db

    def csrf_token():
        if "csrf" not in session: session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def check_csrf():
        candidate = request.form.get("csrf", "")
        if not candidate or not hmac.compare_digest(candidate, session.get("csrf", "")):
            abort(400, "Missing or invalid CSRF token")

    def secure(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if session.get("auth") != "owner":
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)
        return wrapped

    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["header_keys"] = HEADER_KEYS

    @app.after_request
    def security_headers(response):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return response

    @app.get("/health")
    def health(): return Response("purchasing standalone ready", mimetype="text/plain")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            check_csrf()
            configuration = os.environ.get("PURCHASING_LOGIN_CREDENTIALS", "")
            try: creds = json.loads(configuration)
            except Exception: raise RuntimeError("Stage login credential secret unavailable")
            if hmac.compare_digest(request.form.get("username", ""), creds.get("username", "")) and hmac.compare_digest(request.form.get("password", ""), creds.get("password", "")):
                session.clear()
                session["auth"] = "owner"
                session["actor"] = creds.get("username", "owner")
                session["csrf"] = secrets.token_urlsafe(32)
                return redirect(url_for("home"))
            flash("Invalid credentials", "error")
            return render_template("login.html"), 401
        return render_template("login.html")

    @app.post("/logout")
    @secure
    def logout():
        check_csrf();session.clear();return redirect(url_for("login"))

    @app.get("/")
    @secure
    def home():
        suppliers = db.suppliers(); invoices = db.invoices()
        from purchase_orders import PORepository
        purchase_orders=PORepository(db).all()
        return render_template("home.html", n_suppliers=len(suppliers), n_invoices=len(invoices),
            n_purchase_orders=len(purchase_orders),
            n_po_draft=sum(x.get("status")=="DRAFT" for x in purchase_orders),
            n_unreviewed=sum(x.get("status") == "ACQUIRED" for x in invoices),
            n_verified=sum(x.get("status") == "VERIFIED" for x in invoices),
            n_received=sum(bool(x.get("last_received_at")) for x in purchase_orders),
            n_alerts=sum(bool(x.get("alert_open")) for x in purchase_orders),
            n_inventory=len(app.extensions["inventory_repo"].products()))

    @app.get("/suppliers")
    @secure
    def suppliers():
        return render_template("suppliers.html", suppliers=db.suppliers(), companies=db.companies(), locations=db.locations())

    @app.post("/suppliers")
    @secure
    def new_supplier():
        check_csrf()
        try:
            vendor=db.create_supplier(request.form.get("name"),session["actor"],request.form.get("notes", ""))
            flash("Supplier created", "success")
            return redirect(url_for("supplier", identifier=vendor["id"]))
        except ValueError as e:
            flash(str(e),"error");return redirect(url_for("suppliers"))

    @app.get("/suppliers/<identifier>")
    @secure
    def supplier(identifier):
        vendor=db.supplier(identifier)
        if not vendor:abort(404)
        return render_template("supplier.html", vendor=vendor, companies=db.companies(), associated=db.supplier_companies(identifier))

    @app.post("/suppliers/<identifier>/delivery")
    @secure
    def supplier_delivery(identifier):
        check_csrf()
        try:
            db.set_supplier_delivery(identifier,request.form.get("delivery_days",""),
                                     request.form.get("delivery_hours",""),session["actor"])
            flash("Supplier delivery schedule saved","success")
        except ValueError as e:
            flash(str(e),"error")
        return redirect(url_for("supplier",identifier=identifier))

    @app.post("/suppliers/<identifier>/alias")
    @secure
    def supplier_alias(identifier):
        check_csrf()
        try: db.add_alias(identifier,request.form.get("alias"),session["actor"]);flash("Alias saved","success")
        except ValueError as e:flash(str(e),"error")
        return redirect(url_for("supplier",identifier=identifier))

    @app.post("/suppliers/<identifier>/companies")
    @secure
    def supplier_company(identifier):
        check_csrf()
        try: db.link_supplier_company(identifier,request.form.get("company_id"),session["actor"]);flash("Company associated","success")
        except ValueError as e:flash(str(e),"error")
        return redirect(url_for("supplier",identifier=identifier))

    @app.post("/companies")
    @secure
    def create_company():
        check_csrf()
        try: db.create_company(request.form.get("name"),session["actor"]);flash("Company saved","success")
        except ValueError as e:flash(str(e),"error")
        return redirect(url_for("suppliers"))

    @app.post("/locations")
    @secure
    def create_location():
        check_csrf()
        try: db.create_location(request.form.get("name"),request.form.get("company_id"),request.form.get("address"),session["actor"]);flash("Delivery location saved","success")
        except ValueError as e:flash(str(e),"error")
        return redirect(url_for("suppliers"))

    def parse_documents(raw_files):
        pages = []
        for uploaded in raw_files:
            if not uploaded or not uploaded.filename: continue
            name=Path(uploaded.filename.replace("\\", "/")).name
            blob=uploaded.stream.read(MAX_FILE+1)
            if not blob or len(blob)>MAX_FILE:raise ValueError("Empty or oversized page")
            if name.lower().endswith(".eml"):
                msg=BytesParser(policy=policy.default).parsebytes(blob)
                for part in msg.walk():
                    filename=part.get_filename()
                    if filename and Path(filename).suffix.lower() in FILES:
                        pages.append((Path(filename).name,part.get_payload(decode=True) or b""))
            elif Path(name).suffix.lower() in FILES:
                pages.append((name,blob))
            else:raise ValueError("Only PDF, supported images or saved email (.eml) files")
        if not 1<=len(pages)<=12 or sum(len(x) for _,x in pages)>MAX_TOTAL:
            raise ValueError("Choose 1–12 pages of one invoice; maximum 16 MB total")
        for name, blob in pages:
            if Path(name).suffix.lower()==".pdf":
                if not blob.startswith(b"%PDF-"):raise ValueError("Invalid PDF")
            else:
                try:
                    with Image.open(io.BytesIO(blob)) as image: image.verify()
                except Exception:raise ValueError("Invalid image page") from None
        return pages

    @app.get("/invoices")
    @secure
    def invoices():
        return render_template("invoices.html", invoices=db.invoices())

    @app.post("/invoices/upload")
    @secure
    def upload():
        check_csrf()
        channel=request.form.get("channel","SCANNER")
        if channel not in ("SCANNER", "EMAIL", "PHOTO"):abort(400)
        try:
            pages=parse_documents(request.files.getlist("files"))
            invoice,created=db.create_invoice(pages,session["actor"],channel)
            flash("Invoice queued for OpenAI" if created else "Identical document already acquired", "success")
            return redirect(url_for("review",identifier=invoice["id"]))
        except (ValueError,ClientError) as e:
            flash(str(e)[:350],"error");return redirect(url_for("invoices"))

    def get_extract(identifier,inv):
        result=db.ai_result(identifier)
        if not result: return None,None
        if result.get("status")!="AI_READY": return result,None
        return result,result.get("extraction") or {}

    @app.get("/invoices/<identifier>")
    @secure
    def review(identifier):
        inv=db.invoice(identifier)
        if not inv:abort(404)
        result, extraction=get_extract(identifier,inv)
        conf=confidence(extraction) if extraction else None
        fields=[]
        if extraction:
            h=extraction.get("header") or {}
            source_fields=extraction.get("fields") or []
            for k,label in HEADER_KEYS:
                found=next(((i,x) for i,x in enumerate(source_fields) if x.get("key")==k),None)
                fields.append({"key":k,"label":label,"value":h.get(k) or "", "score":conf["fields"].get(k,0),
                               "index":found[0] if found else None,"source":found[1] if found else None})
        return render_template("review.html", invoice=inv, result=result, extraction=extraction,
            confidence=conf, fields=fields, suppliers=db.suppliers(), companies=db.companies(),
            locations=db.locations(), receipt=db.receipt(identifier), events=db.events(identifier),
            physical_lines=expected_physical_lines(inv.get("confirmed") or {}) if inv.get("status")=="VERIFIED" else [])

    @app.post("/invoices/<identifier>/retry")
    @secure
    def retry(identifier):
        check_csrf()
        inv=db.invoice(identifier)
        if not inv:abort(404)
        if inv.get("status")!="ACQUIRED":abort(409)
        result=db.ai_result(identifier)
        if result and result.get("status")=="AI_READY":
            flash("This document has already been read; review it instead", "error")
        else:
            db.publish_manifest(inv)
            flash("OpenAI reading requeued", "success")
        return redirect(url_for("review",identifier=identifier))

    @app.get("/invoices/<identifier>/asset/<kind>/<int:index>")
    @secure
    def image_asset(identifier,kind,index):
        inv=db.invoice(identifier)
        if not inv or kind not in ("page", "field", "line", "original") or index<0 or index>60:abort(404)
        if kind=="original":
            if index>=len(inv.get("files", [])):abort(404)
            key=inv["files"][index]["key"]
            mime=mimetypes.guess_type(key)[0] or "application/octet-stream"
        else:
            result,extraction=get_extract(identifier,inv)
            if not extraction:abort(404)
            prefix=f"purchasing-results/private/{identifier}/"
            if kind=="page":
                if index<1 or index>result.get("page_count",0):abort(404)
                key=f"{prefix}pages/{index:02d}.jpg"
            else:
                src=(extraction.get("fields") if kind=="field" else extraction.get("lines")) or []
                if index>=len(src):abort(404)
                key=src[index].get("snippet_key")
                if not key or not key.startswith(prefix+"snippets/"):abort(404)
            mime="image/jpeg"
        if not key.startswith((f"purchasing-results/private/{identifier}/",f"purchasing-inbox/private/{identifier}/originals/")):
            abort(404)
        return Response(db.asset(key),mimetype=mime,
                        headers={"Cache-Control":"private,no-store","Content-Disposition":"inline"})

    @app.post("/invoices/<identifier>/confirm")
    @secure
    def confirm(identifier):
        check_csrf()
        inv=db.invoice(identifier)
        if not inv:abort(404)
        if inv.get("status")!="ACQUIRED":abort(409)
        result,extract=get_extract(identifier,inv)
        if not extract:abort(409,"AI extraction is not ready")
        for k in HEADER_NAMES:
            if request.form.get(f"check_{k}") != "yes":
                flash(f"Visually check the field {k}","error")
                return redirect(url_for("review",identifier=identifier))
        original_lines=extract.get("lines") or []
        for i in range(len(original_lines)):
            if request.form.get(f"check_line_{i}") != "yes":
                flash(f"Visually check invoice line {i+1}","error")
                return redirect(url_for("review",identifier=identifier))
        header={k:request.form.get(f"header_{k}","") for k in HEADER_NAMES}
        lines=[{k:request.form.get(f"line_{k}_{i}","") for k in
                   ("description","quantity","unit","unit_price","amount","item_code","pack_size")}
               for i in range(len(original_lines))]
        try:
            state,reviewed=validate_review(extract,header,lines,
                supplier_id=request.form.get("supplier_id"),company_id=request.form.get("company_id"),
                location_id=request.form.get("location_id"),
                incomplete_note=request.form.get("incomplete_note", ""),
                exception_note=request.form.get("exception_note", ""))
            signed_invoice=db.verify(identifier,state,reviewed,session["actor"])
            if state=="VERIFIED":
                from supplier_invoice_catalog import SupplierInvoiceCatalog
                try:
                    projected=SupplierInvoiceCatalog(db).ingest_verified(signed_invoice)
                    flash(f"Verified invoice: {projected['indexed_products']} commercial product lines indexed. Match new products to Kitchen COMPONENTS in Supplier Products.", "success")
                except Exception:
                    app.logger.exception("Signed invoice %s: Supplier Products projection pending",identifier)
                    flash("Invoice VERIFIED; commercial product indexing needs a retry under Supplier Products. No Inventory impact.", "error")
            else:
                flash(f"Reading signed: {state}; incomplete/exception invoices do not update product prices.", "success")
        except ValueError as e:flash(str(e),"error")
        return redirect(url_for("review",identifier=identifier))

    @app.post("/invoices/<identifier>/receive")
    @secure
    def retired_invoice_receiving(identifier):
        # Legacy endpoint intentionally retired: supplier invoices arrive later,
        # and must NEVER be a source of physical Inventory movements.
        abort(410, "Invoice-based Receiving has been retired. Receive against the Purchase Order.")

    # Independent Purchase Orders V1: no Bank/MyRF coupling.
    from purchase_order_routes import register_purchase_order_routes
    register_purchase_order_routes(app, db, secure, check_csrf)
    from po_receiving_routes import register_receiving_routes
    register_receiving_routes(app, db, secure, check_csrf, testing=testing)
    from purchase_planning_routes import register_planning_routes
    register_planning_routes(app, db, secure, check_csrf)
    from supplier_products_routes import register_supplier_product_routes
    register_supplier_product_routes(app, db, secure, check_csrf)
    return app

app = init_app() if os.environ.get("PURCHASING_TABLE") and os.environ.get("PURCHASING_BUCKET") else None
