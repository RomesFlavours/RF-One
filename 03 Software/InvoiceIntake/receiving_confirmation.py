"""Purchasing Receiving Mobile: pure, audit-friendly receipt validation.

ACQ-005 vertical slice, deliberately separate from persistence and Bank.
An invoice records what the supplier billed; a receiver explicitly records
what physically arrived. Never auto-accept OCR quantities as actual receipts.

This is intentionally a pure domain function so MyRF/web/tablet can call the
same rule and test it without database writes. The canonical ReceivingRecord /
ReceivingLine write is a separate integration step, pending the existing
order-only evidence constraint and verified RF-One employee authentication.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class ReceiptLine:
    purchase_line_id: int
    description: str
    billed_quantity: Decimal | None
    received_quantity: Decimal
    damaged_quantity: Decimal
    difference: Decimal | None
    status: str
    note: str | None
    damage_photo_reference: str | None


class ReceivingValidationError(ValueError):
    pass


def _qty(value, *, field: str, required: bool = True) -> Decimal | None:
    if value is None or str(value).strip() == "":
        if required:
            raise ReceivingValidationError(f"{field}: explicit quantity required")
        return None
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ReceivingValidationError(f"{field}: invalid quantity") from None
    if not dec.is_finite() or dec < 0 or dec.as_tuple().exponent < -4:
        raise ReceivingValidationError(f"{field}: must be non-negative with up to four decimals")
    return dec


def selectable_invoice_lines(purchase_lines) -> list:
    """Expose actual product rows only; keep fees and zero-quantity rows on invoice."""
    return [
        line for line in purchase_lines
        if line.line_type == "PRODUCT"
        and (line.quantity is None or Decimal(str(line.quantity)) != 0)
    ]


def validate_receipt(purchase_lines, confirmations: list[dict]) -> list[ReceiptLine]:
    """Require one explicit employee confirmation for every physical line.

    Fails closed on duplicate/omitted ids, negative or implausible quantities,
    damaged items without separate photo, and differences without explanation.
    This function does NOT mutate PurchaseDocument, Bank or ReceivingRecord.
    """
    eligible = selectable_invoice_lines(purchase_lines)
    by_id = {int(line.id): line for line in eligible}
    if len(by_id) != len(eligible):
        raise ReceivingValidationError("Invoice contains duplicate purchase line IDs")
    if not by_id:
        raise ReceivingValidationError("Invoice has no physical products to receive")
    actual_ids = [c.get("purchase_line_id") for c in confirmations]
    if any(type(i) is not int for i in actual_ids):
        raise ReceivingValidationError("Invalid receipt line ID")
    if len(actual_ids) != len(set(actual_ids)) or set(actual_ids) != set(by_id):
        raise ReceivingValidationError("Every eligible product must be confirmed exactly once")
    result = []
    for entry in confirmations:
        line_id = entry["purchase_line_id"]
        invoice_line = by_id[line_id]
        received = _qty(entry.get("received_quantity"), field=f"Line {line_id} received")
        damaged = _qty(entry.get("damaged_quantity", "0"), field=f"Line {line_id} damaged")
        if damaged > received:
            raise ReceivingValidationError(f"Line {line_id}: damaged exceeds received")
        photo = (entry.get("damage_photo_reference") or "").strip() or None
        if damaged > 0 and not photo:
            raise ReceivingValidationError(f"Line {line_id}: damage requires its own photo")
        billed = _qty(invoice_line.quantity, field=f"Line {line_id} invoice quantity", required=False)
        difference = None if billed is None else received - billed
        note = (entry.get("note") or "").strip() or None
        if difference is not None and difference != 0 and not note:
            raise ReceivingValidationError(f"Line {line_id}: explain the quantity difference")
        if billed is None:
            status = "INVOICE_QUANTITY_UNKNOWN"
        elif damaged > 0:
            status = "DAMAGED"
        elif difference < 0:
            status = "SHORT"
        elif difference > 0:
            status = "OVER"
        else:
            status = "MATCH"
        result.append(ReceiptLine(
            purchase_line_id=line_id,
            description=invoice_line.raw_description,
            billed_quantity=billed,
            received_quantity=received,
            damaged_quantity=damaged,
            difference=difference,
            status=status,
            note=note,
            damage_photo_reference=photo,
        ))
    return result
