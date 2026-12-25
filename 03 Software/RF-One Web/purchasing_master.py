"""Global supplier master for Purchasing (ACQ-001), independent of Bank WHO.

This module *adds* a non-destructive master identity. It never rewrites the
legacy restaurant-scoped Supplier rows or any Bank financial decision.
Bootstrap is an EXPLICIT staging deployment action, never an import side effect.
"""
from __future__ import annotations

from datetime import datetime
import re
import unicodedata

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func, select,
)
from sqlalchemy.orm import Mapped, mapped_column

from rfone_data_store import models as m


class PurchasingSupplierMaster(m.Base):
    __tablename__ = "purchasing_supplier_masters"
    __table_args__ = (
        UniqueConstraint("identity_key", name="uq_purchasing_master_identity_key"),
        CheckConstraint("status IN ('ACTIVE','INACTIVE')",
                        name="ck_purchasing_master_status"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    canonical_name: Mapped[str] = mapped_column(String(255), nullable=False)
    identity_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PurchasingSupplierAlias(m.Base):
    __tablename__ = "purchasing_supplier_master_aliases"
    __table_args__ = (UniqueConstraint("alias_key", name="uq_purchasing_master_alias_key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    master_id: Mapped[int] = mapped_column(ForeignKey("purchasing_supplier_masters.id"), nullable=False, index=True)
    alias_text: Mapped[str] = mapped_column(String(255), nullable=False)
    alias_key: Mapped[str] = mapped_column(String(255), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="HUMAN")


class PurchasingSupplierCompany(m.Base):
    __tablename__ = "purchasing_supplier_master_companies"
    __table_args__ = (UniqueConstraint("master_id", "legal_entity_id",
                                      name="uq_purchasing_master_company"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    master_id: Mapped[int] = mapped_column(ForeignKey("purchasing_supplier_masters.id"), nullable=False, index=True)
    legal_entity_id: Mapped[int] = mapped_column(ForeignKey("legal_entities.id"), nullable=False, index=True)
    supplier_customer_number: Mapped[str | None] = mapped_column(String(128))
    terms: Mapped[str | None] = mapped_column(String(255))


class PurchasingSupplierLegacy(m.Base):
    __tablename__ = "purchasing_supplier_master_legacy_links"
    __table_args__ = (UniqueConstraint("supplier_id", name="uq_purchasing_master_legacy_supplier"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    master_id: Mapped[int] = mapped_column(ForeignKey("purchasing_supplier_masters.id"), nullable=False, index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), nullable=False, index=True)


MASTER_TABLES = (
    PurchasingSupplierMaster.__table__, PurchasingSupplierAlias.__table__,
    PurchasingSupplierCompany.__table__, PurchasingSupplierLegacy.__table__,
)


def normalize_identity(name: str | None) -> str:
    source = unicodedata.normalize("NFKD", name or "")
    source = "".join(c for c in source if not unicodedata.combining(c))
    return re.sub(r"[^A-Z0-9]+", " ", source.upper()).strip()


def add_master(db, name: str, notes: str | None = None):
    name = (name or "").strip()
    key = normalize_identity(name)
    if len(name) < 3 or len(name) > 255 or not key:
        raise ValueError("Enter a supplier name of 3–255 characters.")
    if db.scalar(select(PurchasingSupplierMaster.id).where(
            PurchasingSupplierMaster.identity_key == key)) is not None:
        raise ValueError("This supplier already has a canonical identity.")
    if db.scalar(select(PurchasingSupplierAlias.id).where(
            PurchasingSupplierAlias.alias_key == key)) is not None:
        raise ValueError("This identity is already an alias of another supplier.")
    master = PurchasingSupplierMaster(
        canonical_name=name, identity_key=key, status="ACTIVE", notes=notes)
    db.add(master)
    db.flush()
    return master


def add_alias(db, master_id: int, alias: str):
    alias = (alias or "").strip()
    key = normalize_identity(alias)
    if len(alias) < 3 or len(alias) > 255 or not key:
        raise ValueError("Enter an alias of 3–255 characters.")
    owner = db.get(PurchasingSupplierMaster, master_id)
    if owner is None:
        raise ValueError("Unknown supplier.")
    if db.scalar(select(PurchasingSupplierMaster.id).where(
            PurchasingSupplierMaster.identity_key == key,
            PurchasingSupplierMaster.id != master_id)) is not None:
        raise ValueError("Alias conflicts with another supplier's canonical name.")
    other = db.scalar(select(PurchasingSupplierAlias).where(
        PurchasingSupplierAlias.alias_key == key))
    if other is not None:
        if other.master_id == master_id:
            return other
        raise ValueError("Alias already belongs to another supplier.")
    row = PurchasingSupplierAlias(master_id=master_id, alias_text=alias,
                                  alias_key=key, source="HUMAN")
    db.add(row)
    db.flush()
    return row


def add_company(db, master_id: int, legal_entity_id: int,
                customer_number: str | None = None, terms: str | None = None):
    if db.get(PurchasingSupplierMaster, master_id) is None:
        raise ValueError("Unknown supplier.")
    if db.get(m.LegalEntity, legal_entity_id) is None:
        raise ValueError("Unknown legal entity.")
    previous = db.scalar(select(PurchasingSupplierCompany).where(
        PurchasingSupplierCompany.master_id == master_id,
        PurchasingSupplierCompany.legal_entity_id == legal_entity_id))
    if previous:
        return previous
    row = PurchasingSupplierCompany(master_id=master_id, legal_entity_id=legal_entity_id,
        supplier_customer_number=(customer_number or "").strip() or None,
        terms=(terms or "").strip() or None)
    db.add(row)
    db.flush()
    return row


def link_legacy(db, master_id: int, legacy_supplier_id: int):
    if db.get(PurchasingSupplierMaster, master_id) is None or db.get(m.Supplier, legacy_supplier_id) is None:
        raise ValueError("Unknown supplier identity.")
    previous = db.scalar(select(PurchasingSupplierLegacy).where(
        PurchasingSupplierLegacy.supplier_id == legacy_supplier_id))
    if previous:
        if previous.master_id == master_id:
            return previous
        raise ValueError("Legacy supplier is linked to another canonical supplier.")
    row = PurchasingSupplierLegacy(master_id=master_id, supplier_id=legacy_supplier_id)
    db.add(row)
    db.flush()
    return row


def supplier_candidates(db, descriptor: str | None, *, limit: int = 15) -> dict:
    """Optional evidence lookup for *unrecognized* Bank WHO, not a WHO recognizer.

    No Bank imports, no Bank tables, no accounting decisions. Bank must do its
    own WHO resolution BEFORE requesting supplier candidates. Even EXACT means
    an exact supplier-name/alias match, not an automatically accepted Bank WHO.
    Historical restaurant-scoped suppliers are proposals only, never canonical.
    """
    key = normalize_identity(descriptor)
    if not key:
        return {"status": "EMPTY", "candidates": [], "who": None, "why": None}
    if len(key) > 255:
        return {"status": "INVALID", "candidates": [], "who": None, "why": None}
    limit = max(1, min(int(limit), 30))
    by_id = {}
    masters = db.scalars(select(PurchasingSupplierMaster).where(
        PurchasingSupplierMaster.status == "ACTIVE")).all()
    aliases = db.scalars(select(PurchasingSupplierAlias)).all()
    def consider(master, evidence, match):
        old = by_id.get(master.id)
        rank = 0 if match == "EXACT" else 1
        if old is None or rank < old["_rank"]:
            by_id[master.id] = {
                "supplier_id": master.id, "supplier_name": master.canonical_name,
                "identity_status": "CANONICAL", "match": match,
                "evidence": evidence, "_rank": rank,
            }
    for master in masters:
        master_key = master.identity_key
        if master_key == key:
            consider(master, master.canonical_name, "EXACT")
        elif len(key) >= 5 and (key in master_key or master_key in key):
            consider(master, master.canonical_name, "POSSIBLE")
    by_master = {master.id: master for master in masters}
    for alias in aliases:
        master = by_master.get(alias.master_id)
        if not master:
            continue
        if alias.alias_key == key:
            consider(master, alias.alias_text, "EXACT")
        elif len(key) >= 5 and (key in alias.alias_key or alias.alias_key in key):
            consider(master, alias.alias_text, "POSSIBLE")
    ranked = sorted(by_id.values(), key=lambda x: (x["_rank"], x["supplier_name"].upper()))
    candidates = [{k: v for k, v in x.items() if k != "_rank"} for x in ranked[:limit]]
    if not candidates:
        # Unlinked legacy entries may still provide hints, NEVER a verified
        # canonical identity. Do not backfill/merge during a Bank lookup.
        old_rows = db.scalars(select(m.Supplier).where(
            ~m.Supplier.id.in_(select(PurchasingSupplierLegacy.supplier_id)))).all()
        for old in old_rows:
            old_key = normalize_identity(old.name)
            if old_key == key or (len(key) >= 5 and (key in old_key or old_key in key)):
                candidates.append({
                    "supplier_id": None, "legacy_supplier_id": old.id,
                    "supplier_name": old.name, "identity_status": "LEGACY_UNVERIFIED",
                    "match": "EXACT" if old_key == key else "POSSIBLE",
                    "evidence": old.name,
                })
                if len(candidates) >= limit:
                    break
    if not candidates:
        status = "NO_SUPPLIER_MATCH"
    elif len(candidates) == 1 and candidates[0]["match"] == "EXACT" and candidates[0]["identity_status"] == "CANONICAL":
        status = "EXACT_SUPPLIER_EVIDENCE_ONLY"
    else:
        status = "SUPPLIER_SUGGESTIONS_REVIEW"
    return {"status": status, "candidates": candidates,
            "who": None, "why": None, "accounting_decision": False}
