"""Short-lived production SSO: RF-One Web -> isolated RF Bank.

The origin signs a one-time ticket only after authenticating the real RF-One
account and validating BANK domain access. The Bank service consumes the
ticket atomically in its own private SQLite state. No password is copied.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer


ISSUER = "rfone-production-web"
AUDIENCE = "rfone-production-bank"
SALT = "rfone-bank-production-sso-v1"
MAX_AGE_SECONDS = 90


@dataclass(frozen=True)
class AuthorizedBankUser:
    username: str
    display_name: str
    source_account_id: int
    bank_enabled: bool
    account_active: bool


def _username(value: str) -> bool:
    return (isinstance(value, str) and 2 <= len(value) <= 128
            and not value.lower().startswith("stage-")
            and all(x not in value for x in ("\x00", "\r", "\n")))


def issue(secret: str, user: AuthorizedBankUser) -> str:
    if len(secret or "") < 32:
        raise RuntimeError("Production Bank SSO is not configured")
    if not isinstance(user, AuthorizedBankUser) or not (
            user.bank_enabled and user.account_active
            and _username(user.username)
            and type(user.source_account_id) is int and user.source_account_id > 0):
        raise PermissionError("Active RF-One account with Bank access required")
    name = str(user.display_name or user.username).strip()[:200]
    return URLSafeTimedSerializer(secret, salt=SALT).dumps({
        "iss": ISSUER, "aud": AUDIENCE,
        "sub": user.username,
        "display_name": name,
        "source_account_id": user.source_account_id,
        "nonce": secrets.token_hex(24),
        "purpose": "launch",
    })


def verify(secret: str, token: str) -> AuthorizedBankUser:
    if len(secret or "") < 32 or not token or len(token) > 6000:
        raise PermissionError("Missing or invalid Bank SSO token")
    try:
        value = URLSafeTimedSerializer(secret, salt=SALT).loads(
            token, max_age=MAX_AGE_SECONDS)
    except (BadSignature, SignatureExpired, ValueError) as exc:
        raise PermissionError("Invalid or expired Bank SSO token") from exc
    if not isinstance(value, dict) or (
            value.get("iss") != ISSUER or value.get("aud") != AUDIENCE
            or value.get("purpose") != "launch"
            or not _username(value.get("sub"))
            or not isinstance(value.get("nonce"), str)
            or len(value["nonce"]) != 48
            or any(ch not in "0123456789abcdef" for ch in value["nonce"])
            or type(value.get("source_account_id")) is not int
            or value["source_account_id"] <= 0):
        raise PermissionError("Unexpected Bank SSO identity")
    name = value.get("display_name")
    if not isinstance(name, str) or len(name) > 200:
        raise PermissionError("Invalid Bank display name")
    return AuthorizedBankUser(
        username=value["sub"], display_name=name,
        source_account_id=value["source_account_id"],
        bank_enabled=True, account_active=True,
    )


def consume(db: sqlite3.Connection, secret: str, token: str) -> AuthorizedBankUser:
    identity = verify(secret, token)
    claims = URLSafeTimedSerializer(secret, salt=SALT).loads(
        token, max_age=MAX_AGE_SECONDS)
    digest = hashlib.sha256(claims["nonce"].encode("ascii")).hexdigest()
    db.execute("""CREATE TABLE IF NOT EXISTS production_bank_used_tickets(
        nonce_sha256 TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        source_account_id INTEGER NOT NULL,
        consumed_at_utc TEXT NOT NULL
    )""")
    try:
        db.execute("""INSERT INTO production_bank_used_tickets
          (nonce_sha256,username,source_account_id,consumed_at_utc)
          VALUES (?,?,?,?)""", (
            digest, identity.username, identity.source_account_id,
            datetime.now(timezone.utc).isoformat()))
        db.commit()
    except sqlite3.IntegrityError as exc:
        db.rollback()
        raise PermissionError("Bank SSO ticket has already been used") from exc
    return identity
