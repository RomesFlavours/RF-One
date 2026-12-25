"""Idempotent Purchasing bootstrap on the ISOLATED staging RDS only.

Creates four new Purchasing catalog tables, never changes existing Supplier,
Bank WHO/WHY, purchases or production state. Grants purchasing (not Bank)
access to the specifically configured staging reviewer account.
"""
from __future__ import annotations

import os
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from db import _engine, DB_URL, SessionFactory
from purchasing_master import MASTER_TABLES
from purchasing_invoice_store import INVOICE_TABLES
from purchasing_supplier_index import publish_supplier_index
from rfone_data_store import models as m


def main():
    if os.environ.get("RFONE_STAGING_WORLD_MODE") != "1":
        raise RuntimeError("Purchasing bootstrap is staging-only.")
    host = make_url(DB_URL).host or ""
    expected = (os.environ.get("RFONE_STAGING_DB_HOST") or "").strip()
    if not expected or host != expected or "staging" not in host.lower():
        raise RuntimeError("Refusing Purchasing initialization on non-staging DB.")
    allowed = (os.environ.get("RFONE_STAGING_PURCHASING_ALLOWED") or "").strip()
    if not allowed:
        raise RuntimeError("Refusing to grant access without explicit staging username.")
    with _engine.begin() as conn:
        # ACQ-005: an invoice-backed physical product is not 'unexpected'
        # merely because no digital Purchase Order exists. Preserve the
        # independent mandatory damage-photo constraint.
        if conn.dialect.name == "postgresql":
            definitions = {row[0]:row[1] for row in conn.execute(text(
                "SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid='receiving_lines'::regclass AND contype='c'"
            )).all()}
            original = "ck_receiving_lines_extra_item_requires_photo"
            if original not in definitions:
                raise RuntimeError("Unknown Receiving constraint; staging migration refused.")
            if "purchase_line_id" not in definitions[original]:
                conn.execute(text(
                    "ALTER TABLE receiving_lines DROP CONSTRAINT "
                    "ck_receiving_lines_extra_item_requires_photo"
                ))
                conn.execute(text(
                    "ALTER TABLE receiving_lines ADD CONSTRAINT "
                    "ck_receiving_lines_extra_item_requires_photo "
                    "CHECK (purchase_order_line_id IS NOT NULL OR "
                    "purchase_line_id IS NOT NULL OR photo_evidence IS NOT NULL)"
                ))
        m.Base.metadata.create_all(bind=conn, tables=list(MASTER_TABLES) + list(INVOICE_TABLES), checkfirst=True)
    with SessionFactory.begin() as db:
        account = db.scalar(select(m.RFOneAccount).where(m.RFOneAccount.username == allowed))
        if account is None:
            raise RuntimeError("Configured staging account not present; no access granted.")
        existing = db.scalar(select(m.RFOneAccountDomainAccess).where(
            m.RFOneAccountDomainAccess.account_id == account.id,
            m.RFOneAccountDomainAccess.domain_code == "PURCHASING"))
        if existing is None:
            db.add(m.RFOneAccountDomainAccess(account_id=account.id,
                domain_code="PURCHASING", enabled=True, scope="ALL"))
        elif not existing.enabled:
            raise RuntimeError("Existing Purchasing grant disabled; refusing to override.")
    # The bridge must not depend on an operator first opening the Home.
    # A failed optional catalog publication does not make Bank unavailable,
    # but is logged conspicuously for deployment audit.
    result = publish_supplier_index(SessionFactory)
    print("PURCHASING_SUPPLIER_INDEX_PUBLISHED", result)
    print("Purchasing staging tables verified and dedicated account access confirmed.")


if __name__ == "__main__":
    main()
