"""One-time-per-staging-container idempotent schema initialization.

Strictly refuses prod DB. This command runs before Gunicorn in the isolated
staging image; never on RF-One Web import, never for production image.
"""
from __future__ import annotations
import os
from sqlalchemy.engine import make_url
from db import _engine, DB_URL
from purchasing_master import MASTER_TABLES
from rfone_data_store import models as m

def main():
    if os.environ.get("RFONE_STAGING_WORLD_MODE") != "1":
        raise RuntimeError("Purchasing bootstrap is staging-only.")
    host=make_url(DB_URL).host or ""
    expected=(os.environ.get("RFONE_STAGING_DB_HOST") or "").strip()
    if not expected or host != expected or "staging" not in host.lower():
        raise RuntimeError("Refusing Purchasing schema initialization on non-staging DB.")
    # No destruction, no old-schema rebuild, no mutation of existing data.
    with _engine.begin() as conn:
        m.Base.metadata.create_all(bind=conn, tables=list(MASTER_TABLES), checkfirst=True)
    print("Purchasing V1 master schema available in isolated staging.")

if __name__ == "__main__":
    main()
