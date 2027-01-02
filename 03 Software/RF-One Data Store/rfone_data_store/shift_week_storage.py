"""Durable, auditable Shift weekly drafts and consolidated schedules.

A schedule is strictly scoped to a canonical Location, FOH/BOH, and
Friday-start workweek. The immutable revision log records every save.
The browser-local cache is recovery only; management authorization lives
in the RF-One Web routes.
"""
from __future__ import annotations
from datetime import date, datetime
from sqlalchemy import CheckConstraint, Column, Date, DateTime, ForeignKey, Integer, JSON, String, UniqueConstraint, func, select
from .models import Base

class ShiftWeek(Base):
    __tablename__ = "rfone_shift_weeks"
    __table_args__ = (
        UniqueConstraint("location_id","area","week_start",name="uq_rfone_shift_week_location_area_start"),
        CheckConstraint("area IN ('FOH','BOH')", name="ck_rfone_shift_week_area"),
        CheckConstraint("version >= 1", name="ck_rfone_shift_week_version"),
    )
    id=Column(Integer,primary_key=True)
    location_id=Column(Integer,ForeignKey("locations.id",ondelete="CASCADE"),nullable=False)
    area=Column(String(3),nullable=False)
    week_start=Column(Date,nullable=False)
    version=Column(Integer,nullable=False,default=1)
    status=Column(String(20),nullable=False,default="DRAFT")
    snapshot=Column(JSON,nullable=False)
    updated_by=Column(Integer,ForeignKey("rfone_accounts.id"),nullable=False)
    updated_at=Column(DateTime(timezone=True),nullable=False,server_default=func.now())

class ShiftWeekRevision(Base):
    __tablename__ = "rfone_shift_week_revisions"
    __table_args__ = (
        UniqueConstraint("week_id","version",name="uq_rfone_shift_week_revision"),
        CheckConstraint("action IN ('SAVE_DRAFT','CONSOLIDATE')",name="ck_rfone_shift_revision_action"),
    )
    id=Column(Integer,primary_key=True)
    week_id=Column(Integer,ForeignKey("rfone_shift_weeks.id",ondelete="CASCADE"),nullable=False)
    version=Column(Integer,nullable=False)
    action=Column(String(20),nullable=False)
    snapshot=Column(JSON,nullable=False)
    actor_id=Column(Integer,ForeignKey("rfone_accounts.id"),nullable=False)
    created_at=Column(DateTime(timezone=True),nullable=False,server_default=func.now())


class ShiftInputError(ValueError):
    pass


def validate_snapshot(raw, allowed_ids):
    """Closed list of currently authorized staff IDs, no guessed assignments."""
    if not isinstance(raw,dict) or set(raw)!={"ids","shifts"}:
        raise ShiftInputError("Invalid weekly Shift payload.")
    ids=raw["ids"]; weekly=raw["shifts"]
    if not isinstance(ids,list) or not isinstance(weekly,list) or len(ids)!=len(weekly) or len(ids)>300:
        raise ShiftInputError("Invalid Shift roster.")
    if any(type(i) is not int or i <= 0 for i in ids) or len(set(ids))!=len(ids):
        raise ShiftInputError("Invalid employee identities.")
    if not set(ids).issubset(set(allowed_ids)):
        raise ShiftInputError("Roster changed. Reload Shift before saving.")
    normalized=[]
    for employee_days in weekly:
        if not isinstance(employee_days,list) or len(employee_days)!=7:
            raise ShiftInputError("A Shift week must have seven days.")
        days=[]
        for day in employee_days:
            if not isinstance(day,list) or len(day)>2:
                raise ShiftInputError("A day can have up to two shifts.")
            segments=[]
            for shift in day:
                if not isinstance(shift,list) or len(shift)!=2:
                    raise ShiftInputError("Each shift must have start and end times.")
                start,end=shift
                if (type(start) is not int or type(end) is not int
                    or not -48 <= start < end <= 96):
                    raise ShiftInputError("Complete every shift with a valid start before end.")
                segments.append([start,end])
            if len(segments)==2 and segments[0][1]>segments[1][0]:
                raise ShiftInputError("Overlapping shifts for one employee on one day.")
            days.append(segments)
        normalized.append(days)
    return {"ids":list(ids),"shifts":normalized}


def current(db,location_id,area,week_start):
    return db.scalar(select(ShiftWeek).where(
        ShiftWeek.location_id==location_id,ShiftWeek.area==area,
        ShiftWeek.week_start==week_start))


class ShiftConflict(RuntimeError):
    pass


def save(db,*,location_id,area,week_start,actor_id,expected_version,snapshot,action):
    """Caller must authorize the site/department and commit the transaction.

    A stale browser gets 409, never overwrites a colleague's changes.
    New snapshot and immutable audit revision commit atomically.
    """
    if area not in ("FOH","BOH") or not isinstance(week_start,date) or week_start.weekday()!=4:
        raise ShiftInputError("Invalid Shift week or department.")
    if action not in ("SAVE_DRAFT","CONSOLIDATE"):
        raise ShiftInputError("Invalid save operation.")
    if expected_version is not None and (type(expected_version) is not int or expected_version<1):
        raise ShiftInputError("Invalid expected version.")
    head=db.scalar(select(ShiftWeek).where(
        ShiftWeek.location_id==location_id,ShiftWeek.area==area,
        ShiftWeek.week_start==week_start).with_for_update())
    current_version=head.version if head else None
    if expected_version!=current_version:
        raise ShiftConflict("Another manager has saved this week. Reload the consolidated schedule before retrying.")
    new_version=1 if head is None else head.version+1
    if head is None:
        head=ShiftWeek(location_id=location_id,area=area,
            week_start=week_start,version=new_version,
            snapshot=snapshot,status="DRAFT",updated_by=actor_id)
        db.add(head);db.flush()
    else:
        head.version=new_version
        head.snapshot=snapshot
        head.updated_by=actor_id
        head.updated_at=func.now()
    head.status="CONSOLIDATED" if action=="CONSOLIDATE" else "DRAFT"
    db.add(ShiftWeekRevision(week_id=head.id,version=new_version,
        action=action,snapshot=snapshot,actor_id=actor_id))
    db.flush()
    return head
