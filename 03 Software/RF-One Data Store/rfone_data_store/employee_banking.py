"""Registry banking data. Encryption and audit are centralized here, no payment API."""
from __future__ import annotations

import json
import os
import re
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select

from . import employee_directory as directory, models as m

KEY_ENV = "RFONE_EMPLOYEE_BANKING_KEY"
FIELDS = ("routing_number", "account_number", "account_type", "zelle_registration")


class BankingUnavailable(RuntimeError):
    """A safe, value-free error; never fall back to plaintext."""


def _cipher():
    try:
        return Fernet(os.environ.get(KEY_ENV, "").encode("ascii"))
    except (ValueError, UnicodeError):
        raise BankingUnavailable("Banking information is unavailable. Contact the administrator.") from None


def _record(db, employee_id):
    return db.scalar(select(m.EmployeeBankingInformation).where(
        m.EmployeeBankingInformation.employee_id == employee_id))


def _read(record, cipher):
    if record is None:
        return {}
    try:
        payload = json.loads(cipher.decrypt(record.ciphertext))
        if payload.pop("record_key") != record.record_key or set(payload) - set(FIELDS):
            raise ValueError
        if any(not isinstance(value, str) for value in payload.values()):
            raise ValueError
        return payload
    except (InvalidToken, ValueError, TypeError, KeyError, AttributeError):
        raise BankingUnavailable("Banking information is unavailable. Contact the administrator.") from None


def summary(db, employee_id):
    """Only a masked projection is returned to the Web/Registry layer."""
    values = _read(_record(db, employee_id), _cipher())
    return {
        "routing_number": _mask(values.get("routing_number")),
        "account_number": _mask(values.get("account_number")),
        "zelle_registration": _mask(values.get("zelle_registration")),
        "account_type": values.get("account_type"),
    }


def _mask(value):
    if not value:
        return None
    # Do not expose a complete unusually short identifier.
    return "••••" + (value[-4:] if len(value) > 4 else "")


def save(db, employee_id, actor_id, *, routing_number="", account_number="", account_type="", zelle_registration="", clear=False):
    """Caller must hold the canonical Employee row lock and enforce authorization.

    Blank input preserves the stored field. Clear is a separate explicit operation.
    Only the caller commits; encrypted values and the audit share its transaction.
    """
    if db.scalar(select(m.Employee.active).where(m.Employee.id == employee_id).with_for_update()) is False:
        raise ValueError("Banking information is unavailable for dismissed employees.")
    cipher = _cipher()
    record = _record(db, employee_id)
    before = _read(record, cipher)
    if clear:
        after = {}
    else:
        after = before.copy()
        routing_number = routing_number.strip()
        account_number = account_number.strip()
        if routing_number and not re.fullmatch(r"[0-9]{9}", routing_number):
            raise ValueError("Enter a nine-digit Routing Number.")
        if account_number and not re.fullmatch(r"[0-9A-Za-z]{1,34}", account_number):
            raise ValueError("Enter a valid Account Number (letters or digits).")
        if account_type and account_type not in ("CHECKING", "SAVINGS"):
            raise ValueError("Choose Checking or Savings.")
        zelle_registration = zelle_registration.strip()
        if zelle_registration:
            email = re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", zelle_registration)
            phone = re.fullmatch(r"(?:\+?1)?[0-9]{10}", re.sub(r"[ ().-]", "", zelle_registration))
            if len(zelle_registration) > 254 or not (email or phone):
                raise ValueError("Enter the email or US mobile number registered with Zelle.")
        after.update({key: value for key, value in zip(FIELDS, (routing_number, account_number, account_type, zelle_registration)) if value})
    changed = [key for key in FIELDS if before.get(key) != after.get(key)]
    if not changed:
        return False
    if not after:
        db.delete(record)
    else:
        if record is None:
            record = m.EmployeeBankingInformation(employee_id=employee_id, record_key=str(uuid4()))
            db.add(record)
        record.ciphertext = cipher.encrypt(json.dumps(
            {**after, "record_key": record.record_key}, separators=(",", ":")).encode("utf-8"))
    directory._event(db, "BANKING_INFORMATION_CHANGED", employee_id=employee_id,
                     account_id=actor_id, details={"changed_fields": changed, "cleared": clear})
    db.flush()
    return True
