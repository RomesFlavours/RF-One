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

from rfone_data_store import models as m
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
    return {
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
