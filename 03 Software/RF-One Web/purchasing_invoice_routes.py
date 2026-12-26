"""MyRF Purchasing V1: protected invoice intake, source snippets, review, receiving.

No invoice is trusted without a visual operator confirmation. No receiving
quantity is assumed from an invoice. Bank is never called or mutated here.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import uuid
from datetime import datetime, timezone

import boto3
from flask import abort, flash, redirect, render_template, request, Response, url_for
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from rfone_data_store import models as m
from rfone_data_store.purchasing import repository as purchased
from purchasing_invoice_store import (
    PurchasingInvoice as Invoice, PurchasingPhysicalReceipt as Receipt,
    source_fingerprint, commercial_key, review_confidence, normalize_confirmed,
    receiving_confirmation, amount_minor, dec_quantity, utcnow, commercial_totals_check,
)
from purchasing_master import PurchasingSupplierMaster as Master, link_legacy
from purchasing_receiving_migrate import ensure_invoice_first_receiving
from purchasing_schema import ensure_purchasing_invoice_schema

BUCKET_ENV="PURCHASING_STAGE_INDEX_BUCKET"
INBOX="purchasing-inbox/private/"
OUTPUT="purchasing-results/private/"
MAX_TOTAL=15*1024*1024
MAX_FILES=12
FILE_TYPES={".pdf",".jpg",".jpeg",".png",".webp",".tiff",".tif"}


def _s3():
    return boto3.client("s3",region_name="us-east-1")


def _bucket():
    if os.environ.get("RFONE_STAGING_WORLD_MODE")!="1":
        raise RuntimeError("Invoice intake is staging-only.")
    bucket=(os.environ.get(BUCKET_ENV) or "").strip()
    if not bucket.startswith("rfone-staging-"):
        raise RuntimeError("Private staging S3 bucket not configured.")
    return bucket


def _get_json(key:str):
    try:
        data=_s3().get_object(Bucket=_bucket(),Key=key)["Body"].read(4*1024*1024+1)
        if len(data)>4*1024*1024:raise ValueError("Invoice AI result exceeds limit.")
        return json.loads(data)
    except Exception as e:
        code=getattr(e,"response",{}).get("Error",{}).get("Code")
        if code in ("404","NoSuchKey","NotFound"):return None
        raise


def _put(key,data,mime):
    _s3().put_object(Bucket=_bucket(),Key=key,Body=data,
                     ContentType=mime,ServerSideEncryption="AES256",
                     CacheControl="no-store")


def _load_result(db,inv):
    """Idempotently hydrate the DB from independent async OpenAI result."""
    if inv.reading_status not in ("QUEUED","AI_FAILED"):
        return
    key=f"{OUTPUT}{inv.id}/result.json"
    blob=_get_json(key)
    if not blob:
        return
    if blob.get("status")=="AI_READY":
        extraction=blob.get("extraction")
        if not isinstance(extraction,dict):
            inv.reading_status="AI_FAILED"; inv.error_message="Malformed AI extraction."
            return
        inv.ai_result_s3_key=key
        inv.extraction_json=json.dumps(extraction,ensure_ascii=False)
        conf=review_confidence(extraction)
        inv.review_issues_json=json.dumps(conf,ensure_ascii=False)
        inv.reading_status="AI_READY"
        inv.error_message=None
    elif blob.get("status")=="AI_FAILED":
        inv.reading_status="AI_FAILED"
        inv.error_message=str(blob.get("error") or "AI extraction failed.")[:500]


def _invoice_context(db,inv):
    extracted=json.loads(inv.extraction_json) if inv.extraction_json else {}
    corrected=json.loads(inv.corrected_json) if inv.corrected_json else {}
    confidence=json.loads(inv.review_issues_json) if inv.review_issues_json else {}
    suppliers=db.scalars(select(Master).where(Master.status=="ACTIVE").order_by(Master.canonical_name)).all()
    companies=db.scalars(select(m.LegalEntity).where(m.LegalEntity.status=="ACTIVE").order_by(m.LegalEntity.legal_name)).all()
    restaurants=db.scalars(select(m.Restaurant).order_by(m.Restaurant.name)).all()
    receipt=db.scalar(select(Receipt).where(Receipt.invoice_id==inv.id))
    return dict(invoice=inv,extraction=extracted,corrected=corrected,
                confidence=confidence,suppliers=suppliers,companies=companies,
                restaurants=restaurants,receipt=receipt,
                physical_lines=[line for line in corrected.get('lines',[]) if line.get('kind')=='PRODUCT' and dec_quantity(line.get('quantity'))!=0])


def _extract_attachments(file_list):
    """EML accepted for controlled replay; normal email polling runs in worker."""
    import email
    from email import policy
    attachments=[]
    for uploaded in file_list:
        raw=uploaded.read(MAX_TOTAL+1)
        if not raw or len(raw)>MAX_TOTAL:
            raise ValueError("Empty or oversized invoice attachment.")
        name=(uploaded.filename or "").rsplit("/",1)[-1].rsplit("\\",1)[-1]
        if name.lower().endswith(".eml"):
            message=email.message_from_bytes(raw,policy=policy.default)
            parts=[p for p in message.walk() if p.get_filename()]
            for part in parts:
                fname=part.get_filename() or "attachment"
                suffix=os.path.splitext(fname.lower())[1]
                if suffix in FILE_TYPES:
                    attachments.append((fname,part.get_payload(decode=True) or b""))
        else:
            suffix=os.path.splitext(name.lower())[1]
            if suffix not in FILE_TYPES:
                raise ValueError("Only PDF/photo documents or .eml email files are allowed.")
            attachments.append((name,raw))
    if not 1<=len(attachments)<=MAX_FILES:
        raise ValueError("One invoice must contain between 1 and 12 document files/pages.")
    if sum(len(data) for _,data in attachments)>MAX_TOTAL:
        raise ValueError("Combined invoice files exceed the 15 MB limit.")
    return attachments


def _save_upload(db,attachments,channel,account_id):
    blobs=[data for _,data in attachments]
    digest=source_fingerprint(blobs)
    existing=db.scalar(select(Invoice).where(Invoice.source_digest==digest))
    if existing is not None:return existing,False
    inv=Invoice(id=str(uuid.uuid4()),source_digest=digest,source_channel=channel,
                original_filenames=json.dumps([x for x,_ in attachments]),
                source_s3_keys="[]",created_by_account_id=account_id,
                reading_status="QUEUED",receiving_status="NOT_VERIFIED")
    db.add(inv)
    db.flush()
    entries=[]
    try:
        for i,(name,raw) in enumerate(attachments,1):
            ext=os.path.splitext(name.lower())[1]
            key=f"{INBOX}{inv.id}/originals/{i:02d}{ext}"
            _put(key,raw,{"pdf":"application/pdf","jpg":"image/jpeg",
                          "jpeg":"image/jpeg","png":"image/png"}.get(ext.lstrip("."),"application/octet-stream"))
            entries.append({"key":key,"name":name,"sha256":hashlib.sha256(raw).hexdigest()})
        inv.source_s3_keys=json.dumps(entries,ensure_ascii=False)
        manifest={"id":inv.id,"channel":channel,"uploader_account_id":account_id,
                  "files":entries,"created_at":utcnow().isoformat()}
        _put(f"{INBOX}{inv.id}/manifest.json",
             json.dumps(manifest).encode("utf-8"),"application/json")
    except Exception:
        # DB transaction rollback prevents a false completed acquisition.
        raise
    return inv,True


def _match_legacy_supplier(db,master,restaurant_id):
    from rfone_data_store.purchasing.repository import get_or_create_supplier
    old=get_or_create_supplier(db,restaurant_id,master.canonical_name)
    link_legacy(db,master.id,old.id)
    return old


def _publish_purchase(db,inv,confirmed):
    """Use existing immutable Purchased persistence, no duplicate accounting ledger."""
    if inv.purchased_document_id:return inv.purchased_document_id
    entity=db.get(m.LegalEntity,inv.legal_entity_id)
    master=db.get(Master,inv.supplier_master_id)
    restaurant=db.get(m.Restaurant,inv.restaurant_id) if inv.restaurant_id else None
    if not entity or not master or not restaurant or restaurant.legal_entity_id!=entity.id:
        return None
    old=_match_legacy_supplier(db,master,restaurant.id)
    from datetime import datetime
    def parse_date(value):
        if not value:return None
        try:return datetime.strptime(value,"%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:return None
    header=confirmed["header"]
    lines=[]
    for i,line in enumerate(confirmed["lines"],1):
        rawline=line.get("source") or {}
        kind=line.get("kind","PRODUCT")
        lines.append({
            "line_type":"SURCHARGE" if kind in ("TAX","SURCHARGE") else kind,
            "source_line_number":i,
            "raw_description":line["description"],
            "quantity":line.get("quantity"),
            "purchase_unit":line.get("unit"),
            "pack_size":rawline.get("pack_size"),
            "supplier_item_code":rawline.get("item_code"),
            "unit_price_minor":amount_minor(line.get("unit_price")),
            "source_amount_minor":amount_minor(line.get("amount")),
        })
    source_doc=purchased.record_purchase_document(db,old.id,
        {"document_number":header.get("invoice_number"),"document_type":"Invoice",
         "issue_date":parse_date(header.get("invoice_date")),
         "delivery_date":None,"destination_location":header.get("ship_to"),
         "acquisition_method":"OPENAI","currency":header.get("currency") or "USD",
         "payment_terms":header.get("payment_terms"),
         "total_amount_minor":amount_minor(header.get("total")),
         "source_reference":f"s3://{_bucket()}/{INBOX}{inv.id}/manifest.json",
         "source_provenance":json.dumps({"invoice_intake_id":inv.id,
                                        "source_digest":inv.source_digest,
                                        "human_verified_account_id":inv.verified_by_account_id})},
        lines)
    inv.purchased_document_id=source_doc.id
    return source_doc.id


def _sync_external_email_manifests(db):
    """Bring already-ingested private email manifests into Purchasing's review queue.

    The email ingestion agent is independent and untrusted: originals are kept
    in S3 and never granted a verified buyer, site, Supplier or Bank WHO.
    This function intentionally does NOT assign a human uploader to emails.
    """
    import hashlib
    client=_s3()
    try:
        response=client.list_objects_v2(Bucket=_bucket(),Prefix=INBOX,MaxKeys=350)
    except Exception:
        # Mailbox is an optional channel. An unavailable mail manifest index
        # must never block scanner uploads or already acquired invoices.
        return
    for item in response.get("Contents",[]):
        key=item.get("Key","")
        if not key.endswith("/manifest.json"):
            continue
        iid=key[len(INBOX):].split("/",1)[0]
        if not re.fullmatch(r"[0-9a-f-]{36}",iid):
            continue
        if db.get(Invoice,iid) is not None:
            continue
        try:
            meta=_get_json(key)
        except Exception:
            continue
        if not meta or meta.get("channel")!="EMAIL":
            continue
        files=meta.get("files") or []
        if not files or not all(
            f.get("key","").startswith(f"{INBOX}{iid}/originals/")
            for f in files
        ):
            continue
        digest=meta.get("source_digest") or hashlib.sha256(
            json.dumps([f.get("sha256") for f in files],sort_keys=True).encode()
        ).hexdigest()
        if db.scalar(select(Invoice.id).where(Invoice.source_digest==digest)):
            continue
        row=Invoice(id=iid,source_digest=digest,source_channel="EMAIL",
            original_filenames=json.dumps([f.get("name","") for f in files]),
            source_s3_keys=json.dumps(files),
            created_by_account_id=None,
            reading_status="QUEUED",receiving_status="NOT_VERIFIED")
        db.add(row)
        db.flush()


def register_invoice_routes(app,*,SessionFactory,require_domain_access,
                            load_current_account,require_csrf):
    access=require_domain_access("PURCHASING")

    @app.get("/purchasing/invoices")
    @access
    def purchasing_invoice_inbox():
        # Bounded, authenticated database preparation; never from App Runner boot.
        invoice_ready=ensure_purchasing_invoice_schema()
        receiving_ready=ensure_invoice_first_receiving() if invoice_ready else False
        if not invoice_ready:
            return render_template("purchasing/invoice_inbox.html",
                records=[],receiving_ready=False,schema_ready=False),503
        with SessionFactory.begin() as db:
            _sync_external_email_manifests(db)
            records=db.scalars(select(Invoice).order_by(Invoice.created_at.desc()).limit(150)).all()
            return render_template("purchasing/invoice_inbox.html",records=records,receiving_ready=receiving_ready,schema_ready=True)

    @app.post("/purchasing/invoices/upload")
    @access
    def purchasing_invoice_upload():
        require_csrf()
        if not ensure_purchasing_invoice_schema():
            flash("Invoice schema is not ready in staging. Nothing uploaded.","error")
            return redirect(url_for("purchasing_invoice_inbox"))
        files=[f for f in request.files.getlist("files") if f.filename]
        if not files:
            flash("Select a PDF, photo or EML document.","error")
            return redirect(url_for("purchasing_invoice_inbox"))
        channel=(request.form.get("channel") or "SCANNER").upper()
        if channel not in ("SCANNER","EMAIL","RECEIVING_MOBILE"):
            abort(400)
        try:
            attachments=_extract_attachments(files)
            with SessionFactory.begin() as db:
                actor=load_current_account(db)
                if actor is None:abort(403)
                inv,created=_save_upload(db,attachments,channel,actor.id)
                iid=inv.id
            flash("Document queued for OpenAI. No accounting decision created." if created
                  else "This identical source has already been acquired.","success")
            return redirect(url_for("purchasing_invoice_review",invoice_id=iid))
        except (ValueError,IntegrityError) as exc:
            flash(str(exc)[:200],"error")
            return redirect(url_for("purchasing_invoice_inbox"))

    @app.get("/purchasing/invoices/<invoice_id>")
    @access
    def purchasing_invoice_review(invoice_id):
        with SessionFactory.begin() as db:
            inv=db.get(Invoice,invoice_id)
            if inv is None:abort(404)
            _load_result(db,inv)
            view=_invoice_context(db,inv)
            return render_template("purchasing/invoice_review.html",**view)

    @app.post("/purchasing/invoices/<invoice_id>/retry")
    @access
    def purchasing_invoice_retry(invoice_id):
        require_csrf()
        with SessionFactory.begin() as db:
            inv=db.get(Invoice,invoice_id)
            if inv is None:abort(404)
            if inv.reading_status!="AI_FAILED":
                flash("Only failed AI readings can be retried.","error")
            else:
                entries=json.loads(inv.source_s3_keys)
                _put(f"{INBOX}{inv.id}/manifest.json",
                     json.dumps({"id":inv.id,"channel":inv.source_channel,
                                 "files":entries,"created_at":utcnow().isoformat()}).encode(),
                     "application/json")
                inv.reading_status="QUEUED"; inv.error_message=None
        return redirect(url_for("purchasing_invoice_review",invoice_id=invoice_id))

    @app.get("/purchasing/invoices/<invoice_id>/asset/<kind>/<int:page>")
    @access
    def purchasing_invoice_asset(invoice_id,kind,page):
        if kind not in ("page","field","line") or page<0 or page>500:
            abort(404)
        with SessionFactory() as db:
            inv=db.get(Invoice,invoice_id)
            if inv is None:abort(404)
            extracted=json.loads(inv.extraction_json or "{}")
            if kind=="page":
                if page<1 or page>12:abort(404)
                key=f"{OUTPUT}{invoice_id}/pages/{page:02d}.jpg"
            else:
                all_fields=extracted.get("fields",[])
                index=page if kind=="field" else len(all_fields)+page
                combined=all_fields+extracted.get("lines",[])
                if index>=len(combined):abort(404)
                key=combined[index].get("snippet_key")
                if not key or not key.startswith(f"{OUTPUT}{invoice_id}/snippets/"):
                    abort(404)
        try:
            data=_s3().get_object(Bucket=_bucket(),Key=key)["Body"].read(4*1024*1024)
        except Exception:
            abort(404)
        return Response(data,mimetype="image/jpeg",
                        headers={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})

    @app.post("/purchasing/invoices/<invoice_id>/confirm")
    @access
    def purchasing_invoice_confirm(invoice_id):
        require_csrf()
        try:
            with SessionFactory.begin() as db:
                inv=db.get(Invoice,invoice_id)
                if inv is None:abort(404)
                if inv.reading_status not in ("AI_READY","READING_CONFIRMED"):
                    raise ValueError("OpenAI reading is not ready for visual confirmation.")
                if inv.verified_by_account_id:
                    raise ValueError("Already confirmed. The source must stay immutable.")
                actor=load_current_account(db)
                if actor is None:abort(403)
                extraction=json.loads(inv.extraction_json or "{}")
                header={}
                for key in ("supplier_name","invoice_number","invoice_date","due_date",
                            "bill_to","ship_to","subtotal","tax","total",
                            "payment_terms","currency"):
                    header[key]=request.form.get("header_"+key,"")
                    if not request.form.get("verify_"+key):
                        raise ValueError("Visually confirm each header field: "+key)
                corrected=[]
                for i,line in enumerate(extraction.get("lines",[])):
                    if not request.form.get("verify_line_"+str(i)):
                        raise ValueError("Visually confirm each invoice line, including zero-quantity rows.")
                    corrected.append({key:request.form.get(f"line_{key}_{i}","")
                                      for key in ("description","quantity","unit","unit_price","amount")})
                confirmed=normalize_confirmed(extraction,header,corrected)
                for date_name in ("invoice_date","due_date"):
                    val=(confirmed["header"].get(date_name) or "").strip()
                    if val:
                        try:
                            datetime.strptime(val,"%Y-%m-%d")
                        except ValueError:
                            raise ValueError(date_name+" must use YYYY-MM-DD.")
                if confirmed["header"].get("invoice_date") is None:
                    raise ValueError("Invoice date is required.")
                totals= commercial_totals_check(confirmed)
                confirmed["commercial_totals_check"]=totals
                confirmed["commercial_exception_note"]=(request.form.get("commercial_exception_note") or "").strip() or None
                if totals["status"] != "OK" and not confirmed["commercial_exception_note"]:
                    raise ValueError("Arithmetic control failed: explain the discrepancy before confirming.")
                if not extraction.get("complete",False) and not (request.form.get("incomplete_reason") or "").strip():
                    raise ValueError("Document is incomplete: describe the problem before confirming its reading.")
                supplier_id=int(request.form.get("supplier_master_id") or 0)
                company_id=int(request.form.get("legal_entity_id") or 0)
                restaurant_id=int(request.form.get("restaurant_id") or 0)
                master=db.get(Master,supplier_id)
                company=db.get(m.LegalEntity,company_id)
                restaurant=db.get(m.Restaurant,restaurant_id)
                if not master or not company or not restaurant or restaurant.legal_entity_id!=company.id:
                    raise ValueError("Choose a confirmed supplier, legal entity and valid site separately.")
                fingerprint=commercial_key(supplier_id,company_id,header)
                duplicate=db.scalar(select(Invoice).where(
                    Invoice.commercial_fingerprint==fingerprint,Invoice.id!=inv.id))
                if duplicate:
                    raise ValueError("Same commercial invoice already recorded as "+duplicate.id)
                inv.supplier_master_id=master.id
                inv.legal_entity_id=company.id
                inv.restaurant_id=restaurant.id
                inv.commercial_fingerprint=fingerprint
                inv.corrected_json=json.dumps(confirmed,ensure_ascii=False)
                inv.verified_by_account_id=actor.id
                inv.verified_at=utcnow()
                if not extraction.get("complete",False):
                    inv.reading_status="READING_PARTIAL"
                elif totals["status"]!="OK":
                    inv.reading_status="READING_CONFIRMED_EXCEPTION"
                    inv.error_message=totals["reason"]
                else:
                    inv.reading_status="READING_CONFIRMED"
                    _publish_purchase(db,inv,confirmed)
                iid=inv.id
            flash("Reading confirmed. Bank payments and physical receipt remain independent.","success")
            return redirect(url_for("purchasing_invoice_review",invoice_id=iid))
        except (ValueError,IntegrityError) as exc:
            flash(str(exc)[:400],"error")
            return redirect(url_for("purchasing_invoice_review",invoice_id=invoice_id))

    @app.post("/purchasing/invoices/<invoice_id>/receiving")
    @access
    def purchasing_invoice_receiving(invoice_id):
        require_csrf()
        if not ensure_purchasing_invoice_schema() or not ensure_invoice_first_receiving():
            flash("Receiving schema is not ready yet. No physical receipt has been saved.","error")
            return redirect(url_for("purchasing_invoice_review",invoice_id=invoice_id))
        try:
            with SessionFactory.begin() as db:
                inv=db.get(Invoice,invoice_id)
                if inv is None:abort(404)
                if not inv.corrected_json:
                    raise ValueError("First confirm the invoice reading.")
                if db.scalar(select(Receipt).where(Receipt.invoice_id==invoice_id)):
                    raise ValueError("A signed receiving record already exists; never overwrite it.")
                actor=load_current_account(db)
                if actor is None:abort(403)
                confirmed=json.loads(inv.corrected_json)
                observations=[]
                for i,line in enumerate(confirmed["lines"]):
                    if line.get("kind")!="PRODUCT" or dec_quantity(line.get("quantity"))==0:
                        continue
                    damage_key=None
                    pic=request.files.get("damage_"+str(i))
                    if pic and pic.filename:
                        data=pic.read(4*1024*1024+1)
                        if not data or len(data)>4*1024*1024:
                            raise ValueError("Damage photo is invalid/too large.")
                        if not (pic.mimetype or "").startswith("image/"):
                            raise ValueError("Damage evidence must be a photograph.")
                        damage_key=f"{INBOX}{inv.id}/damage/{i:03d}.jpg"
                        _put(damage_key,data,pic.mimetype)
                    observations.append({
                        "index":i,"received_quantity":request.form.get("received_"+str(i),""),
                        "damaged_quantity":request.form.get("damaged_"+str(i),"0"),
                        "note":request.form.get("note_"+str(i),""),
                        "damage_photo_key":damage_key,
                    })
                status,entries=receiving_confirmation(confirmed,observations)
                record=Receipt(invoice_id=inv.id,confirmed_by_account_id=actor.id,
                    site_restaurant_id=inv.restaurant_id,
                    lines_json=json.dumps(entries,ensure_ascii=False),
                    result_status=status,notes=request.form.get("receiving_notes",""))
                db.add(record)
                # One canonical Purchased/Receiving fact, not a second
                # operational receiving engine. A verified invoice source
                # anchors every line even when no Purchase Order existed.
                if inv.purchased_document_id is not None:
                    purchase=db.get(m.PurchaseDocument,inv.purchased_document_id)
                    if purchase is None:
                        raise ValueError("Canonical purchased document is missing.")
                    canonical=purchased.start_receiving(
                        db,supplier_id=purchase.supplier_id,
                        receiving_timestamp=utcnow(),capture_method="MANUAL",
                        purchase_document_id=purchase.id,location_id=None,
                        receiving_user_employee_id=None,
                        source_provenance=("MyRF Purchasing staging; signed account #"+
                                           str(actor.id)+"; invoice "+inv.id),
                    )
                    original_lines=db.scalars(select(m.PurchaseLine).where(
                        m.PurchaseLine.purchase_document_id==purchase.id)).all()
                    mapped={line.source_line_number:line for line in original_lines}
                    for row in entries:
                        canonical_line=mapped.get(row["index"]+1)
                        if canonical_line is None:
                            raise ValueError("Invoice line not represented in canonical Purchased.")
                        purchased.add_receiving_line(db,canonical.id,{
                            "purchase_line_id":canonical_line.id,
                            "purchase_order_line_id":None,
                            "supplier_product_id":canonical_line.supplier_product_id,
                            "raw_description":row["description"],
                            "observed_quantity":row["received"],
                            "observed_unit":confirmed["lines"][row["index"]].get("unit"),
                            "damaged_quantity":row["damaged"],
                            "photo_evidence":row["damage_photo_key"],
                            "capture_method":"MANUAL",
                        })
                    purchased.complete_receiving(db,canonical.id)
                    record.canonical_receiving_record_id=canonical.id
                inv.receiving_status=status
            flash("Physical receiving saved, including any discrepancies.","success")
        except (ValueError,IntegrityError) as exc:
            flash(str(exc)[:350],"error")
        return redirect(url_for("purchasing_invoice_review",invoice_id=invoice_id))
