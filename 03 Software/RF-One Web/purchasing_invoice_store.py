"""Purchasing Invoice Intake/Review/Receiving — isolated staging persistence.

Company (legal entity), physical delivery location, supplier and payment maker
are distinct. Bank never owns these rows and Purchasing never writes Bank WHO/WHY.
Raw source files and extracted previews are private S3 objects, not local files.
"""
from __future__ import annotations
import hashlib, json, re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, select, func
from sqlalchemy.orm import Mapped, mapped_column
from rfone_data_store import models as m


def utcnow():
    return datetime.now(timezone.utc)


class PurchasingInvoice(m.Base):
    __tablename__="purchasing_invoice_intakes"
    __table_args__=(
        UniqueConstraint("source_digest",name="uq_pinv_source_digest"),
        UniqueConstraint("commercial_fingerprint",name="uq_pinv_fingerprint"),
        Index("ix_pinv_status","reading_status"),
    )
    id: Mapped[str]=mapped_column(String(36),primary_key=True)
    source_digest: Mapped[str]=mapped_column(String(64),nullable=False)
    source_channel: Mapped[str]=mapped_column(String(24),nullable=False)
    original_filenames: Mapped[str]=mapped_column(Text,nullable=False)
    source_s3_keys: Mapped[str]=mapped_column(Text,nullable=False)
    created_by_account_id: Mapped[int | None]=mapped_column(ForeignKey("rfone_accounts.id"),nullable=True)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,nullable=False)
    reading_status: Mapped[str]=mapped_column(String(32),nullable=False,default="QUEUED")
    ai_result_s3_key: Mapped[str | None]=mapped_column(String(500))
    extraction_json: Mapped[str | None]=mapped_column(Text)
    corrected_json: Mapped[str | None]=mapped_column(Text)
    review_issues_json: Mapped[str | None]=mapped_column(Text)
    supplier_master_id: Mapped[int | None]=mapped_column(ForeignKey("purchasing_supplier_masters.id"))
    legal_entity_id: Mapped[int | None]=mapped_column(ForeignKey("legal_entities.id"))
    restaurant_id: Mapped[int | None]=mapped_column(ForeignKey("restaurants.id"))
    verified_by_account_id: Mapped[int | None]=mapped_column(ForeignKey("rfone_accounts.id"))
    verified_at: Mapped[datetime | None]=mapped_column(DateTime(timezone=True))
    commercial_fingerprint: Mapped[str | None]=mapped_column(String(64))
    purchased_document_id: Mapped[int | None]=mapped_column(ForeignKey("purchase_documents.id"))
    receiving_status: Mapped[str]=mapped_column(String(24),nullable=False,default="NOT_VERIFIED")
    error_message: Mapped[str | None]=mapped_column(String(500))


class PurchasingPhysicalReceipt(m.Base):
    __tablename__="purchasing_physical_receipts"
    __table_args__=(UniqueConstraint("invoice_id",name="uq_ppreceipt_invoice"),)
    id: Mapped[int]=mapped_column(Integer,primary_key=True)
    invoice_id: Mapped[str]=mapped_column(ForeignKey("purchasing_invoice_intakes.id"),nullable=False,index=True)
    confirmed_by_account_id: Mapped[int]=mapped_column(ForeignKey("rfone_accounts.id"),nullable=False)
    received_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,nullable=False)
    site_restaurant_id: Mapped[int | None]=mapped_column(ForeignKey("restaurants.id"))
    lines_json: Mapped[str]=mapped_column(Text,nullable=False)
    canonical_receiving_record_id: Mapped[int | None]=mapped_column(ForeignKey("receiving_records.id"))
    result_status: Mapped[str]=mapped_column(String(24),nullable=False)
    notes: Mapped[str | None]=mapped_column(Text)


INVOICE_TABLES=(PurchasingInvoice.__table__,PurchasingPhysicalReceipt.__table__)


def source_fingerprint(files: list[bytes]) -> str:
    h=hashlib.sha256()
    for part in files:
        h.update(len(part).to_bytes(8,"big"))
        h.update(part)
    return h.hexdigest()


def amount_minor(value) -> int | None:
    if value is None or str(value).strip()=="":
        return None
    try:
        v=Decimal(str(value).replace("$","").replace(",","").strip())
        if not v.is_finite():
            raise InvalidOperation
        return int((v*100).quantize(Decimal("1"),rounding=ROUND_HALF_UP))
    except (InvalidOperation,ValueError):
        return None


def dec_quantity(value):
    if value is None or str(value).strip()=="":
        return None
    try:
        v=Decimal(str(value))
    except (InvalidOperation,ValueError):
        return None
    if not v.is_finite() or v < 0 or v.as_tuple().exponent < -4:
        return None
    return v


def commercial_key(supplier_id: int, company_id: int, header: dict) -> str:
    """Reconcile emailed PDFs and photos by factual commercial identity.

    Never use image hash alone for duplicates; never guess an invoice number.
    """
    number=(header.get("invoice_number") or "").strip().upper()
    date=(header.get("invoice_date") or "").strip()
    total=amount_minor(header.get("total"))
    if not number or not date or total is None:
        raise ValueError("Invoice number, date and total required for canonical uniqueness.")
    seed=json.dumps([supplier_id,company_id,number,date,total],separators=(",",":"))
    return hashlib.sha256(seed.encode()).hexdigest()


def review_confidence(extraction: dict) -> dict:
    """Auditable heuristic, NOT a calibrated probability of correct reading."""
    header=extraction.get("header") or {}
    lines=extraction.get("lines") or []
    issues=list(extraction.get("issues") or [])
    fields={}
    hint={"CLEAR":88,"UNCERTAIN":63,"ILLEGIBLE":28}
    for f in extraction.get("fields",[]):
        key=str(f.get("key") or "")
        if not key:continue
        n=hint.get(f.get("readability"),52)
        if f.get("text") is None:n=min(n,35)
        if not valid_box(f.get("bbox")):n=min(n,68)
        fields[key]=n
    line_scores=[]
    for line in lines:
        n=hint.get(line.get("readability"),55)
        if not valid_box(line.get("bbox")):n=min(n,65)
        qty=dec_quantity(line.get("quantity"))
        unit=amount_minor(line.get("unit_price"))
        ext=amount_minor(line.get("amount"))
        if qty is not None and unit is not None and ext is not None:
            if abs(int((qty*unit).quantize(Decimal("1"),rounding=ROUND_HALF_UP))-ext)>2:
                n=min(n,52)
                issues.append("Line amount differs from quantity × unit price: "+str(line.get("description",""))[:50])
            else:n=min(96,n+6)
        line_scores.append(n)
    essentials=["supplier_name","invoice_number","invoice_date","total"]
    essential_scores=[fields.get(k,55 if header.get(k) else 18) for k in essentials]
    score=min(essential_scores+line_scores) if line_scores else min(essential_scores)
    if not extraction.get("complete",False):score=min(score,35)
    if issues:score=min(score,72)
    return {"score":max(0,min(100,int(score))),
            "type":"HEURISTIC_NOT_PROBABILITY",
            "field_scores":fields,"line_scores":line_scores,"issues":issues}


def valid_box(box):
    return isinstance(box,list) and len(box)==4 and all(
        isinstance(v,(int,float)) and 0 <= v <= 1000 for v in box
    ) and box[2]>box[0] and box[3]>box[1]


def normalize_confirmed(extraction:dict, header:dict, lines:list[dict])->dict:
    """Strictly retain extracted evidence and separate operator corrections."""
    original=extraction.get("header") or {}
    for key in ("supplier_name","invoice_number","invoice_date","due_date",
                "bill_to","ship_to","subtotal","tax","total","payment_terms"):
        header[key]=str(header.get(key,"") or "").strip() or None
    if not header.get("invoice_number") or not header.get("invoice_date") or amount_minor(header.get("total")) is None:
        raise ValueError("Invoice number, invoice date and total must be confirmed.")
    source_lines=extraction.get("lines") or []
    if len(lines)!=len(source_lines):
        raise ValueError("Every source line must be preserved and reviewed.")
    confirmed=[]
    for i,line in enumerate(lines):
        kind=source_lines[i].get("kind","PRODUCT")
        if kind not in ("PRODUCT","SURCHARGE","DISCOUNT","TAX"):
            kind="PRODUCT"
        value={"index":i,"description":str(line.get("description") or "").strip(),
            "quantity":str(line.get("quantity") or "").strip() or None,
            "unit":str(line.get("unit") or "").strip() or None,
            "unit_price":str(line.get("unit_price") or "").strip() or None,
            "amount":str(line.get("amount") or "").strip() or None,
            "kind":kind,"source":source_lines[i]}
        if not value["description"]:raise ValueError("Line %s needs a description"%(i+1))
        if value["quantity"] is not None and dec_quantity(value["quantity"]) is None:
            raise ValueError("Invalid quantity in line %s"%(i+1))
        if value["amount"] is not None and amount_minor(value["amount"]) is None:
            raise ValueError("Invalid amount in line %s"%(i+1))
        confirmed.append(value)
    return {"header":header,"lines":confirmed,"source_issues":extraction.get("issues",[]),
            "operator_confirmed":True}


def commercial_totals_check(confirmed: dict) -> dict:
    """Deterministic arithmetic, not AI judgment, before Purchased/Bank evidence."""
    header=confirmed.get("header") or {}
    total=amount_minor(header.get("total"))
    lines=confirmed.get("lines") or []
    if total is None or not lines:
        return {"status":"UNVERIFIED","difference_minor":None,
                "reason":"Total or item lines missing."}
    subtotal=0
    for row in lines:
        amount=amount_minor(row.get("amount"))
        if amount is None:
            return {"status":"UNVERIFIED","difference_minor":None,
                    "reason":"A source row amount could not be checked."}
        if row.get("kind")=="DISCOUNT" and amount>0:
            amount=-amount
        subtotal+=amount
    has_tax=any(row.get("kind")=="TAX" for row in lines)
    if not has_tax and amount_minor(header.get("tax")) is not None:
        subtotal+=amount_minor(header.get("tax"))
    difference=total-subtotal
    return {"status":"OK" if abs(difference)<=2 else "MISMATCH",
            "difference_minor":difference,"computed_minor":subtotal,
            "reported_minor":total,
            "reason":None if abs(difference)<=2 else "Lines/tax do not sum to invoice total."}


def receiving_confirmation(confirmed: dict, observed: list[dict]) -> tuple[str,list[dict]]:
    """One explicit quantity for each billed physical item; no auto-accept."""
    payable=[(i,line) for i,line in enumerate(confirmed.get("lines",[]))
             if line.get("kind")=="PRODUCT" and dec_quantity(line.get("quantity"))!=0]
    by_index={}
    for entry in observed:
        idx=entry.get("index")
        if not isinstance(idx,int) or idx in by_index:
            raise ValueError("Duplicate or invalid received item index.")
        by_index[idx]=entry
    if set(by_index)!={i for i,_ in payable}:
        raise ValueError("All physically billed items need explicit confirmation.")
    outcome=[];differences=False
    for i,line in payable:
        row=by_index[i]
        qty=dec_quantity(row.get("received_quantity"))
        damaged=dec_quantity(row.get("damaged_quantity","0"))
        if qty is None or damaged is None or damaged>qty:
            raise ValueError("Invalid received/damaged quantity for line %s"%(i+1))
        billed=dec_quantity(line.get("quantity"))
        delta=qty-billed if billed is not None else None
        note=str(row.get("note") or "").strip()
        damage_ref=str(row.get("damage_photo_key") or "").strip() or None
        if delta is not None and delta!=0 and not note:
            raise ValueError("Explain quantity difference on line %s"%(i+1))
        if damaged and not damage_ref:
            raise ValueError("Separate damage photograph required on line %s"%(i+1))
        if damaged or delta is None or delta!=0:differences=True
        outcome.append({"index":i,"description":line["description"],
                        "billed":str(billed) if billed is not None else None,
                        "received":str(qty),"damaged":str(damaged),
                        "difference":str(delta) if delta is not None else None,
                        "note":note,"damage_photo_key":damage_ref})
    return ("WITH_DIFFERENCES" if differences else "VERIFIED"),outcome
