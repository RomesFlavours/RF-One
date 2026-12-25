"""Bounded, staging-only canonical invoice-backed Receiving migration.

Do NOT execute existing-table ALTER DDL at Gunicorn/App Runner startup.
A staging operation may hold transactions against Receiving, causing an
unbounded health-check hang. Called only from protected invoice routes,
with a short database lock timeout. No production authorization.
"""
from __future__ import annotations

import logging
import os

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.engine import make_url

from db import _engine, DB_URL

log=logging.getLogger("rfone.purchasing.receiving_schema")


def ensure_invoice_first_receiving() -> bool:
    if os.environ.get("RFONE_STAGING_WORLD_MODE")!="1":
        return False
    host=make_url(DB_URL).host or ""
    expected=(os.environ.get("RFONE_STAGING_DB_HOST") or "").strip()
    if not expected or host!=expected or "staging" not in host:
        raise RuntimeError("Refusing Receiving migration outside isolated staging.")
    try:
        with _engine.begin() as conn:
            if conn.dialect.name!="postgresql":
                return False
            conn.execute(text("SET LOCAL lock_timeout = '1500ms'"))
            conn.execute(text("SET LOCAL statement_timeout = '3500ms'"))
            definitions={row[0]:row[1] for row in conn.execute(text(
                "SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid='receiving_lines'::regclass AND contype='c'"
            )).all()}
            target="ck_receiving_lines_extra_item_requires_photo"
            if target not in definitions:
                log.warning("Receiving constraint unavailable; manual schema review required")
                return False
            if "purchase_line_id" not in definitions[target]:
                conn.execute(text("ALTER TABLE receiving_lines DROP CONSTRAINT "
                                  "ck_receiving_lines_extra_item_requires_photo"))
                conn.execute(text("ALTER TABLE receiving_lines ADD CONSTRAINT "
                                  "ck_receiving_lines_extra_item_requires_photo "
                                  "CHECK (purchase_order_line_id IS NOT NULL OR "
                                  "purchase_line_id IS NOT NULL OR photo_evidence IS NOT NULL)"))
            # Existing damage photo constraint stays independently active.
            return True
    except SQLAlchemyError:
        log.warning("Receiving migration not yet possible; continuing invoice review unchanged")
        return False
