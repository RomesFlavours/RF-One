"""RF-One Bank — isolated PRODUCTION runtime (no RF-One Web data mutation).

Runs the RFBank web code (`app/`, recovered Bank line) on one private SQLite
state file kept in the encrypted staging bucket:

* boot: download `s3://<bucket>/<key>`, integrity + foreign-key check, refuse
  to start on any failure (never on an empty database);
* every successful write request: consistent SQLite backup, conditional S3
  put (If-Match on the ETag read at boot / last save). A history copy is kept
  before the first overwrite of each process and then at most hourly;
* identity: only a single-use ticket issued by RF1 World (`bank_sso_core`)
  for the one allowed RF1 World account opens a session. The local account
  carries the same username, so every confirmation is signed with it. There
  is no password login, no auto-login and the `demo_bank` study identity is
  deactivated;
* isolation: no production variable is inherited; the network allows only
  S3 (infrastructure) and the code exposes only Bank paths.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "app" / "RF-One Web"
STORE_PKG = ROOT / "app" / "RF-One Data Store"
log = logging.getLogger("rfone.bank.production")

ALLOWED_PREFIXES = ("/bank", "/static/", "/shared-ui/", "/shared/", "/assets/",
                    "/brand/", "/shared-brand/", "/favicon")
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
INHERITED_PREFIXES = ("RFONE_", "CLOVER_", "MERCURY_", "OPENAI_", "PAYPAL_", "ANTHROPIC_",
                      "ALEMBIC_", "PG", "DATABASE_", "KITCHEN_", "SMTP_")


class S3StateStore:
    """Encrypted, versioned production Bank data in a dedicated bucket."""

    def __init__(self, bucket: str, key: str, history_prefix: str):
        import boto3
        self.bucket, self.key, self.history_prefix = bucket, key, history_prefix
        self.s3 = boto3.client("s3", region_name="us-east-1")

    def download(self, dest: Path) -> str:
        obj = self.s3.get_object(Bucket=self.bucket, Key=self.key)
        if obj.get("ServerSideEncryption") not in ("AES256", "aws:kms"):
            raise RuntimeError("Bank state object is not encrypted at rest")
        with dest.open("wb") as handle:
            for chunk in obj["Body"].iter_chunks(chunk_size=1024 * 1024):
                handle.write(chunk)
        return obj["ETag"]

    def save(self, src: Path, if_match: str) -> str:
        from botocore.exceptions import ClientError
        try:
            with src.open("rb") as body:
                saved = self.s3.put_object(Bucket=self.bucket, Key=self.key, Body=body, IfMatch=if_match,
                                           ServerSideEncryption="AES256",
                                           ContentType="application/x-sqlite3")
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in ("PreconditionFailed", "ConditionalRequestConflict"):
                raise RuntimeError("Bank state changed elsewhere; refusing to overwrite") from exc
            raise
        return saved["ETag"]

    def keep_history(self, label: str) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest = f"{self.history_prefix}{stamp}-{label}.sqlite3"
        self.s3.copy_object(Bucket=self.bucket, Key=dest, CopySource={"Bucket": self.bucket, "Key": self.key},
                            ServerSideEncryption="AES256", MetadataDirective="COPY")
        return dest


def check_database(path: Path) -> dict:
    with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Bank state failed SQLite integrity check")
        if db.execute("PRAGMA foreign_key_check").fetchmany(1):
            raise RuntimeError("Bank state has foreign-key violations")
        counts = {t: db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
                  for t in ("financial_transactions", "raw_bank_transactions",
                            "bank_transaction_explanations", "bank_transaction_allocations")}
        counts.update({f"allocations_{s}": n for s, n in db.execute(
            "SELECT status, count(*) FROM bank_transaction_allocations GROUP BY status")})
    if counts["financial_transactions"] < 1:
        raise RuntimeError("Bank state contains no movements; refusing to start")
    return counts


def _clean_environment(db_path: Path, flask_secret: str) -> None:
    for name in list(os.environ):
        if name.startswith(INHERITED_PREFIXES):
            os.environ.pop(name)
    os.environ.update(
        RFONE_DATABASE_URL="sqlite:///" + db_path.as_posix(),
        RFONE_FLASK_SECRET_KEY=flask_secret,
        RFONE_LOCAL_ENV_KIND="PRODUCTION",
        RFONE_LOCAL_ENV_LABEL="RF-ONE · PRODUCTION",
        RFONE_LOCAL_ENV_DB=db_path.name,
    )


def build_app(*, store, data_dir: Path, flask_secret: str, sso_secret: str,
              world_url: str):
    """Load production Bank state and gate it behind signed RF-One Web SSO."""
    if len(flask_secret) < 32 or len(sso_secret) < 32:
        raise RuntimeError("Bank production secrets are missing or too short")
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "state.sqlite3"
    with tempfile.NamedTemporaryFile(dir=data_dir, delete=False, suffix=".download") as tmp:
        pending = Path(tmp.name)
    etag = store.download(pending)
    pending.replace(db_path)
    boot_counts = check_database(db_path)
    log.info("BANK_STATE_LOADED %s", json.dumps(boot_counts))

    _clean_environment(db_path, flask_secret)
    os.chdir(WEB)
    sys.path[:0] = [str(WEB), str(STORE_PKG), str(ROOT)]

    import app as website  # noqa: E402  (the recovered RFBank web app)
    from flask import Response, abort, redirect, request
    import auth
    from db import SessionFactory, DB_URL
    from rfone_data_store import models as m, rfone_account_service as accounts
    import production_bank_sso as sso

    if DB_URL != os.environ["RFONE_DATABASE_URL"]:
        raise RuntimeError("Bank app must use only isolated production Bank state")
    app = website.app
    # Bank is standalone in production; Purchasing supplier index is optional and disabled.
    app.config.update(
        BANK_IMPORT_STAGING_DIR=str(data_dir / "importazioni"),
        SESSION_COOKIE_NAME="rfone_production_bank", SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
    )

    state = {"etag": etag, "history_at": 0.0, "history_done": False}
    lock = threading.Lock()

    def checkpoint() -> None:
        with lock:
            with tempfile.NamedTemporaryFile(dir=data_dir, delete=False, suffix=".snapshot") as tmp:
                snap = Path(tmp.name)
            try:
                with closing(sqlite3.connect(str(db_path))) as src, closing(sqlite3.connect(str(snap))) as dst:
                    src.backup(dst)
                if not state["history_done"] or time.time() - state["history_at"] > 3600:
                    store.keep_history("before-save")
                    state.update(history_done=True, history_at=time.time())
                state["etag"] = store.save(snap, state["etag"])
            finally:
                snap.unlink(missing_ok=True)

    from rfone_data_store.bank_reconciliation import recognition
    from sqlalchemy import text
    from rfone_data_store.bank_reconciliation import dynamic_why
    with SessionFactory() as db:
        if dynamic_why.upgrade(db):
            db.commit()
            checkpoint()
    from flask import g
    write_gate=threading.Lock()
    def generation():
        with db_path.open('rb') as fh:
            fh.seek(24)
            stamp=fh.read(4)
        wal=Path(str(db_path)+'-wal')
        return (stamp,wal.stat().st_mtime_ns if wal.exists() else None)
    @app.before_request
    def production_bank_serial():
        if request.path.startswith('/bank') and request.method in WRITE_METHODS:
            if not write_gate.acquire(timeout=15):
                return Response('Bank occupato. Riprova.',503)
            g.bank_write=True
            g.bank_before=generation()
        if state.get('failed') and request.path.startswith('/bank'):
            return Response('Dati non persistiti. Ricaricare il servizio dalla copia salvata.',503)
    @app.teardown_request
    def release_bank_write(error):
        if g.pop('bank_write',False):
            write_gate.release()

    def ensure_operator(identity) -> tuple[int, int]:
        """Create or reuse a local Bank identity for a validated production RF-One user."""
        if identity.username.lower().startswith("stage-"):
            raise PermissionError("Staging identities are not valid in production")
        with SessionFactory() as db:
            account = accounts.get_account_by_username(db, identity.username)
            if account is None:
                account = accounts.create_account(
                    db, username=identity.username,
                    display_name=identity.display_name,
                    password="Unusable!" + secrets.token_hex(32))
            account.display_name = identity.display_name
            account.status = "ACTIVE"
            accounts.set_domain_access(
                db, account_id=account.id, domain_code="BANK",
                enabled=True, role_code=None, scope="ALL", item_codes=[])
            db.commit()
            return account.id, account.session_version

    def audit_login(identity) -> None:
        with closing(sqlite3.connect(str(db_path))) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS production_bank_logins (
                id INTEGER PRIMARY KEY, username TEXT NOT NULL,
                source_account_id INTEGER NOT NULL, source TEXT NOT NULL,
                logged_in_at_utc TEXT NOT NULL, remote_addr TEXT)""")
            db.execute("""INSERT INTO production_bank_logins
                (username,source_account_id,source,logged_in_at_utc,remote_addr)
                VALUES(?,?,?,?,?)""", (
                identity.username, identity.source_account_id, sso.ISSUER,
                datetime.now(timezone.utc).isoformat(),
                request.headers.get("X-Forwarded-For", request.remote_addr)))

    launcher = world_url.rstrip("/") + "/bank/launch"

    @app.before_request
    def production_boundary():
        path = request.path
        if path == "/health":
            return Response("ok", mimetype="text/plain")
        if path == "/sso/launch":
            if request.method != "POST":
                abort(405)
            try:
                with closing(sqlite3.connect(str(db_path))) as db:
                    identity = sso.consume(db, sso_secret, request.form.get("ticket", ""))
            except PermissionError:
                log.warning("BANK_PRODUCTION_SSO_REJECTED")
                return Response("Accesso Bank non autorizzato o scaduto. Riapri Bank da RF-One.",
                                403, {"Cache-Control": "no-store"})
            account_id, version = ensure_operator(identity)
            audit_login(identity)
            auth.log_in(account_id, version)
            from flask import session as client_session
            client_session["bank_production_issued_at"] = int(time.time())
            checkpoint()
            log.info("BANK_PRODUCTION_SSO_ACCEPTED")
            return redirect("/bank/movimenti", code=303)
        if path == "/logout":
            auth.log_out()
            return redirect(world_url)
        if path in ("/", "/login"):
            return redirect(launcher if auth.current_account_id() is None else "/bank/movimenti")
        if not path.startswith(ALLOWED_PREFIXES):
            abort(404)
        if path.startswith("/bank"):
            from flask import session as client_session
            issued_at = client_session.get("bank_production_issued_at")
            now = int(time.time())
            with SessionFactory() as db:
                account = auth.load_current_account(db)
                valid = (account is not None
                         and not account.username.lower().startswith("stage-")
                         and account.status == "ACTIVE"
                         and type(issued_at) is int and 0 <= now-issued_at < 28800)
            if not valid:
                auth.log_out()
                if request.method in WRITE_METHODS:
                    abort(401)
                return redirect(launcher, code=303)

    @app.after_request
    def production_persistence(response):
        response.headers["X-RFBank-Environment"] = "RFONE_PRODUCTION"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self' 'unsafe-inline' data: blob:; connect-src 'self'; "
            "form-action 'self'; frame-ancestors 'none'")
        if (getattr(g,'bank_write',False) and response.status_code<400 and not state.get('failed') and g.bank_before!=generation()):
            try:
                checkpoint()
            except Exception:
                state['failed']=True
                log.exception("BANK_STATE_NOT_PERSISTED")
                return Response("Salvataggio non riuscito nello storage di staging: i dati non sono "
                                "stati resi persistenti. Non proseguire e segnalarlo.", 503,
                                {"Cache-Control": "no-store"})
        return response

    app.extensions["rfone_bank_production"] = {"checkpoint": checkpoint, "boot_counts": boot_counts,
                                       "db_path": str(db_path), "state": state}
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    env = os.environ
    store = S3StateStore(env["BANK_PRODUCTION_STATE_BUCKET"],
                         env.get("BANK_PRODUCTION_STATE_KEY", "bank-production/private/state.sqlite3"),
                         env.get("BANK_PRODUCTION_HISTORY_PREFIX", "bank-production/private/history/"))
    app = build_app(store=store, data_dir=Path(env.get("BANK_PRODUCTION_DATA_DIR", "/data")),
                    flask_secret=env["BANK_PRODUCTION_FLASK_SECRET"], sso_secret=env["BANK_PRODUCTION_SSO_SECRET"],
                    world_url=env["BANK_PRODUCTION_WEB_URL"])
    for name in ("BANK_PRODUCTION_FLASK_SECRET", "BANK_PRODUCTION_SSO_SECRET"):
        os.environ.pop(name, None)
    from waitress import serve
    serve(app, host="0.0.0.0", port=int(env.get("PORT", "8080")), threads=4)


if __name__ == "__main__":
    main()
