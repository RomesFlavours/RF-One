"""Staging-only Purchasing supplier snapshot publication hook.

Runs *after* the Purchasing transaction completes. Bank never calls this
module, and a missing S3 bridge never prevents normal Purchasing or Bank.
"""
from __future__ import annotations

import logging
import os
import threading
import time

from flask import flash, request
from purchasing_supplier_index import publish_supplier_index

log = logging.getLogger("rfone.purchasing.catalog_bridge")


def register_staging_catalog_publisher(app, SessionFactory):
    if os.environ.get("RFONE_STAGING_WORLD_MODE") != "1":
        raise RuntimeError("Purchasing staging publisher must not run in production")
    last = {"at": 0.0}
    mutex = threading.Lock()

    @app.after_request
    def supplier_catalog_staging_bridge(response):
        path = request.path
        changed = (
            request.method == "POST"
            and (path.startswith("/purchasing/suppliers") or path.endswith("/confirm") or path.endswith("/receiving"))
            and response.status_code < 400
        )
        initialize = (
            request.method == "GET" and path in ("/", "/purchasing")
            and response.status_code == 200 and time.monotonic() - last["at"] > 300
        )
        if not changed and not initialize:
            return response
        with mutex:
            if initialize and time.monotonic() - last["at"] <= 300:
                return response
            try:
                stats = publish_supplier_index(SessionFactory)
                last["at"] = time.monotonic()
                response.headers["X-Purchasing-Catalog-Bridge"] = "SYNCED"
                log.info("PURCHASING_CATALOG_SYNC suppliers=%s legacy=%s",
                         stats["supplier_count"], stats["legacy_count"])
            except Exception:
                # Do not log secrets or full financial data.
                log.exception("PURCHASING_CATALOG_SYNC_FAILED")
                response.headers["X-Purchasing-Catalog-Bridge"] = "STALE"
                if changed:
                    flash("Supplier saved, but the optional Bank evidence catalog "
                          "could not be refreshed. Purchasing remains available.",
                          "warning")
        return response
