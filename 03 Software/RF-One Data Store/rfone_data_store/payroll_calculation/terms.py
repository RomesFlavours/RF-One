"""Effective-dated terms. Dates are UTC business-date labels, end exclusive."""
from datetime import datetime, timezone
import re

from sqlalchemy import select

from .. import employee_directory, models as m


def lock_entity(db, entity_id):
    entity = db.scalar(select(m.LegalEntity).where(
        m.LegalEntity.id == entity_id
    ).with_for_update())
    if entity is None:
        raise ValueError("Choose a Legal Entity.")
    return entity


def change_term(db, *, employee_id, entity_id, label, basis, amount, start, end,
                actor, note="", previous_id=None, close=False):
    lock_entity(db, entity_id)
    if not employee_id or not db.scalar(employee_directory.canonical_employees().where(
            m.Employee.id == employee_id).with_for_update()):
        raise ValueError("Choose an employee.")
    if not start or (end and end <= start):
        raise ValueError("Check the effective date and exclusive end date.")
    term = m.EmployeeCompensationTerm
    rows = list(db.scalars(select(term).where(
        term.employee_id == employee_id, term.legal_entity_id == entity_id,
    ).with_for_update()))
    previous = next((r for r in rows if r.id == previous_id), None)
    stamp = f"{datetime.now(timezone.utc).isoformat()} · {actor} · {note.strip()}"
    if previous_id or close:
        if not previous or previous.valid_to or previous.valid_from.date() >= start.date():
            raise ValueError("This term changed or the effective date is too early. Refresh its history.")
        label = previous.function_label
    label = " ".join(label.split())
    if not label or len(label) > 255:
        raise ValueError("Enter a function of up to 255 characters.")
    if not close:
        if basis not in ("HOURLY", "SALARIED") or not re.fullmatch(r"[0-9]{1,8}(?:[.][0-9]{1,2})?", amount):
            raise ValueError("Select a basis and enter a dollar amount with at most two decimals.")
        whole, _, fraction = amount.partition(".")
        cents = int(whole) * 100 + int(fraction.ljust(2, "0"))
        if not 0 < cents <= 2147483647:
            raise ValueError("Enter a positive amount within the supported range.")
        for other in rows:
            if other is previous or " ".join(other.function_label.split()).casefold() != label.casefold():
                continue
            if ((not end or other.valid_from.date() < end.date()) and
                    (not other.valid_to or other.valid_to.replace(tzinfo=None) > start.replace(tzinfo=None))):
                raise ValueError("Overlapping term for this function. Use Change on the open term.")
    snapshot = m.ApprovedCompensationSnapshot
    result = m.ApprovedEmployeeCompensationResult
    frozen = select(snapshot.id).join(result, result.snapshot_id == snapshot.id).where(
        snapshot.legal_entity_id == entity_id, result.employee_id == employee_id,
        snapshot.period_end >= start,
    )
    if end and not previous:
        frozen = frozen.where(snapshot.period_start < end)
    if db.scalar(frozen.limit(1)) is not None:
        raise ValueError("This change affects an approved period. Use a documented correction.")
    if previous:
        previous.valid_to = start
        previous.source_note = ((previous.source_note or "") + f"\nClosed {start.date()} · {stamp}").strip()
    if not close:
        db.add(term(employee_id=employee_id, legal_entity_id=entity_id, function_label=label,
                    compensation_basis=basis, valid_from=start, valid_to=end, source_note=stamp,
                    hourly_rate_minor=cents if basis == "HOURLY" else None,
                    salaried_period_amount_minor=cents if basis == "SALARIED" else None))
    db.flush()
