"""Record joint-employer confirmations made outside RF-One."""

from __future__ import annotations

import argparse
import os
from datetime import date

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import models as m
from ..database import create_configured_engine


def groups_in_window(session: Session, first: date, last: date) -> list[m.JointEmploymentGroup]:
    return list(session.scalars(select(m.JointEmploymentGroup).where(
        m.JointEmploymentGroup.effective_from <= last,
        or_(m.JointEmploymentGroup.effective_until.is_(None),
            m.JointEmploymentGroup.effective_until > first),
    )))


def confirm_group(
    session: Session, *, employee_id: int, entity_ids: list[int],
    effective_from: date, effective_until: date | None, confirmed_by: str,
) -> m.JointEmploymentGroup:
    entity_ids = sorted(set(entity_ids))
    if len(entity_ids) < 2 or not confirmed_by.strip():
        raise ValueError("Confirmation requires at least two Legal Entities and a confirming actor.")
    if effective_until is not None and effective_until <= effective_from:
        raise ValueError("The exclusive end date must follow the start date.")
    employee = session.scalar(select(m.Employee).where(m.Employee.id == employee_id).with_for_update())
    if employee is None:
        raise ValueError("Registry Employee does not exist.")
    if set(session.scalars(select(m.LegalEntity.id).where(m.LegalEntity.id.in_(entity_ids)))) != set(entity_ids):
        raise ValueError("Every Legal Entity must exist.")
    overlapping = select(m.JointEmploymentGroup.id).where(
        m.JointEmploymentGroup.employee_id == employee_id,
        or_(m.JointEmploymentGroup.effective_until.is_(None),
            m.JointEmploymentGroup.effective_until > effective_from),
    )
    if effective_until is not None:
        overlapping = overlapping.where(m.JointEmploymentGroup.effective_from < effective_until)
    if session.scalar(overlapping.limit(1)) is not None:
        raise ValueError("This Employee already has a confirmed group overlapping those dates.")
    group = m.JointEmploymentGroup(
        employee_id=employee_id, effective_from=effective_from, effective_until=effective_until,
        confirmed_by=confirmed_by.strip(),
        members=[m.JointEmploymentMember(legal_entity_id=entity_id) for entity_id in entity_ids],
    )
    session.add(group)
    session.flush()
    return group


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="List recorded confirmations.")
    confirm = actions.add_parser("confirm", help="Record an explicit confirmation for an employee.")
    confirm.add_argument("--employee-id", required=True, type=int)
    confirm.add_argument("--entity-id", required=True, type=int, action="append", dest="entity_ids")
    confirm.add_argument("--effective-from", required=True, type=date.fromisoformat)
    confirm.add_argument("--effective-until", type=date.fromisoformat)
    confirm.add_argument("--confirmed-by", required=True)
    close = actions.add_parser("close", help="Set the exclusive end date of an open confirmation.")
    close.add_argument("--group-id", required=True, type=int)
    close.add_argument("--effective-until", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    url = os.environ.get("RFONE_DATABASE_URL")
    if not url:
        parser.error("Set RFONE_DATABASE_URL explicitly.")
    engine = create_configured_engine(url)
    try:
        with Session(engine) as session, session.begin():
            if args.action == "list":
                for group in session.scalars(select(m.JointEmploymentGroup).order_by(m.JointEmploymentGroup.id)):
                    entities = ", ".join(str(member.legal_entity_id) for member in group.members)
                    print(f"{group.id}: employee {group.employee_id}, entities {entities}, "
                          f"{group.effective_from} through {group.effective_until or 'open'} (exclusive), "
                          f"confirmed by {group.confirmed_by}")
            elif args.action == "confirm":
                options = vars(args).copy()
                del options["action"]
                print(f"Confirmed group {confirm_group(session, **options).id}")
            else:
                group = session.get(m.JointEmploymentGroup, args.group_id, with_for_update=True)
                if group is None or group.effective_until is not None or args.effective_until <= group.effective_from:
                    raise ValueError("Closing requires an open group and an end date after its start.")
                group.effective_until = args.effective_until
                print(f"Closed group {group.id} effective {group.effective_until}")
    except ValueError as exc:
        parser.error(str(exc))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
