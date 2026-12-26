"""Zelle-only payroll/1099 decision from the existing ADP enrichment archive.

No ADP import, compensation, global classification, or accounting export code is
modified or invoked. The saved ADP reports are read-only evidence. WHY IDs are
resolved through the dedicated Bank Zelle purpose mapping stored as DATA.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
import json
import re
import unicodedata

from sqlalchemy import text


PURPOSE_EMPLOYEE = "ADP_EMPLOYEE"
PURPOSE_NON_ADP = "NOT_IN_ADP_1099"


def normalize_name(value: object) -> str:
    s = unicodedata.normalize("NFKD", str(value or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^A-Z0-9]+", " ", s.upper()).strip()
    parts = [p for p in s.split() if p not in ("MR", "MRS", "MS")]
    # Ordering can differ between bank and payroll (LAST FIRST/FIRST LAST).
    return " ".join(sorted(parts))


def zelle_pay_memo(value: object) -> bool:
    memo = " ".join(str(value or "").upper().split())
    if re.search(r"\b(TIP|TIPS|REFUND|REVERSAL|REIMBURSEMENT)\b", memo):
        return False
    return bool(re.search(r"\bPAY$", memo))


def _iso_date(value):
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


class ZelleADPIndex:
    """Immutable, coverage-aware snapshot constructed from saved ADP reports."""
    def __init__(self, person_dates, coverage_start, coverage_end, mapped_ids):
        self.person_dates = person_dates
        self.coverage_start = coverage_start
        self.coverage_end = coverage_end
        self.mapped_ids = mapped_ids

    @classmethod
    def load(cls, db):
        # Identity / active payroll roster is NOT inferred from a global
        # employee table: it comes exclusively from the acquired ADP files.
        names = defaultdict(set)
        all_days = set()
        reports = db.execute(text(
            "SELECT parsed_json FROM bank_enrichment_files WHERE kind='adp'"
        )).all()
        for (raw,) in reports:
            data = json.loads(raw or "{}")
            for line in data.get("lines", []):
                if line.get("is_void"):
                    continue
                name = normalize_name(line.get("name"))
                when = _iso_date(line.get("check_date"))
                if name and when:
                    names[name].add(when)
                    all_days.add(when)
        bounds = (min(all_days), max(all_days)) if all_days else (None, None)

        try:
            data = db.execute(text("""
                SELECT z.purpose, z.transaction_reason_id
                FROM bank_zelle_pay_purpose_mapping z
                JOIN bank_transaction_reasons r ON r.id = z.transaction_reason_id
                WHERE r.status = 'ACTIVE'
            """)).all()
        except Exception as exc:
            # Missing a migration/mapping is a configuration error; never
            # quietly classify a payment with arbitrary WHO or WHY IDs.
            if "no such table" in str(exc).lower():
                data = []
            else:
                raise
        by_type = {purpose: reason for purpose, reason in data}
        return cls({n: tuple(sorted(days)) for n, days in names.items()},
                   bounds[0], bounds[1], by_type)

    def decide(self, *, recipient, memo, transaction_date):
        """Return (existing WHY id, evidence) or None, but only for Zelle Pay.

        The bank's posting date is authoritative. The rule is evaluated at
        posting date + 7 calendar days, against the saved ADP employee roster.

        If the ADP archive does not cover that cutoff, leave the WHY
        unresolved rather than declaring 1099 from missing input data.
        """
        if not zelle_pay_memo(memo):
            return None
        paid_on = _iso_date(transaction_date)
        if paid_on is None:
            return None
        reference = paid_on + timedelta(days=7)
        if (self.coverage_start is None or self.coverage_end is None
                or reference < self.coverage_start
                or reference > self.coverage_end):
            return None
        key = normalize_name(recipient)
        if not key:
            return None
        dates = self.person_dates.get(key, ())
        # A person is on ADP at the reference date if their pay history
        # already began and has not ended by that date (7-day grace after
        # the final recorded payroll check). This is a Zelle-specific policy,
        # not a legal determination of employment status.
        present = bool(dates and dates[0] <= reference <= dates[-1] + timedelta(days=7))
        kind = PURPOSE_EMPLOYEE if present else PURPOSE_NON_ADP
        reason_id = self.mapped_ids.get(kind)
        if not reason_id:
            return None
        note = ("ADP roster present" if present else "ADP roster absent")
        return (reason_id,
                f"Zelle Pay: {note} at bank date +7 ({reference.isoformat()}); "
                "ADP sources only; requires Bank consolidation")
