"""Bounded invoice staging schema setup on authenticated UI requests.

Never run SQL migrations during App Runner boot or /health readiness.
A missing/locked table cannot make MyRF unavailable. All new tables are
staging-only, and errors are visible as a pending status rather than a 500.
"""
import logging
import os

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from db import _engine, DB_URL
from rfone_data_store import models as m
from purchasing_master import MASTER_TABLES
from purchasing_invoice_store import INVOICE_TABLES

log=logging.getLogger("rfone.purchasing.schema")


def ensure_purchasing_invoice_schema() -> bool:
    if os.environ.get("RFONE_STAGING_WORLD_MODE")!="1":
        return False
    expected=(os.environ.get("RFONE_STAGING_DB_HOST") or "").strip()
    url=make_url(DB_URL)
    if not expected or url.host!=expected or "staging" not in expected:
        raise RuntimeError("Refusing invoice schema creation outside staging.")
    try:
        with _engine.begin() as conn:
            if conn.dialect.name!="postgresql":
                return False
            conn.execute(text("SET LOCAL lock_timeout = '1500ms'"))
            conn.execute(text("SET LOCAL statement_timeout = '4000ms'"))
            m.Base.metadata.create_all(
                bind=conn,tables=list(MASTER_TABLES)+list(INVOICE_TABLES),
                checkfirst=True,
            )
        return True
    except SQLAlchemyError:
        log.warning("Invoice schema pending in staging; MyRF service remains available")
        return False
