"""RF1 World -> Bank short-lived, single-use staging login tickets.

Only a stage Registry-authenticated *owner* with explicit BANK domain access may
issue a ticket. The receive-side must consume it atomically before creating a
Bank-local staging session; this is an auxiliary identity, NOT an AWS secret and
NOT an RF1 production login. Never trust roles supplied by browser fields.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

ISSUER = "rfone-staging-world"
AUDIENCE = "rfone-staging-bank"
SALT = "rfone-bank-stage-world-sso-v2"
MAX_AGE = 90


@dataclass(frozen=True)
class AuthorizedOwner:
    username: str
    owner: bool
    bank_enabled: bool
    account_active: bool


def issue(secret: str, account: AuthorizedOwner) -> str:
    if len(secret) < 32:
        raise RuntimeError("Stage-only SSO signing secret not configured")
    if not isinstance(account, AuthorizedOwner) or not all(
        (account.owner, account.bank_enabled, account.account_active)
    ):
        raise PermissionError("RF1 World owner with Bank access required")
    if not account.username.startswith("stage-"):
        raise PermissionError("Only isolated stage identities allowed")
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": account.username,
              "nonce": secrets.token_hex(24), "purpose": "launch"}
    return URLSafeTimedSerializer(secret, salt=SALT).dumps(claims)


def verify(secret: str, token: str, expected_username: str) -> dict:
    if len(secret) < 32 or not token or not expected_username.startswith("stage-"):
        raise PermissionError("Invalid stage authentication parameters")
    try:
        data = URLSafeTimedSerializer(secret, salt=SALT).loads(token, max_age=MAX_AGE)
    except (BadSignature, SignatureExpired) as exc:
        raise PermissionError("Invalid or expired launch ticket") from exc
    if not isinstance(data, dict) or (
        data.get("iss") != ISSUER or data.get("aud") != AUDIENCE
        or data.get("sub") != expected_username
        or data.get("purpose") != "launch"
        or not isinstance(data.get("nonce"), str)
        or len(data["nonce"]) != 48
        or any(c not in "0123456789abcdef" for c in data["nonce"])
    ):
        raise PermissionError("Ticket identity mismatch")
    return data


def prepare_nonce_table(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS stage_bank_used_tickets (
        nonce_sha256 TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        used_at_utc TEXT NOT NULL
    )""")


def consume(db: sqlite3.Connection, secret: str, ticket: str, expected_username: str) -> str:
    """Commit replay prevention before issuing an authenticated Bank session.

    Caller must use a writable isolated Bank SQLite connection with a durable
    checkpoint and fail closed if that checkpoint does not succeed.
    """
    claims = verify(secret, ticket, expected_username)
    digest = hashlib.sha256(claims["nonce"].encode("ascii")).hexdigest()
    prepare_nonce_table(db)
    try:
        db.execute("INSERT INTO stage_bank_used_tickets(nonce_sha256,username,used_at_utc) VALUES(?,?,?)",
                   (digest, expected_username, datetime.now(timezone.utc).isoformat()))
        db.commit()
    except sqlite3.IntegrityError as exc:
        db.rollback()
        raise PermissionError("Launch ticket already used") from exc
    return expected_username
