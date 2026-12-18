"""The "two bills" warning (Shelbi, 18 Dec 2026).

Clover Dining (the restaurant's own table map) cannot see a bill the tablet made, so while a table is open on the
tablet a server can open a SECOND bill for it in Dining ("In18 - Main Dining Room"). The one-bill fix covers the
other order of events (the tablet joins a Dining bill that already exists); this covers the rest: every tablet
shows the table with a red "2 bills" mark, the table's own page and the manager's Free this table say who opened
the second bill, when, and for how much. Nothing is blocked and nothing is written to Clover.

Reads: today's Clover orders (`orders_since`, read only, through the restaurant's shared Clover pace), at most once
every READ_EVERY seconds per restaurant for ALL web workers and instances: the turn is one UPDATE on the
restaurant's pos_two_bills row (migration r7t120261218), and the worker that wins it reads Clover and keeps the
answer there. Nobody reads while no tablet table has a bill on Clover. Before the migration is applied, each worker
keeps its own read (same pace, per worker).

No false alarm: a read Clover did not answer changes nothing, and a read older than SHOW_FOR seconds is not shown.
A second bill counts while it is open on Clover: not deleted, and not paid and closed. It stops counting by itself
when it is deleted, paid and closed, moved onto the tablet's bill, or when the tablet's table is closed or freed.

Switched off with RFONE_POS_TWO_BILLS_WARNING=0 (on by default).
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import inspect, select, update
from sqlalchemy.exc import IntegrityError

from .. import models as m
from .models import ASSIGNMENT_OPEN, ORDER_CREATED, PosOrder, PosTableAssignment, PosTwoBills

ENV = "RFONE_POS_TWO_BILLS_WARNING"
READ_EVERY = 60          # seconds between two Clover reads, per restaurant, all workers together
SHOW_FOR = 300           # a read older than this is not shown (Clover unreadable for a while: no warning)
MAX_KEPT = 200           # orders kept from one read (Clover answers at most 200)
_PAID_STATES = ("PAID", "REFUNDED", "CREDITED")

_AVAILABLE: dict[str, bool] = {}
_LOCAL: dict[int, dict] = {}          # per worker, only while the table is not there
_LOCAL_LOCK = threading.Lock()


def enabled() -> bool:
    return os.environ.get(ENV, "").strip() != "0"


def available(db) -> bool:
    """Is the pos_two_bills table there? Read once per database and process (False is read again later)."""
    key = str(db.get_bind().url)
    if not _AVAILABLE.get(key):
        try:
            _AVAILABLE[key] = inspect(db.connection()).has_table("pos_two_bills")
        except Exception:
            db.rollback()
            _AVAILABLE[key] = False
    return _AVAILABLE[key]


def reset_for_tests() -> None:
    _AVAILABLE.clear()
    with _LOCAL_LOCK:
        _LOCAL.clear()


def _open_on_clover(db, location_id: int) -> list[tuple[PosTableAssignment, PosOrder]]:
    return db.execute(select(PosTableAssignment, PosOrder).join(PosOrder, PosOrder.assignment_id == PosTableAssignment.id)
                      .where(PosTableAssignment.location_id == location_id, PosTableAssignment.status == ASSIGNMENT_OPEN,
                             PosOrder.order_state == ORDER_CREATED, PosOrder.clover_order_id.is_not(None))).all()


def still_open(o: dict) -> bool:
    """Open on Clover: "open" or "locked" (Dining keeps an unpaid bill locked), and not paid and closed."""
    state = str(o.get("state") or "").lower()
    if state not in ("open", "locked"):
        return False
    paid = str(o.get("paymentState") or "OPEN").upper() in _PAID_STATES
    return not (paid and state == "locked")


def _kept(o: dict) -> dict:
    emp = o.get("employee") or {}
    return {"id": str(o.get("id") or ""), "title": str(o.get("title") or "")[:120],
            "total": int(o.get("total") or 0), "employee": str(emp.get("name") or "")[:80],
            "employee_id": str(emp.get("id") or "")[:64], "created_ms": int(o.get("createdTime") or 0)}


def _from_clover(body) -> list[dict]:
    """What is worth keeping from one read: open bills the tablet did not make."""
    out = []
    for o in body or []:
        if not isinstance(o, dict) or not o.get("id"):
            continue
        if "RF1-POS-" in (o.get("note") or ""):
            continue                                   # made by a tablet
        if not still_open(o):
            continue
        out.append(_kept(o))
    return out[:MAX_KEPT]


# ---------------------------------------------------------------------------
# The read (one a minute per restaurant)
# ---------------------------------------------------------------------------


def _take_turn(db, location_id: int, now: float, every: float) -> bool:
    """True for exactly one caller per `every` seconds, across workers (the UPDATE decides). The UPDATE comes
    first in its own short transaction, so no read lock is held while it waits for the row."""
    db.rollback()
    claim = (update(PosTwoBills).where(PosTwoBills.location_id == location_id, PosTwoBills.next_read_at <= now)
             .values(next_read_at=now + every).execution_options(synchronize_session=False))
    res = db.execute(claim)
    db.commit()
    if res.rowcount == 1:
        return True
    if db.get(PosTwoBills, location_id) is not None:
        db.rollback()
        return False
    db.rollback()
    db.add(PosTwoBills(location_id=location_id, next_read_at=now + every, read_at=0.0, orders=[]))
    try:
        db.commit()
        return True                                    # the first look ever for this restaurant
    except IntegrityError:
        db.rollback()                                  # another worker made the row first: its turn
        return False


def _take_local_turn(location_id: int, now: float, every: float) -> bool:
    with _LOCAL_LOCK:
        row = _LOCAL.setdefault(location_id, {"next_read_at": 0.0, "read_at": 0.0, "orders": []})
        if row["next_read_at"] > now:
            return False
        row["next_read_at"] = now + every
        return True


def refresh(db, client, location_id: int, *, now_ts: float | None = None, every: float = READ_EVERY) -> str:
    """Reads today's Clover orders if it is this caller's turn. Returns "off", "idle" (no tablet bill on Clover),
    "wait" (read recently, by any worker), "unread" (Clover did not answer: the last read is kept) or "read"."""
    from .service import _day_start
    if not enabled() or client is None:
        return "off"
    now = time.time() if now_ts is None else float(now_ts)
    if not _open_on_clover(db, location_id):
        db.rollback()
        return "idle"
    shared = available(db)
    db.rollback()
    if shared:
        try:
            turn = _take_turn(db, location_id, now, every)
        except Exception:
            # Database busy (or the table just went away): no read this time, never a second read for the
            # minute. Whether the table is there is checked again on the next look.
            db.rollback()
            _AVAILABLE.pop(str(db.get_bind().url), None)
            return "wait"
    else:
        turn = _take_local_turn(location_id, now, every)
    if not turn:
        return "wait"
    since = _day_start(db, location_id, datetime.fromtimestamp(now, timezone.utc))
    db.rollback()                                      # no transaction stays open while Clover answers
    try:
        res = client.orders_since(int(since.timestamp() * 1000))
    except Exception:
        return "unread"
    if not getattr(res, "ok", False):
        return "unread"
    orders = _from_clover(res.body)
    if shared:
        try:
            db.execute(update(PosTwoBills).where(PosTwoBills.location_id == location_id, PosTwoBills.read_at <= now)
                       .values(read_at=now, orders=orders).execution_options(synchronize_session=False))
            db.commit()
            return "read"
        except Exception:
            db.rollback()
    with _LOCAL_LOCK:
        row = _LOCAL.setdefault(location_id, {"next_read_at": now + every, "read_at": 0.0, "orders": []})
        row["read_at"], row["orders"] = now, orders
    return "read"


# ---------------------------------------------------------------------------
# What the tablets show (no Clover call)
# ---------------------------------------------------------------------------


def _last_read(db, location_id: int) -> tuple[float, list[dict]]:
    if available(db):
        try:
            row = db.get(PosTwoBills, location_id)
            if row is not None and row.read_at:
                return float(row.read_at), list(row.orders or [])
        except Exception:
            db.rollback()
    with _LOCAL_LOCK:
        row = _LOCAL.get(location_id)
        return (float(row["read_at"]), list(row["orders"])) if row else (0.0, [])


def _tz(db, location_id: int):
    from zoneinfo import ZoneInfo
    loc = db.get(m.Location, location_id)
    try:
        return ZoneInfo((loc.timezone if loc is not None else None) or "America/New_York")
    except Exception:
        return ZoneInfo("America/New_York")


def _clover_names(db, ids: set[str]) -> dict[str, str]:
    if not ids:
        return {}
    out = {}
    for ext, snap in db.execute(select(m.EmployeeCloverLink.external_employee_id, m.EmployeeCloverLink.snapshot)
                                .where(m.EmployeeCloverLink.external_employee_id.in_(ids))):
        name = " ".join(str((snap or {}).get("name") or "").split()) if isinstance(snap, dict) else ""
        if name:
            out.setdefault(ext, name)
    return out


def money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def by_table(db, location_id: int, *, now_ts: float | None = None) -> dict[int, list[dict]]:
    """physical table id -> the second bills of that table (empty for most tables). Only tables open on the tablet
    with a bill on Clover; only bills from a read no older than SHOW_FOR seconds."""
    from .service import _day_start, table_label
    from .service_rules import station_table, table_key
    if not enabled():
        return {}
    now = time.time() if now_ts is None else float(now_ts)
    read_at, orders = _last_read(db, location_id)
    if not orders or now - read_at > SHOW_FOR:
        return {}
    rows = _open_on_clover(db, location_id)
    if not rows:
        return {}
    day = int(_day_start(db, location_id, datetime.fromtimestamp(now, timezone.utc)).timestamp() * 1000)
    ids = [o["id"] for o in orders]
    ours = set(db.scalars(select(PosOrder.clover_order_id).where(PosOrder.clover_order_id.in_(ids))))
    candidates: dict[str, list[dict]] = {}
    for o in orders:
        if o["id"] in ours or o.get("created_ms", 0) < day:
            continue
        key = table_key(station_table(o.get("title")) or "")
        if key:
            candidates.setdefault(key, []).append(o)
    if not candidates:
        return {}
    tz = _tz(db, location_id)
    names = None
    out: dict[int, list[dict]] = {}
    for a, order in rows:
        table = db.get(m.PhysicalTable, a.physical_table_id)
        found = candidates.get(table_key(table_label(table))) if table is not None else None
        if not found:
            continue
        if names is None:
            names = _clover_names(db, {o["employee_id"] for orders_ in candidates.values() for o in orders_
                                       if o.get("employee_id") and not o.get("employee")})
        bills = []
        for o in sorted(found, key=lambda x: x.get("created_ms", 0)):
            at = datetime.fromtimestamp(o["created_ms"] / 1000, timezone.utc).astimezone(tz) if o.get("created_ms") else None
            bills.append({"id": o["id"], "title": o.get("title") or "",
                          "employee": o.get("employee") or names.get(o.get("employee_id") or "", ""),
                          "at": at.strftime("%I:%M %p").lstrip("0") if at else "",
                          "total": int(o.get("total") or 0), "total_text": money(int(o.get("total") or 0))})
        out[a.physical_table_id] = bills
    return out


def for_table(db, location_id: int, physical_table_id: int, *, now_ts: float | None = None) -> list[dict]:
    return by_table(db, location_id, now_ts=now_ts).get(physical_table_id, [])
