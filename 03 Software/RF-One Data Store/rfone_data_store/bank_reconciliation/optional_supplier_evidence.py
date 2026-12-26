"""Optional supplier evidence for Bank unknown-WHO review.

This module is Bank-owned and has NO import of Purchasing, Supplier models,
invoice reader, or other optional product. Pass an authenticated supplier
lookup callback only when Purchasing has been licensed/connected. Bank's own
WHO resolution MUST run first; evidence from suppliers never chooses WHO/WHY.
"""
from __future__ import annotations
from typing import Callable, Any


def for_unknown_who(*, descriptor: str, bank_who_resolved: bool,
                    supplier_lookup: Callable[[str], dict] | None = None) -> dict:
    """Return optional supplier hints; never mutate, default to no provider."""
    if bank_who_resolved:
        return {"status": "BANK_WHO_ALREADY_KNOWN", "candidates": [],
                "accounting_decision": False}
    if supplier_lookup is None:
        return {"status": "PURCHASING_UNAVAILABLE", "candidates": [],
                "accounting_decision": False}
    try:
        result = supplier_lookup(descriptor)
        if not isinstance(result, dict):
            raise ValueError("Supplier provider returned an invalid result.")
        hints = result.get("candidates", [])
        if not isinstance(hints, list):
            raise ValueError("Supplier candidates must be a list.")
        return {"status": "SUPPLIER_EVIDENCE_AVAILABLE", "candidates": hints[:30],
                "accounting_decision": False}
    except Exception:
        # Optional module failures must never break standalone Bank operations.
        # No raw exceptions or credentials are returned in an API response.
        return {"status": "PURCHASING_UNAVAILABLE", "candidates": [],
                "accounting_decision": False}
