"""Optional Purchasing -> Bank supplier evidence index (staging export).

Purchasing owns the supplier catalog; Bank owns WHO/WHY. This publishes only
commercial names/aliases, never amounts, account numbers, bank identities,
private documents, or accounting decisions. No Bank schema or API imports.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from rfone_data_store import models as m
from purchasing_invoice_store import PurchasingInvoice, amount_minor
from purchasing_master import (
    PurchasingSupplierMaster as Master,
    PurchasingSupplierAlias as Alias,
    PurchasingSupplierLegacy as Legacy,
    normalize_identity,
)

SCHEMA = "rfone.purchasing.supplier-evidence.v1"
DEFAULT_KEY = "purchasing-bridge/private/supplier-index-v1.json"


def build_supplier_index(db) -> dict:
    masters = db.scalars(select(Master).where(Master.status == "ACTIVE").order_by(Master.id)).all()
    aliases = db.scalars(select(Alias).order_by(Alias.id)).all()
    by_master = {}
    for alias in aliases:
        by_master.setdefault(alias.master_id, []).append({
            "value": alias.alias_text, "normalized": alias.alias_key,
            "source": alias.source,
        })
    suppliers = [{
        "supplier_id": master.id,
        "name": master.canonical_name,
        "identity_key": master.identity_key,
        "aliases": by_master.get(master.id, []),
        "identity_status": "CANONICAL",
    } for master in masters]
    linked = set(db.scalars(select(Legacy.supplier_id)).all())
    legacy = db.scalars(select(m.Supplier).order_by(m.Supplier.id)).all()
    unverified = [{
        "legacy_supplier_id": supplier.id,
        "name": supplier.name,
        "identity_key": normalize_identity(supplier.name),
        "identity_status": "LEGACY_UNVERIFIED",
    } for supplier in legacy if supplier.id not in linked and supplier.name]
    # Evidence only. Supplier registry remains Purchasing-owned, WHO/WHY remain
    # Bank-owned. No financial movement is matched or posted here.
    try:
        verified = db.scalars(select(PurchasingInvoice).where(
            PurchasingInvoice.reading_status == "READING_CONFIRMED",
            PurchasingInvoice.verified_by_account_id.is_not(None),
            PurchasingInvoice.supplier_master_id.is_not(None),
            PurchasingInvoice.legal_entity_id.is_not(None),
        ).order_by(PurchasingInvoice.created_at.desc()).limit(500)).all()
    except SQLAlchemyError:
        # The supplier-only archive must be publishable before the optional
        # invoice schema has been installed. This is not a Bank dependency.
        db.rollback()
        verified=[]
    company_ids = {x.legal_entity_id for x in verified if x.legal_entity_id}
    company_names = {e.id: e.legal_name for e in db.scalars(
        select(m.LegalEntity).where(m.LegalEntity.id.in_(company_ids))).all()} if company_ids else {}
    confirmed_invoices = []
    for inv in verified:
        corrected = json.loads(inv.corrected_json or "{}")
        h = corrected.get("header") or {}
        if not h.get("invoice_number") or not h.get("invoice_date"):
            continue
        items = []
        for line in (corrected.get("lines") or [])[:120]:
            items.append({"description":str(line.get("description") or "")[:140],
                          "quantity":line.get("quantity"),
                          "unit":line.get("unit"),
                          "amount_minor":amount_minor(line.get("amount")),
                          "kind":line.get("kind")})
        confirmed_invoices.append({
            "invoice_id": inv.id, "supplier_id": inv.supplier_master_id,
            "buyer_company": company_names.get(inv.legal_entity_id),
            "invoice_number": h.get("invoice_number"),
            "invoice_date": h.get("invoice_date"),
            "due_date": h.get("due_date"),
            "total_minor": amount_minor(h.get("total")),
            "purchased_document_id": inv.purchased_document_id,
            "receiving_status": inv.receiving_status,
            "items": items,
            "bank_decision": False,
        })
    return {
        "confirmed_invoices": confirmed_invoices,
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "suppliers": suppliers,
        "unverified_legacy": unverified,
    }


def publish_supplier_index(SessionFactory, *, bucket: str | None = None,
                           key: str | None = None, s3_client=None) -> dict:
    """Explicit staging-only snapshot, after committed Purchasing changes."""
    if os.environ.get("RFONE_STAGING_WORLD_MODE") != "1":
        raise RuntimeError("Supplier index publication is staging-only.")
    bucket = bucket or os.environ.get("PURCHASING_STAGE_INDEX_BUCKET", "")
    key = key or os.environ.get("PURCHASING_STAGE_INDEX_KEY", DEFAULT_KEY)
    if not bucket.startswith("rfone-staging-") or not key.startswith("purchasing-bridge/private/"):
        raise RuntimeError("Supplier index target must be in the isolated staging bucket.")
    with SessionFactory() as db:
        payload = build_supplier_index(db)
    if s3_client is None:
        import boto3
        s3_client = boto3.client("s3", region_name="us-east-1")
    s3_client.put_object(
        Bucket=bucket, Key=key,
        Body=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        ContentType="application/json",
        ServerSideEncryption="AES256",
        CacheControl="no-store",
    )
    return {"supplier_count": len(payload["suppliers"]),
            "legacy_count": len(payload["unverified_legacy"]),
            "schema": SCHEMA}
