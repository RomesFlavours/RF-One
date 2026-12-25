"""Global supplier master for Purchasing (ACQ-001), independent of Bank WHO.

This module *adds* a non-destructive master identity. It never rewrites the
legacy restaurant-scoped Supplier rows or any Bank financial decision.
Bootstrap is an EXPLICIT staging deployment action, never an import side effect.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func, select,
)
from sqlalchemy.orm import Mapped, mapped_column

from rfone_data_store import models as m
from rfone_data_store.bank_reconciliation.who_recognition import who_key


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


class PurchasingSupplierWho(m.Base):
    __tablename__ = "purchasing_supplier_master_who_links"
    __table_args__ = (UniqueConstraint("occurrence_id", name="uq_purchasing_master_who_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    master_id: Mapped[int] = mapped_column(ForeignKey("purchasing_supplier_masters.id"), nullable=False, index=True)
    occurrence_id: Mapped[int] = mapped_column(ForeignKey("bank_occurrences.id"), nullable=False, index=True)
    confirmed_by_account_id: Mapped[int] = mapped_column(ForeignKey("rfone_accounts.id"), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


MASTER_TABLES = (
    PurchasingSupplierMaster.__table__, PurchasingSupplierAlias.__table__,
    PurchasingSupplierCompany.__table__, PurchasingSupplierLegacy.__table__,
    PurchasingSupplierWho.__table__,
)


def normalize_identity(name: str | None) -> str:
    return who_key(name or "").strip()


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


def link_who(db, master_id: int, occurrence_id: int, account_id: int,
             note: str | None = None):
    if db.get(PurchasingSupplierMaster, master_id) is None:
        raise ValueError("Unknown supplier.")
    who = db.get(m.BankOccurrence, occurrence_id)
    if who is None or who.status != "ACTIVE":
        raise ValueError("Choose an ACTIVE canonical WHO, not a historical one.")
    previous = db.scalar(select(PurchasingSupplierWho).where(
        PurchasingSupplierWho.occurrence_id == occurrence_id))
    if previous:
        if previous.master_id == master_id:
            return previous
        raise ValueError("WHO already linked to a different supplier.")
    row = PurchasingSupplierWho(master_id=master_id, occurrence_id=occurrence_id,
        confirmed_by_account_id=account_id, note=(note or "").strip() or None)
    db.add(row)
    db.flush()
    return row


def lookup_who(db, descriptor: str) -> dict:
    """Read-only bank suggestion, NEVER a WHO/WHY accounting decision.

    Exact canonical or human-confirmed alias only. Ambiguities are not guessed.
    No WHO is ever created, merged, or renamed by this function.
    """
    key = normalize_identity(descriptor)
    if not key:
        return {"status": "EMPTY", "supplier": None, "who": None}
    matches = set(db.scalars(select(PurchasingSupplierMaster.id).where(
        PurchasingSupplierMaster.identity_key == key,
        PurchasingSupplierMaster.status == "ACTIVE")).all())
    matches.update(db.scalars(select(PurchasingSupplierAlias.master_id).where(
        PurchasingSupplierAlias.alias_key == key)).all())
    if len(matches) > 1:
        return {"status": "AMBIGUOUS", "supplier": None, "who": None}
    if not matches:
        return {"status": "UNRECOGNIZED", "supplier": None, "who": None}
    master = db.get(PurchasingSupplierMaster, next(iter(matches)))
    if master is None or master.status != "ACTIVE":
        return {"status": "UNRECOGNIZED", "supplier": None, "who": None}
    linked = db.execute(select(m.BankOccurrence).join(
        PurchasingSupplierWho, PurchasingSupplierWho.occurrence_id == m.BankOccurrence.id
    ).where(PurchasingSupplierWho.master_id == master.id,
            m.BankOccurrence.status == "ACTIVE")).scalars().all()
    if len(linked) != 1:
        return {"status": "SUPPLIER_KNOWN_WHO_REVIEW", "supplier": {
            "id": master.id, "name": master.canonical_name
        }, "who": None}
    who = linked[0]
    return {"status": "WHO_SUGGESTED_CONFIRMED_LINK", "supplier": {
        "id": master.id, "name": master.canonical_name
    }, "who": {"id": who.id, "name": who.canonical_name},
        "why": None, "accounting_decision": False}
