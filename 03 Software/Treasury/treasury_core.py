"""RF-Treasury domain core — provider-neutral, no external money movement.

V1 safety baseline: requests and approvals are represented explicitly.
NO code here submits bank transfers.  Persist records with an atomic repository
implementation before production/staging usage.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from enum import Enum
from hashlib import sha256
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4


class TreasuryError(ValueError):
    pass


class Status(str, Enum):
    REQUESTED = "REQUESTED"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    EXECUTING = "EXECUTING"
    SUBMITTED = "SUBMITTED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    REVERSED = "REVERSED"


@dataclass(frozen=True)
class PaymentRequest:
    id: str
    source_module: str
    source_reference: str
    payer_company_id: str
    beneficiary_reference: str
    amount: Decimal
    currency: str
    purpose: str
    requested_by: str
    status: Status
    version: int = 1
    approved_by: Optional[str] = None
    connector_code: Optional[str] = None
    provider_transaction_id: Optional[str] = None
    provider_status: Optional[str] = None


@dataclass(frozen=True)
class AuditEvent:
    request_id: str
    action: str
    actor: str
    timestamp_utc: str
    previous_status: Optional[str]
    new_status: str
    reason: str = ""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_money(amount: str, currency: str = "USD") -> Decimal:
    if currency != "USD":
        raise TreasuryError("V1 accepts USD only")
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, TypeError):
        raise TreasuryError("Invalid amount") from None
    if not value.is_finite() or value <= 0 or value != value.quantize(Decimal("0.01")):
        raise TreasuryError("Amount must be positive with at most two decimal places")
    return value


def unique_source_key(company_id: str, source_module: str, source_reference: str) -> str:
    """Persist this unique key in the database; never use recipient/amount as the key."""
    if not all((company_id, source_module, source_reference)):
        raise TreasuryError("Missing unique source identity")
    return sha256("\x1f".join((company_id, source_module, source_reference)).encode()).hexdigest()


def make_request(*, source_module: str, source_reference: str, payer_company_id: str,
                 beneficiary_reference: str, amount: str, purpose: str,
                 requested_by: str, currency: str = "USD") -> tuple[PaymentRequest, AuditEvent]:
    fields = (source_module, source_reference, payer_company_id,
              beneficiary_reference, purpose, requested_by)
    if any(not x or not str(x).strip() for x in fields):
        raise TreasuryError("All request identity, beneficiary and purpose fields required")
    normalized = normalize_money(amount, currency)
    p = PaymentRequest(id=str(uuid4()), source_module=source_module,
                       source_reference=source_reference, payer_company_id=payer_company_id,
                       beneficiary_reference=beneficiary_reference, amount=normalized,
                       currency=currency, purpose=purpose, requested_by=requested_by,
                       status=Status.PENDING_APPROVAL)
    return p, AuditEvent(p.id, "CREATE", requested_by, _utcnow(), None, p.status.value)


def transition(p: PaymentRequest, *, action: str, actor: str, permission: str,
               reason: str = "") -> tuple[PaymentRequest, AuditEvent]:
    """Permission comes from server-side authorization, never from request JSON."""
    if not actor:
        raise TreasuryError("Actor required")
    transitions = {
        "APPROVE": (Status.PENDING_APPROVAL, Status.APPROVED, "TREASURY_APPROVE"),
        "REJECT": (Status.PENDING_APPROVAL, Status.REJECTED, "TREASURY_APPROVE"),
        "CANCEL": (Status.PENDING_APPROVAL, Status.CANCELLED, "TREASURY_REQUEST"),
        "START_EXECUTION": (Status.APPROVED, Status.EXECUTING, "TREASURY_EXECUTE"),
    }
    if action not in transitions:
        raise TreasuryError("Unsupported action")
    expected, target, required_permission = transitions[action]
    if permission != required_permission:
        raise TreasuryError("Treasury permission required")
    if p.status != expected:
        raise TreasuryError("Invalid state transition")
    if action == "APPROVE" and p.requested_by == actor:
        raise TreasuryError("Requester cannot approve their own payment")
    if action == "CANCEL" and p.requested_by != actor:
        raise TreasuryError("Only requester can cancel; Treasury approver may reject")
    if action == "REJECT" and not reason.strip():
        raise TreasuryError("Rejection reason required")
    new = replace(p, status=target, approved_by=actor if action == "APPROVE" else p.approved_by,
                  version=p.version + 1)
    return new, AuditEvent(p.id, action, actor, _utcnow(), p.status.value, target.value, reason)


def observe_provider(p: PaymentRequest, *, provider_status: str,
                     provider_transaction_id: str, actor: str) -> tuple[PaymentRequest, AuditEvent]:
    """Read-only outcome application; cannot itself submit a payment to Mercury."""
    if p.status not in (Status.EXECUTING, Status.SUBMITTED, Status.COMPLETED):
        raise TreasuryError("Payment not executing")
    if not provider_transaction_id:
        raise TreasuryError("Missing transaction evidence")
    if p.provider_transaction_id and p.provider_transaction_id != provider_transaction_id:
        raise TreasuryError("Provider transaction identity conflict")
    mapping = {
        "pending": Status.SUBMITTED, "sent": Status.SUBMITTED,
        "completed": Status.COMPLETED, "failed": Status.FAILED,
        "cancelled": Status.FAILED, "reversed": Status.REVERSED,
        "blocked": Status.REVIEW_REQUIRED,
    }
    if provider_status not in mapping:
        raise TreasuryError("Unknown provider status; manual review required")
    target = mapping[provider_status]
    if p.status == Status.COMPLETED and target != Status.REVERSED:
        raise TreasuryError("Completed payment cannot be silently reopened")
    new = replace(p, status=target, provider_transaction_id=provider_transaction_id,
                  provider_status=provider_status, version=p.version + 1)
    return new, AuditEvent(p.id, "OBSERVE_PROVIDER", actor, _utcnow(), p.status.value, target.value)
