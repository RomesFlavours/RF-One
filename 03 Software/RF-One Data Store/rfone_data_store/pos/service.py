"""POS prototype business steps (POS_MD_PROTOTYPE_001).

Tables: the Location's `physical_tables` (RF-One configuration). Nothing is derived from Clover order
titles: the order history shows only the tables used recently, never the complete list.

Assignment: one open assignment per table, enforced by a partial unique index; the loser of a race gets
`TableTaken` with the name of the holder. Opening an assignment also records the canonical Table Service
(declared guest count, source MANUAL).

Submit (one order per assignment in this version):
  1. the draft is validated against the live Clover catalog (items, modifier groups, min/max, pivots);
  2. the row is locked and marked SUBMITTING before Clover is called, so a double tap or a second tablet
     sees "in progress" and never sends a second order;
  3. the order note carries a unique marker; after an uncertain answer the next attempt first looks for an
     order with that marker on Clover and adopts it instead of creating another one;
  4. once the order exists, the print request is separate: it can fail and be retried alone.
"""
from __future__ import annotations

import copy
import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .. import models as m
from ..display_format import employee_first_name_initial
from .models import (ASSIGNMENT_CLOSED, ASSIGNMENT_OPEN, ORDER_CREATED, ORDER_FAILED, ORDER_SUBMITTING, ORDER_UNCERTAIN,
                     PRINT_FAILED, PRINT_NONE, PRINT_PRINTED, PRINT_REQUESTED, PRINT_UNCERTAIN,
                     PosOrder, PosTableAssignment)

MOUNT_DORA_MERCHANT_ID = "WP3NHX517C0M1"
MAX_GUESTS = 40
MAX_LINES = 150
MAX_NOTE = 200
SUBMIT_LEASE = timedelta(seconds=90)
PRINT_SENDING = "SENDING"
PRINT_LEASE = timedelta(seconds=60)
RECOVERY_WINDOW = timedelta(minutes=15)
FINISH_AFTER = timedelta(seconds=20)   # a send unclear for this long is finished by the server by itself
FINISH_MAX_ATTEMPTS = 4                # then it waits for a person ("Check and send again")


class PosError(ValueError):
    """A refusal to show to the person (nothing was changed)."""


class TableTaken(PosError):
    def __init__(self, holder: str):
        super().__init__(holder)
        self.holder = holder


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


# ---------------------------------------------------------------------------
# Location, tables, assignment
# ---------------------------------------------------------------------------


def pos_location(db, merchant_id: str = MOUNT_DORA_MERCHANT_ID) -> m.Location | None:
    return db.scalars(
        select(m.Location).join(m.Merchant, m.Merchant.id == m.Location.merchant_id)
        .where(m.Merchant.source_merchant_id == merchant_id).order_by(m.Location.id)
    ).first()


def table_label(table: m.PhysicalTable) -> str:
    return (table.name or table.table_number or f"#{table.id}").strip()


def _natural(text: str):
    # Spaces are ignored: Mount Dora's Clover names mix "In 01" and "In09", which must sort as one series.
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", (text or "").replace(" ", ""))]


def waiter_label(account) -> str:
    return employee_first_name_initial(account.display_name or account.username)


# ---------------------------------------------------------------------------
# Tap your name (Shelbi, 10 Dec 2026): the tablet is signed in once; the server taps their name,
# no PIN. The table belongs to that server (table_service_employees) and the Clover order goes
# under their Clover login. No new table: the Table Service already records who served it.
# ---------------------------------------------------------------------------

FOH_ROLES = ("Server", "Server Assistant", "Bartender")


def _clover_for_employees(db, employee_ids: set, merchant_id: str) -> tuple[str | None, str]:
    if employee_ids:
        employee_ids = set(employee_ids)
        employee_ids |= set(db.scalars(select(m.EmployeeIdentityAlias.canonical_employee_id)
                                       .where(m.EmployeeIdentityAlias.employee_id.in_(employee_ids))))
        employee_ids |= set(db.scalars(select(m.EmployeeIdentityAlias.employee_id)
                                       .where(m.EmployeeIdentityAlias.canonical_employee_id.in_(employee_ids))))
    if not employee_ids:
        return None, "NOT_LINKED"
    ids = sorted(set(db.scalars(select(m.EmployeeCloverLink.external_employee_id).where(
        m.EmployeeCloverLink.employee_id.in_(employee_ids), m.EmployeeCloverLink.merchant_id == merchant_id,
        m.EmployeeCloverLink.state == "PRESENT"))))
    if len(ids) == 1:
        return ids[0], "LINKED"
    return None, ("AMBIGUOUS" if ids else "NOT_LINKED")


def clover_name(db, employee_id: int, merchant_id: str) -> str | None:
    """The name Clover puts on this server's orders (its employee record), which the Kitchen Board uses
    to find who to call. None unless the server has exactly one present Clover login here."""
    ext, state = _clover_for_employees(db, {employee_id}, merchant_id)
    if state != "LINKED":
        return None
    snap = db.scalar(select(m.EmployeeCloverLink.snapshot).where(
        m.EmployeeCloverLink.merchant_id == merchant_id, m.EmployeeCloverLink.external_employee_id == ext,
        m.EmployeeCloverLink.state == "PRESENT").limit(1))
    name = " ".join(str((snap or {}).get("name") or "").split()) if isinstance(snap, dict) else ""
    return name or None


def server_name(db, employee_id: int) -> str:
    """The Registry full name of the person on this employee record, else the Clover name."""
    from .. import people_registry as pr
    try:
        name = db.scalar(select(m.CandidatePerson.full_name)
                         .join(pr.PersonEmployeeLink, pr.PersonEmployeeLink.person_id == m.CandidatePerson.id)
                         .where(pr.PersonEmployeeLink.employee_id == employee_id))
    except Exception:
        db.rollback()
        name = None
    if not name:
        e = db.get(m.Employee, employee_id)
        name = e.display_name if e else None
    return (name or "").strip() or f"#{employee_id}"


def pos_servers(db, merchant_id: str) -> list[dict]:
    """Who can tap their name: an active Server, Server Assistant or Bartender role in the Registry
    and exactly one present Clover login at this restaurant (so the order goes under them)."""
    from .. import access_profiles as P
    role_ids = set(db.scalars(select(m.RestaurantRole.id).where(m.RestaurantRole.name.in_(FOH_ROLES))))
    if not role_ids:
        return []
    out = {}
    for mm in db.scalars(select(P.CompanyMembership).where(P.CompanyMembership.valid_to.is_(None),
                                                           P.CompanyMembership.employee_id.is_not(None))):
        roles = set(db.scalars(select(P.RoleProfileAssignment.role_id).where(
            P.RoleProfileAssignment.membership_id == mm.id, P.RoleProfileAssignment.valid_to.is_(None))))
        if not roles & role_ids or mm.employee_id in out:
            continue
        if _clover_for_employees(db, {mm.employee_id}, merchant_id)[1] != "LINKED":
            continue
        out[mm.employee_id] = {"employee_id": mm.employee_id, "name": server_name(db, mm.employee_id)}
    return sorted(out.values(), key=lambda r: r["name"].lower())


def assignment_server(db, assignment) -> int | None:
    """The server who opened this table by tapping their name (None for tables opened before)."""
    if not assignment.table_service_id:
        return None
    return db.scalar(select(m.TableServiceEmployee.employee_id)
                     .where(m.TableServiceEmployee.table_service_id == assignment.table_service_id)
                     .order_by(m.TableServiceEmployee.employee_id).limit(1))


def _holder(db, a, acc=None) -> str:
    server = assignment_server(db, a)
    if server is not None:
        return employee_first_name_initial(server_name(db, server))
    acc = acc or db.get(m.RFOneAccount, a.account_id)
    return waiter_label(acc) if acc else "?"


def _is_mine(db, a, account_id: int, server_id: int | None) -> bool:
    server = assignment_server(db, a)
    if server is not None:
        return server == server_id
    return a.account_id == account_id                  # a table opened before tap-your-name


def list_tables(db, location_id: int, account_id: int, server_id: int | None = None) -> list[dict]:
    tables = db.scalars(select(m.PhysicalTable).where(
        m.PhysicalTable.location_id == location_id, m.PhysicalTable.active.is_(True))).all()
    open_rows = db.execute(
        select(PosTableAssignment, m.RFOneAccount)
        .join(m.RFOneAccount, m.RFOneAccount.id == PosTableAssignment.account_id)
        .where(PosTableAssignment.location_id == location_id, PosTableAssignment.status == ASSIGNMENT_OPEN)
    ).all()
    by_table = {a.physical_table_id: (a, acc) for a, acc in open_rows}
    from . import drafts
    # Before migration p5d120261218 there is no server count: each tablet counts its own (no "waiting" key).
    waiting = _waiting_by_assignment(db, [a.id for a, _ in open_rows]) if drafts.available(db) else None
    # Paid on Clover, but something ordered was never sent: every tablet sees it (the table is not freed).
    paid_unsent = {o.assignment_id: ((o.payload or {}).get("paid_unsent") or {}).get("n") or 0
                   for o in (db.scalars(select(PosOrder).where(PosOrder.assignment_id.in_([a.id for a, _ in open_rows])))
                             if open_rows else [])}
    out = []
    for t in tables:
        row = {"id": t.id, "label": table_label(t), "area": (t.area or "").strip(), "state": "free",
               "seats": t.seat_capacity}
        if t.id in by_table:
            a, acc = by_table[t.id]
            mine = _is_mine(db, a, account_id, server_id)
            row.update(state="mine" if mine else "other", holder=_holder(db, a, acc),
                       assignment_id=a.id if mine else None, guests=a.guest_count)
            if mine and waiting is not None:
                row["waiting"] = waiting.get(a.id, 0)
            if paid_unsent.get(a.id):
                row["paid_unsent"] = paid_unsent[a.id]
        out.append(row)
    out.sort(key=lambda r: (_natural(r["area"]), _natural(r["label"])))
    return out


def _waiting_by_assignment(db, assignment_ids) -> dict[int, int]:
    """Items set to wait per table, on the bill or still in the draft (the "N waiting" badge, Shelbi 18 Dec)."""
    from . import drafts
    ids = list(assignment_ids)
    if not ids:
        return {}
    out = drafts.waiting_counts(db, ids)
    for order in db.scalars(select(PosOrder).where(PosOrder.assignment_id.in_(ids))):
        n = waiting_on_bill(order)
        if n:
            out[order.assignment_id] = out.get(order.assignment_id, 0) + n
    return out


def assign_table(db, *, account, location_id: int, physical_table_id: int, guests,
                 server_id: int | None = None) -> PosTableAssignment:
    try:
        guests = int(guests)
    except (TypeError, ValueError):
        raise PosError("guests") from None
    if not 1 <= guests <= MAX_GUESTS:
        raise PosError("guests")
    table = db.get(m.PhysicalTable, physical_table_id)
    if table is None or table.location_id != location_id or not table.active:
        raise PosError("table")
    current = _open_assignment(db, physical_table_id)
    if current is not None:
        if _is_mine(db, current, account.id, server_id):
            return current
        raise TableTaken(_holder(db, current))
    now = _now()
    service = m.TableService(location_id=location_id, opened_at=now, declared_guest_count=guests,
                             declared_guest_count_source="MANUAL")
    db.add(service)
    db.flush()
    db.add(m.TableServicePhysicalTable(table_service_id=service.id, physical_table_id=table.id))
    if server_id is not None:
        db.add(m.TableServiceEmployee(table_service_id=service.id, employee_id=server_id))
    assignment = PosTableAssignment(location_id=location_id, physical_table_id=table.id,
                                    table_service_id=service.id, account_id=account.id, guest_count=guests,
                                    status=ASSIGNMENT_OPEN, opened_at=now)
    db.add(assignment)
    try:
        db.commit()
    except IntegrityError:
        # Another tablet took the table between our check and our insert: the unique index decided.
        db.rollback()
        current = _open_assignment(db, physical_table_id)
        if current is not None and _is_mine(db, current, account.id, server_id):
            return current
        raise TableTaken(_holder(db, current) if current else "?") from None
    return assignment


def _open_assignment(db, physical_table_id: int) -> PosTableAssignment | None:
    return db.scalars(select(PosTableAssignment).where(
        PosTableAssignment.physical_table_id == physical_table_id,
        PosTableAssignment.status == ASSIGNMENT_OPEN)).first()


def assignment_for(db, assignment_id: int, account, *, lock: bool = False,
                   server_id: int | None = None) -> PosTableAssignment:
    stmt = select(PosTableAssignment).where(PosTableAssignment.id == assignment_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    a = db.scalars(stmt).first()
    if a is None or a.status != ASSIGNMENT_OPEN:
        raise LookupError(assignment_id)
    if not _is_mine(db, a, account.id, server_id):
        raise PermissionError(assignment_id)
    return a


def release_table(db, *, assignment: PosTableAssignment) -> None:
    """Gives back a table opened by mistake. `assignment` must have been loaded with lock=True. Refused as
    soon as a send was ever attempted (an order row exists). Nothing is deleted: the assignment and its
    Table Service are closed, and the guest count is cleared because no guests were served."""
    if order_for_assignment(db, assignment.id) is not None:
        raise PosError("order_exists")
    now = _now()
    assignment.status, assignment.closed_at = ASSIGNMENT_CLOSED, now
    ts = db.get(m.TableService, assignment.table_service_id) if assignment.table_service_id else None
    if ts is not None:
        ts.closed_at = now
        ts.declared_guest_count = None
        ts.declared_guest_count_source = None
    db.commit()


# ---------------------------------------------------------------------------
# Waiter -> Clover employee
# ---------------------------------------------------------------------------


def resolve_clover_employee(db, account_id: int, merchant_id: str) -> tuple[str | None, str]:
    """The Clover employee of this RF-One account on `merchant_id`: (id, "LINKED") only when exactly one
    present Clover identity is linked to the account's employee record(s); otherwise (None, "NOT_LINKED")
    or (None, "AMBIGUOUS"). Never guessed from names."""
    from .. import people_registry as pr
    employee_ids = set(db.scalars(select(m.EmployeeContextLink.employee_id)
                                  .where(m.EmployeeContextLink.rfone_account_id == account_id)))
    try:
        employee_ids |= set(db.scalars(
            select(pr.PersonEmployeeLink.employee_id)
            .join(pr.PersonAccountLink, pr.PersonAccountLink.person_id == pr.PersonEmployeeLink.person_id)
            .where(pr.PersonAccountLink.account_id == account_id)))
    except Exception:
        db.rollback()
    if employee_ids:
        employee_ids |= set(db.scalars(select(m.EmployeeIdentityAlias.canonical_employee_id)
                                       .where(m.EmployeeIdentityAlias.employee_id.in_(employee_ids))))
        employee_ids |= set(db.scalars(select(m.EmployeeIdentityAlias.employee_id)
                                       .where(m.EmployeeIdentityAlias.canonical_employee_id.in_(employee_ids))))
    if not employee_ids:
        return None, "NOT_LINKED"
    ids = sorted(set(db.scalars(select(m.EmployeeCloverLink.external_employee_id).where(
        m.EmployeeCloverLink.employee_id.in_(employee_ids), m.EmployeeCloverLink.merchant_id == merchant_id,
        m.EmployeeCloverLink.state == "PRESENT"))))
    if len(ids) == 1:
        return ids[0], "LINKED"
    return None, ("AMBIGUOUS" if ids else "NOT_LINKED")


# ---------------------------------------------------------------------------
# Draft validation against the Clover catalog
# ---------------------------------------------------------------------------


def validate_lines(catalog: dict, lines, guests: int) -> list[dict]:
    """Returns the normalized lines or raises PosError listing what is wrong (English, for the log; the
    page validates the same rules before sending)."""
    if not isinstance(lines, list) or not lines:
        raise PosError("empty")
    if len(lines) > MAX_LINES:
        raise PosError("too_many_lines")
    items, groups = catalog["items"], catalog["groups"]
    out, problems = [], []
    for n, line in enumerate(lines, 1):
        if not isinstance(line, dict):
            problems.append(f"line {n}: not an object")
            continue
        item = items.get(str(line.get("item_id") or ""))
        if item is None:
            problems.append(f"line {n}: item not in the Clover catalog")
            continue
        if not item["available"]:
            problems.append(f"line {n}: {item['name']} is not available")
        # Clover refuses a per-unit item without a quantity ("No unit qty specified", 4 Dec 2026). The one
        # per-unit item servers ring on every table is "# Guest": its quantity is the table's guests, as on
        # the Clover station. Others (by the pound, grams, variable price) are rung on Clover for now.
        unit_qty = None
        if item.get("price_type") == "PER_UNIT" and is_guest_item(item):
            unit_qty = guests * 1000
        elif item.get("price_type") in ("PER_UNIT", "VARIABLE"):
            problems.append(f"line {n}: {item['name']}: ring it on the Clover station (quantity or price needed)")
        try:
            pivot = int(line.get("pivot"))
        except (TypeError, ValueError):
            pivot = 0
        # 0 is the whole table (Clover's "Whole Table"), 1..guests a guest (13 Dec 2026).
        if not 0 <= pivot <= guests:
            problems.append(f"line {n}: {item['name']}: pivot must be 0..{guests}")
        mods = [str(x) for x in (line.get("modifier_ids") or [])]
        if len(mods) != len(set(mods)):
            problems.append(f"line {n}: {item['name']}: a modifier is repeated")
        allowed = {mo["id"]: gid for gid in item["groups"] for mo in groups[gid]["modifiers"]}
        for mid in mods:
            if mid not in allowed:
                problems.append(f"line {n}: {item['name']}: modifier not allowed for this item")
        for gid in item["groups"]:
            g = groups[gid]
            chosen = sum(1 for mid in mods if allowed.get(mid) == gid)
            if g["min"] and chosen < g["min"]:
                problems.append(f"line {n}: {item['name']}: {g['name']} requires at least {g['min']}")
            if g["max"] and chosen > g["max"]:
                problems.append(f"line {n}: {item['name']}: {g['name']} allows at most {g['max']}")
        note = " ".join(str(line.get("note") or "").split())
        if len(note) > MAX_NOTE:
            problems.append(f"line {n}: note longer than {MAX_NOTE} characters")
        chosen_mods = {mo["id"]: mo for gid in item["groups"] for mo in groups[gid]["modifiers"] if mo["id"] in mods}
        out.append({"item_id": item["id"], "name": item["name"], "item_price": int(item.get("price") or 0),
                    "modifier_ids": mods,
                    "modifier_names": [mo["name"] for gid in item["groups"] for mo in groups[gid]["modifiers"] if mo["id"] in mods],
                    "modifiers": [{"id": mid, "name": chosen_mods[mid]["name"], "price": chosen_mods[mid]["price"]}
                                  for mid in mods if mid in chosen_mods],
                    "unit_qty": unit_qty, "note": note, "pivot": pivot})
    if problems:
        raise PosError("; ".join(problems))
    return out


def is_guest_item(item: dict) -> bool:
    return " ".join((item.get("name") or "").lower().split()) in ("# guest", "#guest", "# guests")


def ticket_title(table: str, waiter: str, guests: int) -> str:
    return f"Table {table} · {waiter} · {guests} guest{'s' if guests != 1 else ''}"[:99]


def line_note(line: dict) -> str:
    where = "Table" if line["pivot"] == 0 else f"P{line['pivot']}"
    return where + (f" · {line['note']}" if line["note"] else "")


def build_cart(lines: list[dict], *, title: str, note: str) -> dict:
    """The atomic order for Clover: real item and modifier ids; lines grouped by pivot (P1 first), the
    pivot and the waiter's note in the line note, table / waiter / guests in the order title."""
    ordered = sorted(enumerate(lines), key=lambda p: (p[1]["pivot"], p[0]))
    return {"title": title, "note": note, "lineItems": [_cart_line(ln) for _, ln in ordered]}


def _cart_line(ln: dict) -> dict:
    """One Clover line. Each modification carries its name and amount as well as the modifier id, the way
    the Clover station writes them: with the id alone Clover accepts the checkout but refused to create the
    order ("data validation error", 4 Dec 2026). A per-unit item carries its quantity in thousandths."""
    mods = ln.get("modifiers")
    if mods is None:   # lines saved before 9 Dec 2026 hold only the ids
        mods = [{"id": mid} for mid in ln["modifier_ids"]]
    out = {"item": {"id": ln["item_id"]}, "note": line_note(ln),
           "modifications": [{"modifier": {"id": mo["id"]}, **({"name": mo["name"], "amount": int(mo["price"])}
                                                               if "name" in mo else {})} for mo in mods]}
    if ln.get("unit_qty"):
        out["unitQty"] = int(ln["unit_qty"])
    return out


# ---------------------------------------------------------------------------
# Submit and print
# ---------------------------------------------------------------------------


def order_for_assignment(db, assignment_id: int) -> PosOrder | None:
    return db.scalars(select(PosOrder).where(PosOrder.assignment_id == assignment_id)
                      .execution_options(populate_existing=True)).first()


# ---------------------------------------------------------------------------
# One bill per table (Shelbi, 17 Dec 2026)
# ---------------------------------------------------------------------------
#
# On 16 Dec servers opened tables on the tablet and again on the Clover station, and four tables had two
# bills. Clover does not let an app put an order on its table map ("not compatible with Clover Dining, which
# uses a private data schema", docs.clover.com/dev/docs/orders-faqs), so the station cannot see a tablet
# bill. The tablet can see the station's: before its first send for a table it reads today's Clover orders
# (read only) and, when the station already has an open unpaid bill for that table, adds the items to THAT
# bill instead of starting a second one. More than one such bill: the server chooses, nothing is guessed.

BUSINESS_DAY_STARTS = 4          # hour: a bill typed at 00:30 still belongs to the evening before


def _day_start(db, location_id: int, now: datetime) -> datetime:
    from zoneinfo import ZoneInfo
    loc = db.get(m.Location, location_id)
    try:
        tz = ZoneInfo((loc.timezone if loc is not None else None) or "America/New_York")
    except Exception:
        tz = ZoneInfo("America/New_York")
    local = now.astimezone(tz)
    start = local.replace(hour=BUSINESS_DAY_STARTS, minute=0, second=0, microsecond=0)
    if local < start:
        start -= timedelta(days=1)
    return start.astimezone(timezone.utc)


def station_bills(db, client, *, location_id: int, table: str) -> list[dict] | None:
    """Today's open, unpaid Clover bills for `table` typed on the station (not by a tablet, not already used
    by one). None = Clover could not be read."""
    from .service_rules import station_table, table_key
    since = _day_start(db, location_id, _now())
    res = client.orders_since(int(since.timestamp() * 1000))
    if not res.ok:
        return None
    key = table_key(table)
    used = set(db.scalars(select(PosOrder.clover_order_id).where(PosOrder.clover_order_id.is_not(None))))
    out = []
    for o in res.body or []:
        if "RF1-POS-" in (o.get("note") or "") or o.get("id") in used:
            continue
        if str(o.get("state") or "").lower() not in ("open", "locked"):
            continue
        if str(o.get("paymentState") or "OPEN").upper() != "OPEN":
            continue                                   # paid or part paid: never add to it
        if table_key(station_table(o.get("title")) or "") != key:
            continue
        out.append({"id": o["id"], "title": o.get("title") or "", "total": int(o.get("total") or 0),
                    "employee": ((o.get("employee") or {}).get("name") or ""),
                    "created_ms": int(o.get("createdTime") or 0)})
    return out


def _attached_round(db, client, assignment: PosTableAssignment, order: PosOrder, lines: list[dict],
                    submission_key: str, uids=None) -> PosOrder:
    """The tablet's first send for a table, added to the station's bill as a round (same retries, same
    one-line-at-a-time writes as Add to order). A refusal before anything is written is kept on the order."""
    try:
        return add_round(db, client, assignment=assignment, lines=lines, submission_key=submission_key, uids=uids)
    except PosError as e:
        order = order_for_assignment(db, assignment.id)
        order.order_message, order.updated_at = str(e), _now()
        db.commit()
        return order


def _attach(db, client, assignment: PosTableAssignment, order: PosOrder, bill: dict, lines: list[dict],
            submission_key: str, uids=None) -> PosOrder:
    payload = copy.deepcopy(order.payload or {})
    payload.pop("choices", None)
    payload["lines"], payload["attached"] = [], bill
    order.payload = payload
    order.order_state, order.clover_order_id, order.order_message = ORDER_CREATED, bill["id"], ""
    # The station's own bill: its title, server and printing stay the station's. Only the tablet's items
    # are printed, with the round.
    order.print_state, order.print_message = PRINT_PRINTED, "station bill"
    order.employee_state = "ATTACHED"
    order.updated_at = _now()
    db.commit()
    return _attached_round(db, client, assignment, order, lines, submission_key, uids)


def _first_send_stops(db, order: PosOrder, message: str, choices: list[dict] | None = None) -> PosOrder:
    payload = copy.deepcopy(order.payload or {})
    payload.pop("choices", None)
    if choices:
        payload["choices"] = choices
    order.payload = payload
    order.order_state, order.order_message, order.updated_at = ORDER_FAILED, message, _now()
    db.commit()
    return order


def _take(db, assignment_id: int, uids, *, new_key: bool = True) -> None:
    """Clover has these lines: they leave the server's draft (in the caller's next commit)."""
    from . import drafts
    if uids and drafts.available(db):
        drafts.take(db, assignment_id, uids, new_key=new_key)


def submit(db, client, *, assignment: PosTableAssignment, account, lines: list[dict], submission_key: str,
           table: str, server_id: int | None = None, attach_to: str = "", uids=None) -> PosOrder:
    """`assignment` must have been loaded with lock=True in the current transaction. `lines` are already
    validated. Returns the order row after this attempt (its states say what happened).
    `attach_to`: the station bill the server chose when the table had more than one."""
    now = _now()
    order = order_for_assignment(db, assignment.id)
    if order is not None and order.order_state == ORDER_CREATED and (order.payload or {}).get("attached"):
        started = round_for_key(order, submission_key)
        if started is not None and started["state"] != ORDER_CREATED:
            return _attached_round(db, client, assignment, order, started["lines"], submission_key)
        db.commit()
        return order                                   # a repeated tap: the items are already on that bill
    if order is not None and order.order_state == ORDER_SUBMITTING and \
            _aware(order.attempt_started_at) and now - _aware(order.attempt_started_at) < SUBMIT_LEASE:
        db.commit()
        return order                                   # another tap / tablet is sending right now
    if order is not None and order.order_state in (ORDER_SUBMITTING, ORDER_UNCERTAIN):
        order.order_state = ORDER_UNCERTAIN
        if not _recover(db, client, order):
            db.commit()
            return order                               # Clover unreadable: still uncertain, nothing sent
        if order.order_state == ORDER_CREATED:
            _take(db, assignment.id, (order.payload or {}).get("uids"))
            db.commit()
            return finish_after_create(db, client, order)
        uids = uids if uids is not None else (order.payload or {}).get("uids")
    if order is not None and order.order_state == ORDER_CREATED:
        db.commit()
        return finish_after_create(db, client, order)

    server = assignment_server(db, assignment)
    if server is not None:
        # The server who tapped their name: the order goes under their Clover login.
        clover_employee, employee_state = _clover_for_employees(db, {server}, client.merchant_id)
        waiter = employee_first_name_initial(server_name(db, server))
    else:
        clover_employee, employee_state = resolve_clover_employee(db, account.id, client.merchant_id)
        waiter = waiter_label(account)
    if order is None:
        order = PosOrder(assignment_id=assignment.id, account_id=account.id, merchant_id=client.merchant_id,
                         marker="RF1-POS-" + secrets.token_hex(5).upper(), payload={}, created_at=now,
                         updated_at=now, submission_key="", order_state=ORDER_SUBMITTING, attempts=0,
                         print_state=PRINT_NONE)
        db.add(order)
    order.submission_key = (submission_key or "")[:64]
    order.payload = {"lines": lines, "guests": assignment.guest_count, "table": table,
                     "waiter": waiter, "uids": [str(u)[:64] for u in (uids or [])][:MAX_LINES]}
    order.order_state, order.order_message = ORDER_SUBMITTING, ""
    order.attempt_started_at, order.updated_at = now, now
    order.attempts = (order.attempts or 0) + 1
    order.clover_employee_id = clover_employee
    order.employee_state = employee_state
    try:
        db.commit()                                    # SUBMITTING is visible before Clover is called
    except IntegrityError:
        db.rollback()
        existing = order_for_assignment(db, assignment.id)
        if existing is None:
            raise
        return existing

    # A bill already open for this table on the Clover station takes the items: never a second bill.
    bills = station_bills(db, client, location_id=assignment.location_id, table=table)
    if bills is None:
        return _first_send_stops(db, order, "bills_unread")
    attach_to = (attach_to or "").strip()
    if attach_to:
        pick = next((b for b in bills if b["id"] == attach_to), None)
        if pick is None:
            return _first_send_stops(db, order, "bills_changed", bills if len(bills) > 1 else None)
        return _attach(db, client, assignment, order, pick, lines, submission_key, uids)
    if len(bills) > 1:
        return _first_send_stops(db, order, "bills_choose", bills)
    if len(bills) == 1:
        return _attach(db, client, assignment, order, bills[0], lines, submission_key, uids)

    cart = build_cart(lines, title=ticket_title(table, waiter, assignment.guest_count),
                      note=f"{order.marker} · {waiter} · Table {table}")
    result = client.create_order(cart)
    order.updated_at = _now()
    if result.ok and (result.body or {}).get("id"):
        order.order_state, order.clover_order_id = ORDER_CREATED, result.body["id"]
        order.order_message = ""
        _take(db, assignment.id, uids)
        db.commit()
        return finish_after_create(db, client, order, created=result.body)
    if result.uncertain or result.ok:
        order.order_state = ORDER_UNCERTAIN
        order.order_message = result.message or "No clear answer from Clover."
    else:
        order.order_state = ORDER_FAILED
        order.order_message = f"Clover refused the order ({result.status}): {result.message}"
    db.commit()
    return order


def _recover(db, client, order: PosOrder) -> bool:
    """After an uncertain attempt: is the order on Clover? Adopts it when found. False = Clover could not
    be read (stay uncertain). True = checked (order_state CREATED if found, else ready for a new attempt)."""
    since = (_aware(order.attempt_started_at) or _now()) - RECOVERY_WINDOW
    found = client.find_order_by_marker(order.marker, int(since.timestamp() * 1000))
    if not found.ok:
        order.order_message = f"Could not check Clover: {found.message}"
        order.updated_at = _now()
        return False
    if found.body:
        order.order_state, order.clover_order_id = ORDER_CREATED, found.body["id"]
        order.order_message = "Order found on Clover after an uncertain answer."
    else:
        order.order_state = ORDER_FAILED
        order.order_message = "Not found on Clover: it was not created."
    order.updated_at = _now()
    return True


def finish_after_create(db, client, order: PosOrder, created: dict | None = None) -> PosOrder:
    """Employee (only when the link is certain), then the print request if none was made yet."""
    if order.employee_state == "LINKED" and order.clover_employee_id:
        fields = {"employee": {"id": order.clover_employee_id}}
        if created is not None and str(created.get("state") or "").lower() not in ("open", "locked"):
            fields["state"] = "open"
        r = client.update_order(order.clover_order_id, fields)
        order.employee_state = "SET" if r.ok else "FAILED"
        order.updated_at = _now()
        db.commit()
    elif created is not None and str(created.get("state") or "").lower() not in ("open", "locked"):
        client.update_order(order.clover_order_id, {"state": "open"})
    if order.print_state == PRINT_NONE:
        return request_print(db, client, order)
    return order


def request_print(db, client, order: PosOrder, *, retry: bool = False) -> PosOrder:
    """Asks Clover to print the order. Without `retry` only a never-requested print is sent; with `retry`
    (the "retry print" button) also a failed / unconfirmed one. A request already accepted is never sent
    again from here: its status is read with `refresh_print`."""
    if order.order_state != ORDER_CREATED or not order.clover_order_id:
        raise PosError("no_order")
    now = _now()
    locked = db.scalars(select(PosOrder).where(PosOrder.id == order.id).with_for_update()
                        .execution_options(populate_existing=True)).first()
    sending_fresh = locked.print_state == PRINT_SENDING and _aware(locked.print_requested_at) and         now - _aware(locked.print_requested_at) < PRINT_LEASE
    if sending_fresh or locked.print_state in (PRINT_REQUESTED, PRINT_PRINTED) or             (locked.print_state != PRINT_NONE and not retry):
        db.commit()
        return locked
    locked.print_state, locked.print_requested_at, locked.updated_at = PRINT_SENDING, now, now
    db.commit()
    r = client.print_order(locked.clover_order_id)
    locked.updated_at = _now()
    if r.ok:
        body = r.body or {}
        locked.print_state, locked.print_event_id = PRINT_REQUESTED, body.get("id")
        locked.print_device_id = (body.get("deviceRef") or {}).get("id")
        locked.print_message = str(body.get("state") or "")
    elif r.uncertain:
        locked.print_state, locked.print_message = PRINT_UNCERTAIN, r.message or "No clear answer from Clover."
    else:
        locked.print_state = PRINT_FAILED
        locked.print_message = f"Clover refused the print request ({r.status}): {r.message}"
    db.commit()
    return locked


def refresh_print(db, client, order: PosOrder) -> PosOrder:
    """Reads the print request back. Clover keeps an event only while CREATED / PRINTING / FAILED; once
    printed it is discarded, so a missing event is confirmed as printed only if the order lines are."""
    if order.print_state != PRINT_REQUESTED or not order.print_event_id:
        return order
    r = client.get_print_event(order.print_event_id)
    if r.ok:
        state = str((r.body or {}).get("state") or "").upper()
        order.print_message = state
        if state == "DONE":
            order.print_state = PRINT_PRINTED
        elif state == "FAILED":
            order.print_state = PRINT_FAILED
            order.print_message = "Clover reports the print as failed."
    elif "missing" in (r.message or "").lower():
        o = client.get_order(order.clover_order_id)
        lis = ((o.body or {}).get("lineItems") or {}).get("elements", []) if o.ok else []
        if lis and all(li.get("printed") for li in lis):
            order.print_state, order.print_message = PRINT_PRINTED, "Clover marks every line as printed."
        else:
            order.print_message = "Print not confirmed by Clover yet."
    order.updated_at = _now()
    db.commit()
    return order


# ---------------------------------------------------------------------------
# Add to order (rounds) and Close table
# ---------------------------------------------------------------------------
#
# A round is a later send for a table whose order is already on Clover (second drinks, dessert). The lines go
# onto the SAME Clover order, one at a time, then their modifiers. Rounds live in the order row's payload
# ("rounds"), so no table changes; every step runs with the assignment row locked (one send per table at a
# time) and records its progress before and after each Clover write:
#   * a line's Clover id is saved as soon as Clover returns it, so a retry never adds that line again;
#   * after an unclear answer the round is UNCERTAIN and "Check and send again" first reads the Clover order:
#     a line that appeared since the round started, with the same item and note, is adopted, not re-added;
#   * modifiers are compared with the ones already on the Clover line before any is applied;
#   * the order total is raised by Clover's own price of the new lines (atomic checkout) and written as an
#     absolute amount computed once, so a repeated step cannot add it twice.
# The table closes only when Clover reports the order paid, after every round is settled.

ROUND_LIMIT = 30


def _rounds(order: PosOrder) -> list[dict]:
    return copy.deepcopy((order.payload or {}).get("rounds") or [])


def _store_rounds(db, order: PosOrder, rounds: list[dict]) -> None:
    payload = copy.deepcopy(order.payload or {})
    # A copy: the caller keeps changing `rounds`, and a change made in place to the value already stored
    # would look like no change, so the next write would be skipped.
    payload["rounds"] = copy.deepcopy(rounds)
    order.payload = payload            # a new object, so the JSON column is written
    order.updated_at = _now()
    db.commit()


def _clover_lines(order_body: dict) -> list[dict]:
    return ((order_body or {}).get("lineItems") or {}).get("elements", []) or []


def _is_paid(order_body: dict) -> bool:
    return str((order_body or {}).get("paymentState") or "").upper() == "PAID"


def _add_line_body(ln: dict, *, held: bool = False, priced: bool = False) -> dict:
    """One line added to an order already on Clover. A HELD line (waiting for the kitchen to release the food,
    Shelbi 18 Dec 2026) goes on the bill marked `printed`: Clover prints only the lines not marked printed
    (docs.clover.com/dev/docs/printing-orders-rest-api; Clover Community: unprinted lines "are printed again
    when the next order comes in"), so a dessert put on the bill early is not printed with the next round of
    drinks. Firing it clears the mark and prints. LIMIT: Refire on a Clover station prints every line of the
    order, waiting ones included; tablet tables are never refired on the station.
    `priced` (bulk adds): Clover's bulk endpoint needs each line's price and name."""
    body = {"item": {"id": ln["item_id"]}, "note": line_note(ln)}
    if ln.get("unit_qty"):
        body["unitQty"] = int(ln["unit_qty"])
    if held:
        body["printed"] = True
    if priced:
        body["price"], body["name"] = int(ln.get("item_price") or 0), ln.get("name") or ""
    return body


def add_round(db, client, *, assignment: PosTableAssignment, lines: list[dict], submission_key: str,
              drop_rest: bool = False, held: bool = False, uids=None) -> PosOrder:
    """Sends `lines` (validated) as a new round, or continues the round started with the same
    `submission_key` (double tap, retry after an unclear answer). `assignment` must be locked.
    `held`: the lines go on the bill now but wait (not printed, not on the kitchen or bar screen) until
    `fire_held`. `uids`: the draft lines this round carries; they leave the server's draft once on Clover.
    A refused round with nothing on Clover takes the new `lines` (the server fixed the draft). A refused
    round with some lines already on Clover can be ended with `drop_rest`: it keeps only those lines."""
    order = order_for_assignment(db, assignment.id)
    if order is None or order.order_state != ORDER_CREATED or not order.clover_order_id:
        raise PosError("no_order")
    key = (submission_key or "")[:64]
    rounds = _rounds(order)
    now = _now()
    idx = next((i for i, r in enumerate(rounds) if key and r.get("key") == key), None)
    if idx is not None:
        r = rounds[idx]
        if r["state"] == ORDER_CREATED:
            db.commit()
            return order
        started = _aware(datetime.fromisoformat(r["started_at"])) if r.get("started_at") else None
        if r["state"] == ORDER_SUBMITTING and started and now - started < SUBMIT_LEASE:
            db.commit()
            return order                                   # the same send is running right now
        if r["state"] == ORDER_FAILED and not any(r["line_ids"]):
            if not lines:
                raise PosError("empty")
            r.update(lines=lines, line_ids=[None] * len(lines))
        elif r["state"] == ORDER_FAILED and drop_rest:
            kept = [i for i, x in enumerate(r["line_ids"]) if x]
            dropped = [ln["name"] for i, ln in enumerate(r["lines"]) if not r["line_ids"][i]]
            r.update(lines=[r["lines"][i] for i in kept], line_ids=[r["line_ids"][i] for i in kept],
                     attempts=0, state=ORDER_UNCERTAIN, dropped=dropped)
    else:
        if any(r["state"] in (ORDER_SUBMITTING, ORDER_UNCERTAIN, ORDER_FAILED) for r in rounds):
            raise PosError("round_pending")
        if len(rounds) >= ROUND_LIMIT:
            raise PosError("too_many_rounds")
        current = client.get_order(order.clover_order_id)
        if not current.ok:
            raise PosError("clover_read")
        if _is_paid(current.body):
            raise PosError("order_paid")
        r = {"n": len(rounds) + 2, "key": key, "lines": lines, "line_ids": [None] * len(lines),
             "known_ids": [li["id"] for li in _clover_lines(current.body)], "state": ORDER_SUBMITTING,
             "message": "", "attempts": 0, "total_state": "", "print_state": PRINT_NONE, "print_message": "",
             "print_event_id": None, "print_requested_at": None, "held": bool(held), "fired": False,
             "uids": [str(u)[:64] for u in (uids or [])][:MAX_LINES]}
        rounds.append(r)
        idx = len(rounds) - 1
    resume = r["state"] in (ORDER_SUBMITTING, ORDER_UNCERTAIN) and r.get("attempts")
    r.update(state=ORDER_SUBMITTING, message="", started_at=now.isoformat(), attempts=int(r.get("attempts") or 0) + 1)
    _store_rounds(db, order, rounds)                       # SUBMITTING is visible before Clover is called

    def stop(state, message):
        r.update(state=state, message=message)
        _store_rounds(db, order, rounds)
        return order

    oid = order.clover_order_id
    held = bool(r.get("held"))
    if resume and None in r["line_ids"]:
        seen = client.get_order(oid)
        if not seen.ok:
            return stop(ORDER_UNCERTAIN, f"Could not check Clover: {seen.message}")
        claimed = set(r["known_ids"]) | {x for x in r["line_ids"] if x}
        for i, ln in enumerate(r["lines"]):
            if r["line_ids"][i]:
                continue
            match = next((li for li in _clover_lines(seen.body) if li["id"] not in claimed
                          and (li.get("item") or {}).get("id") == ln["item_id"] and (li.get("note") or "") == line_note(ln)), None)
            if match:
                r["line_ids"][i] = match["id"]
                claimed.add(match["id"])
        _store_rounds(db, order, rounds)

    todo = [i for i, x in enumerate(r["line_ids"]) if not x]
    if len(todo) > 1 and getattr(client, "bulk", False):
        # One call for every line of the send (Clover's bulk_line_items) instead of one per line. Its answer
        # lists the new lines in the order sent. A refusal falls back to one line at a time (nothing added);
        # an unclear answer is checked like any other (the lines that appeared are adopted, never re-added).
        res = client.add_line_items_bulk(oid, [_add_line_body(r["lines"][i], held=held, priced=True) for i in todo])
        got = res.body if res.ok and isinstance(res.body, list) else None
        if got is not None and len(got) == len(todo) and all((x or {}).get("id") for x in got):
            for i, li in zip(todo, got):
                r["line_ids"][i] = li["id"]
            _store_rounds(db, order, rounds)
        elif res.uncertain or res.ok:
            return stop(ORDER_UNCERTAIN, res.message or "No clear answer from Clover.")
    for i, ln in enumerate(r["lines"]):
        if r["line_ids"][i]:
            continue
        res = client.add_line_item(oid, _add_line_body(ln, held=held))
        if res.ok and (res.body or {}).get("id"):
            r["line_ids"][i] = res.body["id"]
            _store_rounds(db, order, rounds)
            continue
        if res.uncertain or res.ok:
            return stop(ORDER_UNCERTAIN, res.message or "No clear answer from Clover.")
        added = sum(1 for x in r["line_ids"] if x)
        return stop(ORDER_FAILED, f"Clover refused {ln['name']} ({res.status}): {res.message}"
                    + (f" {added} line(s) of this send are already on the order." if added else ""))

    if any(ln.get("modifiers") for ln in r["lines"]):
        seen = client.get_order(oid)
        if not seen.ok:
            return stop(ORDER_UNCERTAIN, f"Could not check Clover: {seen.message}")
        on_clover = {li["id"]: li for li in _clover_lines(seen.body)}
        for i, ln in enumerate(r["lines"]):
            li = on_clover.get(r["line_ids"][i])
            if li is None:
                return stop(ORDER_UNCERTAIN, f"{ln['name']} is not on the Clover order any more.")
            have = {((mo.get("modifier") or {}).get("id")) for mo in (li.get("modifications") or {}).get("elements", [])}
            for mo in ln.get("modifiers") or []:
                if mo["id"] in have:
                    continue
                res = client.add_modification(oid, li["id"], {"modifier": {"id": mo["id"]}, "name": mo["name"],
                                                              "amount": int(mo["price"])})
                if not res.ok:
                    if res.uncertain:
                        return stop(ORDER_UNCERTAIN, res.message or "No clear answer from Clover.")
                    return stop(ORDER_FAILED, f"Clover refused {mo['name']} on {ln['name']} ({res.status}): {res.message}")
                have.add(mo["id"])

    r.update(state=ORDER_CREATED, message="")
    _take(db, assignment.id, r.get("uids"), new_key=not held)
    _store_rounds(db, order, rounds)
    _raise_total(db, client, order, idx)
    if held:
        return order                                   # on the bill, waiting: printed only when fired
    return request_round_print(db, client, order, rounds[idx]["n"])


def _raise_total(db, client, order: PosOrder, idx: int) -> None:
    """Best effort: a failure is recorded (the Clover station recalculates the order when it opens it)."""
    rounds = _rounds(order)
    r = rounds[idx]
    if r.get("total_state") == "SET":
        return
    if r.get("total_target") is None:
        seen = client.get_order(order.clover_order_id)
        price = client.checkout_total(build_cart(r["lines"], title="", note=""))
        if not (seen.ok and price.ok and isinstance((price.body or {}).get("total"), int)):
            r["total_state"] = "FAILED"
            _store_rounds(db, order, rounds)
            return
        r["total_target"] = int((seen.body or {}).get("total") or 0) + int(price.body["total"])
        _store_rounds(db, order, rounds)
    res = client.update_order(order.clover_order_id, {"total": r["total_target"]})
    r["total_state"] = "SET" if res.ok else "FAILED"
    _store_rounds(db, order, rounds)


def request_round_print(db, client, order: PosOrder, n: int, *, retry: bool = False) -> PosOrder:
    """Kitchen print of a round: same rules as the first send (never re-sent once accepted)."""
    rounds = _rounds(order)
    r = next((x for x in rounds if x["n"] == n), None)
    if r is None or r["state"] != ORDER_CREATED or (r.get("held") and not r.get("fired")):
        raise PosError("no_round")
    now = _now()
    asked = _aware(datetime.fromisoformat(r["print_requested_at"])) if r.get("print_requested_at") else None
    if (r["print_state"] == PRINT_SENDING and asked and now - asked < PRINT_LEASE) or \
            r["print_state"] in (PRINT_REQUESTED, PRINT_PRINTED) or (r["print_state"] != PRINT_NONE and not retry):
        db.commit()
        return order
    r.update(print_state=PRINT_SENDING, print_requested_at=now.isoformat())
    _store_rounds(db, order, rounds)
    res = client.print_order(order.clover_order_id)
    if res.ok:
        r.update(print_state=PRINT_REQUESTED, print_event_id=(res.body or {}).get("id"),
                 print_message=str((res.body or {}).get("state") or ""))
    elif res.uncertain:
        r.update(print_state=PRINT_UNCERTAIN, print_message=res.message or "No clear answer from Clover.")
    else:
        r.update(print_state=PRINT_FAILED, print_message=f"Clover refused the print request ({res.status}): {res.message}")
    _store_rounds(db, order, rounds)
    return order


def round_for_key(order: PosOrder, submission_key: str) -> dict | None:
    """The round started with this key, if any (a retry re-uses its lines, never the tablet's new draft)."""
    for r in _rounds(order):
        if submission_key and r.get("key") == submission_key[:64]:
            return r
    return None


# ---------------------------------------------------------------------------
# Void one sent item (Shelbi, 16 Dec 2026): a manager approves, the line comes off the Clover order
# ---------------------------------------------------------------------------
#
# A sent item is named by its place in what was sent: "1:0" is the first line of the first send, "3:1" the
# second line of the third. The void is written in the order's payload ("voids") before Clover is called and
# carries the Clover line id and the new total, so a repeated tap or a retry after an unclear answer finishes
# the same void and can never take a second item off. Clover does not lower the total by itself when a line is
# deleted; the new total is the old one less Clover's own price of the line. The kitchen and bar screens show
# the item as REMOVED because it is no longer on the Clover order.

VOIDING, VOIDED = "VOIDING", "VOIDED"
VOID_REASON_MAX = 200


def _voids(order: PosOrder) -> list[dict]:
    return copy.deepcopy((order.payload or {}).get("voids") or [])


def _store_voids(db, order: PosOrder, voids: list[dict]) -> None:
    payload = copy.deepcopy(order.payload or {})
    payload["voids"] = copy.deepcopy(voids)
    order.payload = payload
    order.updated_at = _now()
    db.commit()


def _sent_line(order: PosOrder, ref: str) -> tuple[dict, str | None]:
    """The sent line named by `ref` and, for a later send, its Clover line id."""
    try:
        n, i = (int(x) for x in str(ref).split(":"))
    except ValueError:
        raise PosError("void_unknown")
    if n == 1:
        lines, ids = (order.payload or {}).get("lines") or [], None
    else:
        r = next((r for r in _rounds(order) if r["n"] == n and r["state"] == ORDER_CREATED), None)
        lines, ids = (r["lines"], r["line_ids"]) if r else ([], None)
    if not 0 <= i < len(lines):
        raise PosError("void_unknown")
    return lines[i], (ids[i] if ids else None)


def _mod_ids(clover_line: dict) -> list[str]:
    return sorted(str((mo.get("modifier") or {}).get("id")) for mo in (clover_line.get("modifications") or {}).get("elements", []))


def void_line(db, client, *, assignment: PosTableAssignment, ref: str, reason: str, by: str) -> PosOrder:
    """Takes one sent item off the Clover order. The caller has checked the manager's approval and holds
    the assignment row. Raises PosError; nothing is recorded as voided unless Clover no longer has the line."""
    order = order_for_assignment(db, assignment.id)
    if order is None or order.order_state != ORDER_CREATED or not order.clover_order_id:
        raise PosError("no_order")
    if any(r["state"] != ORDER_CREATED for r in _rounds(order)):
        raise PosError("round_pending")
    reason = " ".join((reason or "").split())[:VOID_REASON_MAX]
    voids = _voids(order)
    v = next((x for x in voids if x["ref"] == ref), None)
    if v is not None and v["state"] == VOIDED and v.get("total_state") == "SET":
        return order
    if v is None and not reason:
        raise PosError("void_reason")
    line, line_id = _sent_line(order, ref)
    oid = order.clover_order_id
    seen = client.get_order(oid)
    if not seen.ok:
        raise PosError("clover_read")
    if str((seen.body or {}).get("paymentState") or "OPEN").upper() != "OPEN":
        raise PosError("void_paid")                        # a paid or part-paid bill is a refund, on the station
    on_clover = {li["id"]: li for li in _clover_lines(seen.body)}
    if v is None:
        if line_id is None:
            taken = {x["line_id"] for x in voids} | {x for r in _rounds(order) for x in r["line_ids"] if x}
            want = sorted(str(x) for x in line.get("modifier_ids") or [])
            line_id = next((i for i, li in on_clover.items() if i not in taken
                            and (li.get("item") or {}).get("id") == line["item_id"]
                            and (li.get("note") or "") == line_note(line) and _mod_ids(li) == want), None)
        if line_id is None or line_id not in on_clover:
            raise PosError("void_missing")
        price = client.checkout_total(build_cart([line], title="", note=""))
        if not (price.ok and isinstance((price.body or {}).get("total"), int)):
            raise PosError("clover_read")
        v = {"ref": ref, "line_id": line_id, "name": line["name"], "reason": reason, "by": by,
             "at": _now().isoformat(), "state": VOIDING, "total_state": "",
             "total_target": max(0, int((seen.body or {}).get("total") or 0) - int(price.body["total"]))}
        voids.append(v)
        _store_voids(db, order, voids)                     # written before Clover is called
    if v["line_id"] in on_clover:
        res = client.delete_line_item(oid, v["line_id"])
        if not res.ok and res.status != 404:
            if not res.uncertain:
                _store_voids(db, order, [x for x in voids if x is not v])   # refused: the item is still there
                raise PosError("void_refused")
            again = client.get_order(oid)
            if not again.ok:
                raise PosError("void_unclear")             # stays VOIDING: the next tap finishes this same void
            if any(li["id"] == v["line_id"] for li in _clover_lines(again.body)):
                _store_voids(db, order, [x for x in voids if x is not v])
                raise PosError("void_refused")
    v["state"] = VOIDED
    _store_voids(db, order, voids)
    res = client.update_order(oid, {"total": v["total_target"]})
    v["total_state"] = "SET" if res.ok else "FAILED"
    _store_voids(db, order, voids)
    return order


def close_table(db, client, *, assignment: PosTableAssignment) -> dict:
    """Frees a table whose order is on Clover, once Clover reports it paid. `assignment` must be locked.
    Nothing is deleted: the assignment and its Table Service are closed with the time."""
    order = order_for_assignment(db, assignment.id)
    if order is None:
        raise PosError("no_order")                     # nothing was sent: "Give table back" is the way
    if order.order_state != ORDER_CREATED or not order.clover_order_id:
        raise PosError("order_pending")
    if any(r["state"] != ORDER_CREATED for r in _rounds(order)):
        raise PosError("round_pending")
    seen = client.get_order(order.clover_order_id)
    gone = not seen.ok and seen.status == 404
    if not seen.ok and not gone:
        raise PosError("clover_read")
    if not gone and not _is_paid(seen.body) and int((seen.body or {}).get("total") or 0) != 0:
        raise PosError("not_paid")
    _close_assignment(db, assignment, order, how="server")
    return {"closed": True, "clover_order_missing": gone}


def _close_assignment(db, assignment: PosTableAssignment, order: PosOrder | None, *, how: str, by: str = "",
                      unpaid: bool = False) -> None:
    """Closes a table the same way for every path (Close table, paid on Clover, a manager). Nothing is deleted,
    here or on Clover: the assignment and its Table Service get the closing time, what was still in the draft
    is set aside (kept on the draft row, not sent), and who closed it is written on the order. Commits."""
    from . import drafts
    now = _now()
    assignment.status, assignment.closed_at = ASSIGNMENT_CLOSED, now
    ts = db.get(m.TableService, assignment.table_service_id) if assignment.table_service_id else None
    if ts is not None:
        ts.closed_at = now
    record = {"how": how, "by": (by or "")[:120], "at": now.isoformat(), "unpaid": bool(unpaid)}
    if drafts.available(db):
        record["dropped"] = drafts.set_aside(db, assignment.id, record)
    if order is not None:
        order.payload = {**(order.payload or {}), "closed": record}
    db.commit()


# ---------------------------------------------------------------------------
# A table frees itself once the guests paid, and a manager can free any table (Shelbi, 18 Dec 2026)
# ---------------------------------------------------------------------------
#
# Until now a table stayed taken (gray, with the server's name, on every tablet) until its server tapped Close
# table, even after the guests had paid; if the server forgot or went home, nobody could free it.
#
# Paid on Clover: where the answer comes from. The Mount Dora order reader of the kitchen screens (Kitchen Board
# sync, every 15 seconds) already writes every Clover order it reads into `orders`, payment state included, and
# notes the time of its last complete read on `kitchen_boards.last_sync`. Paying on Clover changes the order,
# so the reader has the payment within about 15 to 20 seconds. That copy is used first: no Clover call at all.
# Only when it says nothing (the reader is behind by more than PAID_FRESH, or has no copy of that bill) is
# Clover asked directly, at most once per table every CLOVER_CHECK_EVERY seconds per web worker.
#
# A table is freed only when every send is finished and Clover shows the bill PAID. If something the guests
# ordered was never sent (still in the draft, or waiting on the bill for Send now), the table is NOT freed: it
# is flagged "paid, N not sent" so the server sends or removes them, and the next look frees it.
# A bill that is not paid, or was deleted on Clover, is left to the server (Close table) or a manager.

PAID_FRESH = timedelta(minutes=2)       # the reader's copy counts only if its last complete read is this recent
CLOVER_CHECK_EVERY = 60                 # seconds between two direct Clover looks at the same table, per worker

_checked_at: dict[int, float] = {}
_BOARDS_TABLE: dict[str, bool] = {}


def _boards_table(db) -> bool:
    key = str(db.get_bind().url)
    if not _BOARDS_TABLE.get(key):
        from sqlalchemy import inspect
        try:
            _BOARDS_TABLE[key] = inspect(db.connection()).has_table("kitchen_boards")
        except Exception:
            db.rollback()
            _BOARDS_TABLE[key] = False
    return _BOARDS_TABLE[key]


def paid_from_reader(db, location_id: int, clover_order_id: str, now: datetime | None = None) -> bool | None:
    """True or False from the order reader's copy; None when that copy cannot be trusted or is missing."""
    from sqlalchemy import text
    if not clover_order_id or not _boards_table(db):
        return None
    row = db.execute(select(m.Order.payment_state).where(
        m.Order.location_id == location_id, m.Order.source_order_id == clover_order_id)).first()
    if row is not None and str(row.payment_state or "").upper() == "PAID":
        return True
    last = db.execute(text("SELECT last_sync FROM kitchen_boards WHERE location_id = :loc"), {"loc": location_id}).scalar()
    if isinstance(last, str):
        last = datetime.fromisoformat(last)
    last = _aware(last)
    if row is None or last is None or (now or _now()) - last > PAID_FRESH:
        return None
    return False


def may_ask_clover(assignment_id: int, now_ts: float) -> bool:
    """At most one direct Clover look per table every CLOVER_CHECK_EVERY seconds (in this worker)."""
    last = _checked_at.get(assignment_id)
    if last is not None and now_ts - last < CLOVER_CHECK_EVERY:
        return False
    _checked_at[assignment_id] = now_ts
    if len(_checked_at) > 500:
        for k in sorted(_checked_at, key=_checked_at.get)[:250]:
            _checked_at.pop(k, None)
    return True


def _sends_done(order: PosOrder | None) -> bool:
    return (order is not None and order.order_state == ORDER_CREATED and bool(order.clover_order_id)
            and all(r["state"] == ORDER_CREATED for r in _rounds(order)))


def paid_candidates(db, location_id: int) -> list[int]:
    """Open tables of this location whose sends are all on Clover (cheap read, no lock, no Clover call)."""
    rows = db.execute(select(PosTableAssignment.id, PosOrder).join(PosOrder, PosOrder.assignment_id == PosTableAssignment.id)
                      .where(PosTableAssignment.location_id == location_id,
                             PosTableAssignment.status == ASSIGNMENT_OPEN)).all()
    return [aid for aid, order in rows if _sends_done(order)]


def unsent_items(db, assignment: PosTableAssignment, order: PosOrder | None) -> list[dict]:
    """What the guests ordered that the kitchen and bar never got: lines still in the draft, and items waiting
    on the bill for Send now (voided ones not counted). Each {item_id, name, qty, waiting, on_bill}."""
    from . import drafts
    out = []
    if drafts.available(db):
        for ln in drafts.get(db, assignment.id)["lines"]:
            out.append({"item_id": ln["item_id"], "name": "", "qty": int(ln.get("qty") or 1),
                        "waiting": bool(ln.get("hold")), "on_bill": False})
    if order is not None:
        gone = {v["ref"] for v in _voids(order) if v.get("state") == VOIDED}
        for r in _held(order):
            for i, ln in enumerate(r.get("lines") or []):
                if f"{r['n']}:{i}" not in gone:
                    out.append({"item_id": ln.get("item_id") or "", "name": ln.get("name") or "", "qty": 1,
                                "waiting": True, "on_bill": True})
    return out


def free_if_paid(db, client, assignment_id: int, *, now_ts: float | None = None) -> str | None:
    """Frees one table if Clover shows its bill paid. Returns "closed", "unsent" (paid, but something was never
    sent: flagged, not freed) or None (not paid, not known yet, or nothing to do). `client` may be None: then
    only the reader's copy is used."""
    import time as _time
    a = db.get(PosTableAssignment, assignment_id)
    order = order_for_assignment(db, assignment_id) if a is not None and a.status == ASSIGNMENT_OPEN else None
    if not _sends_done(order):
        db.rollback()
        return None
    paid = paid_from_reader(db, a.location_id, order.clover_order_id)
    if paid is None and client is not None and may_ask_clover(assignment_id, _time.time() if now_ts is None else now_ts):
        seen = client.get_order(order.clover_order_id)
        paid = _is_paid(seen.body) if seen.ok else None
    if not paid:
        db.rollback()
        return None
    a = db.scalars(select(PosTableAssignment).where(PosTableAssignment.id == assignment_id).with_for_update()
                   .execution_options(populate_existing=True)).first()
    order = order_for_assignment(db, assignment_id) if a is not None and a.status == ASSIGNMENT_OPEN else None
    if not _sends_done(order):                         # changed meanwhile (a new send started): next look
        db.rollback()
        return None
    left = unsent_items(db, a, order)
    if left:
        n = sum(x["qty"] for x in left)
        if ((order.payload or {}).get("paid_unsent") or {}).get("n") != n:
            order.payload = {**(order.payload or {}), "paid_unsent": {"n": n, "at": _now().isoformat()}}
        db.commit()
        return "unsent"
    _close_assignment(db, a, order, how="paid", by="Clover: paid")
    return "closed"


def table_to_free(db, *, location_id: int, physical_table_id: int, lock: bool = False) -> PosTableAssignment | None:
    stmt = select(PosTableAssignment).where(PosTableAssignment.location_id == location_id,
                                            PosTableAssignment.physical_table_id == physical_table_id,
                                            PosTableAssignment.status == ASSIGNMENT_OPEN)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.scalars(stmt).first()


def free_check(db, client, *, location_id: int, physical_table_id: int) -> dict:
    """What a manager sees before freeing a table: who has it, whether its bill is paid, what was never sent.
    Reads only (the reader's copy first, then one Clover look if needed)."""
    a = table_to_free(db, location_id=location_id, physical_table_id=physical_table_id)
    if a is None:
        raise PosError("not_taken")
    order = order_for_assignment(db, a.id)
    bill = "none"
    if order is not None and order.clover_order_id:
        paid = paid_from_reader(db, location_id, order.clover_order_id)
        if paid is None and client is not None:
            seen = client.get_order(order.clover_order_id)
            paid = _is_paid(seen.body) if seen.ok else (False if seen.status == 404 else None)
        bill = "paid" if paid else ("unknown" if paid is None else "unpaid")
    elif order is not None and order.order_state != ORDER_FAILED:
        bill = "unknown"                               # a send was started and never confirmed
    table = db.get(m.PhysicalTable, a.physical_table_id)
    return {"assignment_id": a.id, "table": table_label(table) if table else "", "holder": _holder(db, a),
            "bill": bill, "unsent": unsent_items(db, a, order)}


def free_table(db, *, location_id: int, physical_table_id: int, by: str, bill: str = "") -> dict:
    """A manager frees a table (after the manager passcode). Nothing on Clover is touched: an unpaid bill stays
    there as it is. Commits."""
    a = table_to_free(db, location_id=location_id, physical_table_id=physical_table_id, lock=True)
    if a is None:
        db.rollback()
        raise PosError("not_taken")
    order = order_for_assignment(db, a.id)
    _close_assignment(db, a, order, how="manager", by=by, unpaid=bill != "paid")
    return {"closed": True, "assignment_id": a.id}


def order_view(order: PosOrder | None) -> dict | None:
    if order is None:
        return None
    gone = {v["ref"]: v for v in _voids(order)}

    def shown(n, lines):
        return [dict(ln, ref=f"{n}:{i}", voided=(gone.get(f"{n}:{i}") or {}).get("state") == VOIDED,
                     void_total_failed=(gone.get(f"{n}:{i}") or {}).get("total_state") == "FAILED")
                for i, ln in enumerate(lines or [])]

    rounds = [dict({k: r.get(k) for k in ("n", "state", "message", "lines", "print_state", "print_message",
                                          "total_state", "dropped", "held", "fired", "fire_message")},
                   lines=shown(r.get("n"), r.get("lines")), partial=any(r.get("line_ids") or []),
                   # an unfinished send can be finished from any tablet: it needs its key
                   key=(r.get("key") if r.get("state") != ORDER_CREATED else None))
              for r in _rounds(order)]
    return {"order_state": order.order_state, "order_message": order.order_message,
            "clover_order_id": order.clover_order_id, "employee_state": order.employee_state,
            "print_state": order.print_state, "print_message": order.print_message,
            "print_event_id": order.print_event_id, "print_device_id": order.print_device_id,
            "lines": shown(1, (order.payload or {}).get("lines")), "attempts": order.attempts, "rounds": rounds,
            "attached": (order.payload or {}).get("attached"), "choices": (order.payload or {}).get("choices") or [],
            "submission_key": order.submission_key if order.order_state in (ORDER_SUBMITTING, ORDER_UNCERTAIN) else None,
            "waiting": waiting_on_bill(order),
            "paid_unsent": ((order.payload or {}).get("paid_unsent") or {}).get("n") or 0}


# ---------------------------------------------------------------------------
# Waiting items on the bill (Shelbi, 18 Dec 2026)
# ---------------------------------------------------------------------------
#
# An item set to "wait until the kitchen releases the food" (a dessert) used to stay only on the tablet until it
# was sent. Now, when the table's order is on Clover, it goes on the bill at once as a HELD round: the lines are
# added marked printed (see _add_line_body), so neither the next print nor the kitchen and bar screens show them,
# and the bill is complete if the guests pay first. "Send now" fires them: the printed mark is cleared, one print
# request prints them, and the screens show them. A void still takes a waiting item off the bill.


def _held(order: PosOrder) -> list[dict]:
    return [r for r in _rounds(order) if r.get("held") and r.get("state") == ORDER_CREATED and not r.get("fired")]


def waiting_on_bill(order: PosOrder | None) -> int:
    """Items on the bill that still wait for Send now (voided ones not counted)."""
    if order is None:
        return 0
    gone = {v["ref"] for v in _voids(order) if v.get("state") == VOIDED}
    return sum(1 for r in _held(order) for i, _ in enumerate(r.get("lines") or []) if f"{r['n']}:{i}" not in gone)


def held_line_ids(order: PosOrder | None) -> set[str]:
    """Clover line ids on the bill that wait (the kitchen and bar screens never show them)."""
    return {x for r in (_held(order) if order is not None else []) for x in r.get("line_ids") or [] if x}


def held_to_put(db, assignment: PosTableAssignment, uids) -> tuple[list[dict], list[str]]:
    """The waiting lines of the server's draft named by `uids` and not carried by any round yet, expanded one
    per unit for `validate_lines`, and their uids. Built from the server's own draft, so two sends naming the
    same dessert can never put it on the bill twice. `assignment` must be locked."""
    from . import drafts
    want = {str(u) for u in uids or []}
    if not want or not drafts.available(db):
        return [], []
    order = order_for_assignment(db, assignment.id)
    claimed = {u for r in (_rounds(order) if order is not None else []) for u in r.get("uids") or []}
    use = [ln for ln in drafts.get(db, assignment.id)["lines"] if ln["uid"] in want and ln.get("hold") and ln["uid"] not in claimed]
    raw = [{"item_id": ln["item_id"], "modifier_ids": ln["modifier_ids"], "note": ln["note"], "pivot": ln["pivot"]}
           for ln in use for _ in range(int(ln.get("qty") or 1))]
    return raw, [ln["uid"] for ln in use]


def fire_held(db, client, *, assignment: PosTableAssignment) -> PosOrder:
    """Send now: every waiting item of the table goes to the kitchen (and the bar). `assignment` must be locked.
    The fired rounds are recorded before the print is asked, so a repeated tap never prints twice; the print
    itself follows the same rules as any round (retry from the result screen)."""
    order = order_for_assignment(db, assignment.id)
    if order is None or order.order_state != ORDER_CREATED or not order.clover_order_id:
        raise PosError("no_order")
    rounds = _rounds(order)
    todo = [r for r in rounds if r.get("held") and r.get("state") == ORDER_CREATED and not r.get("fired")]
    if not todo:
        db.commit()
        return order
    oid = order.clover_order_id
    seen = client.get_order(oid)
    if not seen.ok:
        raise PosError("clover_read")
    on_clover = {li["id"] for li in _clover_lines(seen.body)}
    voided = {v["line_id"] for v in _voids(order) if v.get("state") == VOIDED}
    now = _now()
    live = []
    for r in todo:
        cleared = r.setdefault("unmarked", [])
        keep = [lid for lid in r.get("line_ids") or [] if lid and lid not in voided and lid in on_clover]
        for lid in keep:
            if lid in cleared:
                continue
            res = client.update_line_item(oid, lid, {"printed": False})
            if res.ok:
                cleared.append(lid)
            else:
                # Clover kept the mark: the screens still show the item, the paper ticket may not print it.
                r["fire_message"] = "fire_paper"
        r.update(fired=True, fired_at=now.isoformat(), print_state=PRINT_NONE)
        if keep:
            live.append(r)
        else:
            r.update(print_state=PRINT_PRINTED, print_message="nothing left: voided")   # no empty ticket
    _store_rounds(db, order, rounds)                  # the screens see them from here
    todo = live
    if not todo:
        return order
    first = todo[0]["n"]
    order = request_round_print(db, client, order, first)
    rounds = _rounds(order)
    src = next(r for r in rounds if r["n"] == first)
    for r in rounds:
        if r["n"] in {x["n"] for x in todo[1:]}:
            # one print request prints every line no longer marked printed: the other rounds share it
            r.update({k: src.get(k) for k in ("print_state", "print_event_id", "print_message", "print_requested_at")})
    _store_rounds(db, order, rounds)
    return order


# ---------------------------------------------------------------------------
# Unclear sends finished by the server (Shelbi, 18 Dec 2026)
# ---------------------------------------------------------------------------
#
# A send Clover did not answer clearly used to wait for the server to tap "Check and send again". On a busy night
# the server has walked away. Now the server finishes it by itself, with exactly the same steps as that button
# (look for the order by its marker first, adopt the lines already added, never create a second order or add a
# line twice), after FINISH_AFTER and at most FINISH_MAX_ATTEMPTS times. A refused send (FAILED) still waits for
# a person: something has to be changed first.


def _stale(value, now) -> bool:
    value = _aware(value)
    return value is not None and now - value >= FINISH_AFTER


def unfinished(db, location_id: int) -> list[int]:
    """Open tables of this location with a send to finish (cheap read, no lock, no Clover call)."""
    now = _now()
    out = []
    rows = db.execute(select(PosTableAssignment.id, PosOrder).join(PosOrder, PosOrder.assignment_id == PosTableAssignment.id)
                      .where(PosTableAssignment.location_id == location_id,
                             PosTableAssignment.status == ASSIGNMENT_OPEN)).all()
    for aid, order in rows:
        if _finish_step(order, now):
            out.append(aid)
    return out


def _finish_step(order: PosOrder, now) -> str | None:
    if order.order_state == ORDER_UNCERTAIN and _stale(order.attempt_started_at, now) \
            and (order.attempts or 0) < FINISH_MAX_ATTEMPTS:
        return "order"
    if order.order_state == ORDER_SUBMITTING and _aware(order.attempt_started_at) \
            and now - _aware(order.attempt_started_at) >= SUBMIT_LEASE and (order.attempts or 0) < FINISH_MAX_ATTEMPTS:
        return "order"
    if order.order_state != ORDER_CREATED:
        return None
    if order.print_state == PRINT_NONE and not (order.payload or {}).get("attached") and _stale(order.updated_at, now):
        return "print"
    for r in _rounds(order):
        started = datetime.fromisoformat(r["started_at"]) if r.get("started_at") else None
        if int(r.get("attempts") or 0) >= FINISH_MAX_ATTEMPTS:
            continue
        if r["state"] == ORDER_UNCERTAIN and _stale(started, now):
            return "round"
        if r["state"] == ORDER_SUBMITTING and started and now - _aware(started) >= SUBMIT_LEASE:
            return "round"
        if r["state"] == ORDER_CREATED and r.get("print_state") == PRINT_NONE and (not r.get("held") or r.get("fired")) \
                and _stale(order.updated_at, now):
            return "round_print"
    return None


def finish_unclear(db, client, assignment_id: int) -> str | None:
    """Finishes one table's unclear send, if it still needs it. Returns what was done (for the log)."""
    a = db.scalars(select(PosTableAssignment).where(PosTableAssignment.id == assignment_id).with_for_update()
                   .execution_options(populate_existing=True)).first()
    if a is None or a.status != ASSIGNMENT_OPEN:
        db.rollback()
        return None
    order = order_for_assignment(db, a.id)
    step = _finish_step(order, _now()) if order is not None else None
    if step is None:
        db.commit()
        return None
    if step == "order":
        p = order.payload or {}
        account = db.get(m.RFOneAccount, order.account_id)
        submit(db, client, assignment=a, account=account, lines=p.get("lines") or [], submission_key=order.submission_key,
               table=p.get("table") or "", uids=p.get("uids"))
    elif step == "print":
        db.commit()
        request_print(db, client, order)
    else:
        for r in _rounds(order):
            if r["state"] in (ORDER_UNCERTAIN, ORDER_SUBMITTING):
                add_round(db, client, assignment=a, lines=[], submission_key=r["key"])
                break
            if step == "round_print" and r["state"] == ORDER_CREATED and r.get("print_state") == PRINT_NONE \
                    and (not r.get("held") or r.get("fired")):
                db.commit()
                request_round_print(db, client, order, r["n"])
                break
        else:
            db.commit()
    return step
