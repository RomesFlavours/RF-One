"""MONTHLY_STAFF_CHECK_001 (Shelbi, 22 Dec 2026): once a month the people in charge are asked who no longer works here.

On the first days of a month (1st to 7th, after 09:00 New York) one email goes to everybody who can
already mark a person as no longer working (administrators of Employees, and of RF-One) and has an email. It names the people with no shift at either restaurant in the month that ended and links to
the page where they mark each one "Still works here" or "No longer works here". Nobody is ever removed
automatically: only their answer dismisses somebody (the same action as Registry > Dismiss person).

Listed: people with an open Registry role, not dismissed. Not listed: managers and owners (they may not clock in)
and people who were given their role after the month began. With nobody to list no email is sent. If shifts have
stopped arriving from Clover the email waits, or everybody would look absent.

One email a month for all workers: the turn is one UPDATE on the month's row (migration m1e120261222). If no
address could be reached it is tried again the next day. RFONE_MONTHLY_STAFF_CHECK=0 switches the email off.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import JSON, Boolean, Integer, String, func, inspect, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from . import access_profiles as profiles
from . import employee_directory as directory
from . import models as m
from . import rfone_web_session as shared_session

ENV = "RFONE_MONTHLY_STAFF_CHECK"
ZONE = ZoneInfo("America/New_York")
HOUR, LAST_DAY, LOOK_EVERY, FRESH_DAYS = 9, 7, 300, 4
MANAGER_ROLES = ("Manager", "General Manager")
MONTHS_IT = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
             "ottobre", "novembre", "dicembre")


class MonthlyStaffCheck(m.Base):
    """One row per month that ended: the email's turn and result, and the "still works here" answers
    ({card id: account id})."""
    __tablename__ = "registry_monthly_staff_checks"
    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    tried_day: Mapped[str | None] = mapped_column(String(10), nullable=True)
    sent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    still_here: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)


_STATE = {"last_look": 0.0, "done_day": None, "running": False}
_LOCK = threading.Lock()


def _it() -> bool:
    return os.environ.get("RFONE_UI_LANGUAGE") == "it"


def _t(en: str, it: str) -> str:
    return it if _it() else en


def enabled() -> bool:
    return os.environ.get(ENV, "").strip() != "0"


def available(db) -> bool:
    return inspect(db.connection()).has_table(MonthlyStaffCheck.__tablename__)


def local(now_ts: float) -> datetime:
    return datetime.fromtimestamp(now_ts, timezone.utc).astimezone(ZONE)


def month_before(now_ts: float) -> str:
    return (local(now_ts).date().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def bounds(month: str) -> tuple[datetime, datetime]:
    first = date.fromisoformat(month + "-01")
    after = (first + timedelta(days=32)).replace(day=1)
    return tuple(datetime(d.year, d.month, 1, tzinfo=ZONE).astimezone(timezone.utc) for d in (first, after))


def month_name(month: str) -> str:
    first = date.fromisoformat(month + "-01")
    return f"{MONTHS_IT[first.month - 1]} {first.year}" if _it() else first.strftime("%B %Y")


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value


def open_roles(db) -> dict[int, list[tuple[str, str, datetime]]]:
    """card -> [(company name, role name, entered on)] for every open role."""
    out: dict = {}
    A, M = profiles.RoleProfileAssignment, profiles.CompanyMembership
    for employee_id, company, role, entered in db.execute(
            select(M.employee_id, profiles.CompanyContext.name, m.RestaurantRole.name, A.recorded_at)
            .join(A, A.membership_id == M.id).join(m.RestaurantRole, m.RestaurantRole.id == A.role_id)
            .join(profiles.CompanyContext, profiles.CompanyContext.id == M.company_id)
            .where(M.valid_to.is_(None), A.valid_to.is_(None), M.employee_id.is_not(None)).order_by(M.id, A.id)):
        out.setdefault(directory.resolve_employee_id(db, employee_id), []).append((company, role, _utc(entered)))
    return out


def no_shift(db, month: str) -> list[dict]:
    """The people to ask about: no shift at either restaurant in `month`, nor since. Read only."""
    start, _ = bounds(month)
    last = {}
    for e, at in db.execute(select(m.Shift.employee_id, func.max(m.Shift.clock_in)).where(
            m.Shift.employee_id.is_not(None)).group_by(m.Shift.employee_id)):
        card, at = directory.resolve_employee_id(db, e), _utc(at)
        if at and (card not in last or at > last[card]):
            last[card] = at
    owners = {directory.context_person_id(db, "RFONE_ACCOUNT", a) for a in db.scalars(
        select(m.RFOneAccount.id).where(m.RFOneAccount.is_owner.is_(True)))}
    row = db.get(MonthlyStaffCheck, month)
    answered = set((row.still_here or {}) if row else {})
    out = []
    for card_id, roles in open_roles(db).items():
        card = db.get(m.Employee, card_id)
        if (card is None or card.active is False or card_id in owners or str(card_id) in answered
                or any(role in MANAGER_ROLES for _, role, _ in roles)
                or min(entered for _, _, entered in roles) >= start
                or (card_id in last and last[card_id] >= start)):
            continue
        out.append({"card_id": card_id, "name": card.display_name or f"#{card_id}",
                    "where": ", ".join(dict.fromkeys(f"{role} ({company})" for company, role, _ in roles)),
                    "last_shift": last[card_id].astimezone(ZONE).date().isoformat() if card_id in last else ""})
    return sorted(out, key=lambda x: x["name"].lower())


def shifts_arriving(db, now_ts: float) -> bool:
    """Every restaurant that had shifts in the last 60 days has one in the last FRESH_DAYS."""
    now = datetime.fromtimestamp(now_ts, timezone.utc)
    latest = [_utc(at) for _, at in db.execute(select(m.Shift.location_id, func.max(m.Shift.clock_in)).where(
        m.Shift.location_id.is_not(None)).group_by(m.Shift.location_id))]
    latest = [at for at in latest if at and at >= now - timedelta(days=60)]
    return bool(latest) and min(latest) >= now - timedelta(days=FRESH_DAYS)


def may_answer(db, account) -> bool:
    """Who can already mark a person as no longer working: on Registry (RF-One administrators) or on the
    Employees page (its administrators)."""
    return bool(account is not None and account.status == "ACTIVE"
                and (account.is_admin or shared_session.account_is_domain_admin(db, account, "EMPLOYEES")))


def in_charge(db) -> list[m.RFOneAccount]:
    return [a for a in db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.status == "ACTIVE")
                                  .order_by(m.RFOneAccount.id)) if may_answer(db, a)]


def recipients(db) -> tuple[list[str], int]:
    """(addresses to write to, how many of the accounts have no email)."""
    to, missing = [], 0
    for account in in_charge(db):
        email = (account.email or account.contact_email or "").strip()
        if "@" not in email:
            missing += 1
        elif email.casefold() not in {x.casefold() for x in to}:
            to.append(email)
    return to, missing


def subject(month: str) -> str:
    return _t(f"RF-One: who no longer works with us? ({month_name(month)})",
              f"RF-One: chi non lavora più con noi? ({month_name(month)})")


def body(month: str, people: list[dict], base: str) -> str:
    def line(x):
        last = (_t(f"last shift {x['last_shift']}", f"ultimo turno {x['last_shift']}") if x["last_shift"]
                else _t("no shift recorded", "nessun turno registrato"))
        return f"  - {x['name']}, {x['where']}: {last}"
    return "\n".join([
        _t(f"These people had no shift in {month_name(month)}:", f"Queste persone non hanno fatto turni a {month_name(month)}:"), "",
        *[line(x) for x in people], "",
        _t("If someone no longer works with us, please mark them in RF-One so they are removed. If they still work here, "
           "mark that and they stay:",
           "Se qualcuno non lavora più con noi, segnalo in RF-One così viene tolto. Se lavora ancora qui, segnalo e resta:"),
        f"{(base or '').rstrip('/')}/staff-check", "",
        _t("Nobody is removed unless you mark them.", "Nessuno viene tolto se non lo segnate voi."), ""])


def _row(db, month: str) -> MonthlyStaffCheck:
    if db.get(MonthlyStaffCheck, month) is None:
        db.add(MonthlyStaffCheck(month=month, sent=0, done=False, still_here={}))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
    return db.get(MonthlyStaffCheck, month)


def look(factory, *, base: str = "", now_ts: float | None = None, sender=None) -> str:
    """Returns off, not_yet, missing, waiting (no fresh shifts), taken, nobody, no_address, failed or sent."""
    if not enabled():
        return "off"
    now = time.time() if now_ts is None else float(now_ts)
    at = local(now)
    if at.day > LAST_DAY or at.hour < HOUR:
        return "not_yet"
    month, today = month_before(now), at.date().isoformat()
    with factory() as db:
        if not available(db):
            return "missing"
        if not shifts_arriving(db, now):
            return "waiting"
        _row(db, month)
        db.rollback()
        claimed = db.execute(update(MonthlyStaffCheck).where(
            MonthlyStaffCheck.month == month, MonthlyStaffCheck.done.is_(False),
            or_(MonthlyStaffCheck.tried_day.is_(None), MonthlyStaffCheck.tried_day < today))
            .values(tried_day=today).execution_options(synchronize_session=False)).rowcount == 1
        db.commit()
        if not claimed:
            return "taken"
        people = no_shift(db, month)
        to, missing = recipients(db)
        text, title = body(month, people, base), subject(month)
        db.rollback()
        sent = 0
        if people:
            if sender is None:
                from .technical import account_email
                sender = account_email.send_email
            for address in to:
                try:
                    sender(to_address=address, subject=title, text_body=text)
                    sent += 1
                except Exception:
                    pass                     # the address is never logged; the counts are kept on the row
        outcome = "nobody" if not people else "sent" if sent else "failed" if to else "no_address"
        db.execute(update(MonthlyStaffCheck).where(MonthlyStaffCheck.month == month).values(
            sent=sent, done=outcome in ("nobody", "sent"),
            result={"outcome": outcome, "people": len(people), "recipients": len(to), "without_email": missing})
            .execution_options(synchronize_session=False))
        db.commit()
        return outcome


def answer(db, *, month: str, card_id: int, works_here: bool, account_id: int, today: str) -> str:
    """The answer for one person on the list. Returns the person's name; the caller commits."""
    listed = {x["card_id"]: x["name"] for x in no_shift(db, month)}
    if card_id not in listed:
        raise ValueError(_t("That person is no longer on this list.", "Quella persona non è più in questo elenco."))
    if works_here:
        _row(db, month)
        row = db.scalar(select(MonthlyStaffCheck).where(MonthlyStaffCheck.month == month).with_for_update()
                        .execution_options(populate_existing=True))
        row.still_here = {**(row.still_here or {}), str(card_id): account_id}
    else:
        profiles.dismiss_profile_person(db, f"employee:{card_id}", dismissal_date=today, actor=account_id)
    return listed[card_id]


def maybe_start(factory, *, base: str = "", logger=None, now_ts: float | None = None, sender=None) -> bool:
    """Called on web requests: cheap outside the first days of the month."""
    now = time.time() if now_ts is None else float(now_ts)
    at = local(now)
    today = at.date().isoformat()
    if not enabled() or at.day > LAST_DAY or at.hour < HOUR:
        return False
    with _LOCK:
        if _STATE["done_day"] == today or _STATE["running"] or now - _STATE["last_look"] < LOOK_EVERY:
            return False
        _STATE.update(last_look=now, running=True)

    def run():
        outcome = "failed"
        try:
            outcome = look(factory, base=base, now_ts=now, sender=sender)
        except Exception as exc:
            outcome = "error"
            if logger is not None:
                logger.warning("Monthly staff check could not run: %s", type(exc).__name__)
        finally:
            with _LOCK:
                _STATE["running"] = False
                if outcome not in ("error", "waiting", "missing"):
                    _STATE["done_day"] = today
    threading.Thread(target=run, name="monthly-staff-check", daemon=True).start()
    return True


def reset_for_tests() -> None:
    with _LOCK:
        _STATE.update(last_look=0.0, done_day=None, running=False)
