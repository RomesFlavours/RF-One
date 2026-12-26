"""Conservative WHY suggestions for recurring, identifiable vendors.

Never confirms an accounting movement. The caller persists proposals as
NEEDS_HUMAN_REVIEW and preserves every prior manual decision.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from collections.abc import Collection, Mapping


def _norm(raw: str | None) -> str:
    raw = unicodedata.normalize('NFKD', raw or '')
    return re.sub(r'\s+', ' ', ''.join(c for c in raw if not unicodedata.combining(c)).upper()).strip()


@dataclass(frozen=True)
class WhyProposal:
    reason_id: int
    evidence: str
    needs_human_review: bool = True


def same_payment_confirmed_why(confirmed_ids: Collection[int],
                               active_reason_ids: Collection[int]) -> WhyProposal | None:
    """Only one explicitly confirmed WHY for the same structured payment identity.

    Ambiguous or inactive historical decisions do not provide evidence.
    """
    confirmed = set(confirmed_ids)
    valid = set(active_reason_ids)
    if len(confirmed) != 1 or not confirmed <= valid:
        return None
    return WhyProposal(next(iter(confirmed)), 'confirmed same-payment history')


def semantic_vendor_hint(*, who_name: str | None, description: str | None,
                         is_outgoing: bool, active_code_ids: Mapping[str, int],
                         has_conflicting_confirmed_purposes: bool = False) -> WhyProposal | None:
    """Fallback ONLY as a proposal. Requires matching WHO, bank text and catalog.

    These vendor profiles are not confirmation, not generic assumptions about
    every transaction bearing the vendor name, and never create a new WHY.
    """
    if not is_outgoing or has_conflicting_confirmed_purposes:
        return None
    who, desc = _norm(who_name), _norm(description)
    profiles = (
        (lambda w: w.startswith('GORDON FOOD'),
         re.compile(r'\bGORDON FOOD\b'), 'FOOD_PURCHASES', 'Gordon Food vendor profile'),
        (lambda w: w in ('OPENTABLE', 'OPEN TABLE'),
         re.compile(r'\bOPEN\s?TABLE\b'), 'SOFTWARE_POS_TECHNOLOGY', 'OpenTable vendor profile'),
    )
    for matches_who, description_re, code, evidence in profiles:
        if matches_who(who) and description_re.search(desc):
            reason = active_code_ids.get(code)
            if reason is not None:
                return WhyProposal(reason, evidence)
    return None
