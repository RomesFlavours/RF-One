"""REGISTRY_DUPLICATE_WATCH_001 (Shelbi, 21 Dec 2026): the daily duplicate check.

People enter RF-One two ways: a manager adds them on the Clover device (the nightly Clover download then files a
Registry card by itself), or someone adds them in Registry (which can create the Clover employee). On 18 Dec this
gave Alexus Beyer, Isabelle Kopp and Giulia Pagliaro a second card and a second Clover employee. PR #61 blocks the
known paths; this check is the safety net, so a duplicate is caught the same day and fixed before anyone works a
shift on the wrong one.

What it finds (read only: it never merges, deletes or changes a card, a link or Clover):
1. Registry cards (canonical, merged ones excluded) with the same full name (word order, case and spacing ignored,
   the normalizer of employee_directory) or the same email (case ignored), where at least one card of the group is
   not dismissed or has a PRESENT Clover link.
2. Clover profiles: two or more PRESENT employee_clover_links at the same merchant whose names match the same way
   (the Clover snapshot name, else the card name), with different Clover IDs.
3. A pair a manager explicitly recorded as different people (Add person "Different person", case E, still valid
   for the card's current name, email and phone; or the "different person" answer kept for the Clover creation) is
   listed, marked "marked as different people", and not counted.

When: at most once a day, the first time a web request arrives after 07:00 America/New_York (after the nightly
Clover download), in a background thread. All web workers and instances share ONE run a day: the turn is one
UPDATE on the single registry_duplicate_watch row (migration r9d120261221). The result is kept on that row, so
pages read it without counting again. When something is unresolved, one email a day goes to every active owner or
administrator with an email, through RF-One's SMTP sending (technical/account_email.py, as Training). No email
when nothing is found. Before the migration is applied the check does nothing.

Switched off with RFONE_REGISTRY_DUPLICATE_WATCH=0 (on by default).
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from itertools import combinations
from zoneinfo import ZoneInfo

from sqlalchemy import JSON, Float, Integer, String, func, inspect, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from . import access_profiles as profiles
from . import employee_directory as directory
from . import models as m

ENV = "RFONE_REGISTRY_DUPLICATE_WATCH"
ZONE = ZoneInfo("America/New_York")
DAILY_HOUR = 7            # local time in New York: after the nightly Clover download
LOOK_EVERY = 60           # seconds between two looks at the shared row, per web worker
RUN_NOW_EVERY = 60        # "Run check now": at most once a minute, for all workers together
ROW_ID = 1


class RegistryDuplicateWatch(m.Base):
    """The daily duplicate check (migration r9d120261221): ONE row, shared by every web worker and instance.
    `claimed_day` (YYYY-MM-DD, New York) is taken by one UPDATE: the worker whose UPDATE changed the row runs the
    day's check. `run_now_at` (epoch) does the same for "Run check now". `emailed_day` is taken the same way
    before the day's email, so it goes out once. The last result is kept in `checked_at`, `unresolved`, `people`,
    `total` and `found` (the groups)."""
    __tablename__ = "registry_duplicate_watch"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claimed_day: Mapped[str | None] = mapped_column(String(10), nullable=True)
    claimed_at: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    run_now_at: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    checked_at: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    unresolved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    people: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    found: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    emailed_day: Mapped[str | None] = mapped_column(String(10), nullable=True)
    email_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)


_AVAILABLE: dict[str, bool] = {}
_STATE = {"last_look": 0.0, "done_day": None, "running": False}
_STATE_LOCK = threading.Lock()


def enabled() -> bool:
    return os.environ.get(ENV, "").strip() != "0"


def _it() -> bool:
    return os.environ.get("RFONE_UI_LANGUAGE") == "it"


def _t(en: str, it: str) -> str:
    return it if _it() else en


def available(db) -> bool:
    """Is the registry_duplicate_watch table there? Read once per database and process (False is read again)."""
    key = str(db.get_bind().url)
    if not _AVAILABLE.get(key):
        try:
            _AVAILABLE[key] = inspect(db.connection()).has_table(RegistryDuplicateWatch.__tablename__)
        except Exception:
            db.rollback()
            _AVAILABLE[key] = False
        db.rollback()
    return _AVAILABLE[key]


def reset_for_tests() -> None:
    _AVAILABLE.clear()
    with _STATE_LOCK:
        _STATE.update(last_look=0.0, done_day=None, running=False)


# ---------------------------------------------------------------------------
# What is found (read only)
# ---------------------------------------------------------------------------


def name_key(name) -> str:
    """The same name as registry_duplicates sees it: normalized, word order ignored."""
    return " ".join(sorted(directory._normalized(name or "").split()))


def email_key(email) -> str:
    return (email or "").strip().casefold() if isinstance(email, str) else ""


def _dismissed(card) -> bool:
    return card.active is False or getattr(card, "dismissed_at", None) is not None


def different_people(db, cards: dict[int, m.Employee]) -> tuple[set[frozenset], set[tuple[int, str]]]:
    """({card A, card B} pairs, (card, Clover ID) pairs) a manager explicitly recorded as different people, still
    valid for the card's current name, email and phone (the same rule as clover_role_sync.namesake_answers)."""
    from .clover_role_sync import RegistryCloverCreation
    cards_pairs: set[frozenset] = set()
    clover_pairs: set[tuple[int, str]] = set()
    latest: dict[int, m.EmployeeDirectoryEvent] = {}
    for event in db.scalars(select(m.EmployeeDirectoryEvent).where(
            m.EmployeeDirectoryEvent.action == "REGISTRY_DUPLICATE_IDENTITY").order_by(m.EmployeeDirectoryEvent.id)):
        if event.employee_id is not None:
            latest[directory.resolve_employee_id(db, event.employee_id)] = event
    for card_id, event in latest.items():
        card = cards.get(card_id)
        details = event.details or {}
        if card is None or details.get("identity") != profiles.identity_fingerprint(card):
            continue
        for other in details.get("registry_ids") or []:
            other = directory.resolve_employee_id(db, other)
            if other != card_id:
                cards_pairs.add(frozenset((card_id, other)))
    try:
        rows = list(db.scalars(select(RegistryCloverCreation).where(RegistryCloverCreation.confirmed.is_not(None))))
    except Exception:
        db.rollback()                       # registry_clover_creations not there yet
        rows = []
    for row in rows:
        card_id = directory.resolve_employee_id(db, row.employee_id)
        card = cards.get(card_id)
        confirmed = row.confirmed or {}
        if card is None or confirmed.get("identity") != profiles.identity_fingerprint(card):
            continue
        for clover_id in confirmed.get("clover_ids") or []:
            clover_pairs.add((card_id, str(clover_id)))
        for other in confirmed.get("registry_ids") or []:
            other = directory.resolve_employee_id(db, other)
            if other != card_id:
                cards_pairs.add(frozenset((card_id, other)))
    return cards_pairs, clover_pairs


def _shift_evidence(db, card_ids) -> dict[int, tuple[int, str]]:
    """card id -> (shifts recorded on the card, last clock-in date). Already in the database; Clover is not read."""
    if not card_ids:
        return {}
    out = {}
    for employee_id, count, last in db.execute(select(m.Shift.employee_id, func.count(m.Shift.id), func.max(m.Shift.clock_in))
                                               .where(m.Shift.employee_id.in_(list(card_ids))).group_by(m.Shift.employee_id)):
        day = ""
        if last is not None:
            if isinstance(last, str):
                day = last[:10]
            else:
                day = (last if last.tzinfo else last.replace(tzinfo=timezone.utc)).astimezone(ZONE).date().isoformat()
        out[employee_id] = (int(count or 0), day)
    return out


class _Union:
    def __init__(self):
        self.parent: dict = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def join(self, a, b):
        self.parent[self.find(a)] = self.find(b)


def find_duplicates(db) -> list[dict]:
    """Every possible duplicate group, Registry cards first, then Clover profiles. Read only."""
    cards = {c.id: c for c in db.scalars(directory.canonical_employees().order_by(m.Employee.id))}
    sites = {loc.id: loc.name for loc in db.scalars(select(m.Location))}
    present: dict[int, list[m.EmployeeCloverLink]] = {}
    links = list(db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.state == "PRESENT")
                            .order_by(m.EmployeeCloverLink.id)))
    owner_of: dict[int, int | None] = {}
    for link in links:
        owner = directory.resolve_employee_id(db, link.employee_id) if link.employee_id is not None else None
        owner_of[link.id] = owner if owner in cards else None
        if owner_of[link.id] is not None:
            present.setdefault(owner, []).append(link)
    card_pairs, clover_pairs = different_people(db, cards)

    # 1. Registry cards: same name or same email (connected: A~B by name and B~C by email is one group).
    union, by_name, by_email = _Union(), {}, {}
    for card in cards.values():
        if key := name_key(card.display_name):
            by_name.setdefault(key, []).append(card.id)
        if mail := email_key(card.email):
            by_email.setdefault(mail, []).append(card.id)
    for bucket in list(by_name.values()) + list(by_email.values()):
        for other in bucket[1:]:
            union.join(bucket[0], other)
    members: dict[int, list[int]] = {}
    for bucket in list(by_name.values()) + list(by_email.values()):
        if len(bucket) > 1:
            for card_id in bucket:
                members.setdefault(union.find(card_id), [])
                if card_id not in members[union.find(card_id)]:
                    members[union.find(card_id)].append(card_id)
    card_groups = []
    for ids in members.values():
        ids = sorted(ids)
        if not any(not _dismissed(cards[i]) or present.get(i) for i in ids):
            continue                         # everybody dismissed and gone from Clover: nothing to fix today
        matched = []
        if len({name_key(cards[i].display_name) for i in ids} - {""}) < len([i for i in ids if name_key(cards[i].display_name)]):
            matched.append("name")
        if len({email_key(cards[i].email) for i in ids} - {""}) < len([i for i in ids if email_key(cards[i].email)]):
            matched.append("email")
        card_groups.append((ids, matched))

    # 2. Clover profiles: two or more PRESENT Clover employees with the same name at the same merchant.
    clover_buckets: dict[tuple[str, str], list[m.EmployeeCloverLink]] = {}
    for link in links:
        owner = owner_of[link.id]
        name = str((link.snapshot or {}).get("name") or "").strip() if isinstance(link.snapshot, dict) else ""
        if not name and owner is not None:
            name = cards[owner].display_name or ""
        if key := name_key(name):
            clover_buckets.setdefault((link.merchant_id, key), []).append(link)
    clover_groups = [bucket for bucket in clover_buckets.values()
                     if len({link.external_employee_id for link in bucket}) > 1]

    evidence = _shift_evidence(db, {i for ids, _ in card_groups for i in ids}
                               | {owner_of[link.id] for bucket in clover_groups for link in bucket if owner_of[link.id]})

    def clover_of(card_id):
        return [{"site": sites.get(link.location_id, ""), "clover_id": link.external_employee_id} for link in present.get(card_id, [])]

    def card_member(card_id):
        card = cards[card_id]
        shifts, last = evidence.get(card_id, (0, ""))
        return {"card_id": card_id, "name": card.display_name or "", "email": card.email or "",
                "dismissed": _dismissed(card), "clover": clover_of(card_id), "shifts": shifts, "last_shift": last}

    out = []
    for ids, matched in card_groups:
        marked = all(frozenset(pair) in card_pairs for pair in combinations(ids, 2))
        out.append({"kind": "cards", "key": "cards:" + ",".join(map(str, ids)), "matched": matched,
                    "name": cards[ids[0]].display_name or "", "site": "", "marked_different": marked,
                    "members": [card_member(i) for i in ids]})
    for bucket in clover_groups:
        rows = []
        for link in bucket:
            owner = owner_of[link.id]
            card = cards.get(owner) if owner is not None else None
            shifts, last = evidence.get(owner, (0, "")) if owner is not None else (0, "")
            rows.append({"clover_id": link.external_employee_id,
                         "clover_name": str((link.snapshot or {}).get("name") or "") if isinstance(link.snapshot, dict) else "",
                         "site": sites.get(link.location_id, ""), "card_id": owner,
                         "name": (card.display_name or "") if card is not None else "",
                         "dismissed": _dismissed(card) if card is not None else False, "shifts": shifts, "last_shift": last})

        def different(a, b):
            if a["card_id"] is None or b["card_id"] is None or a["card_id"] == b["card_id"]:
                return False
            return (frozenset((a["card_id"], b["card_id"])) in card_pairs or (a["card_id"], b["clover_id"]) in clover_pairs
                    or (b["card_id"], a["clover_id"]) in clover_pairs)
        marked = all(different(a, b) for a, b in combinations(rows, 2))
        first = rows[0]
        out.append({"kind": "clover", "key": "clover:" + bucket[0].merchant_id + ":" + ",".join(sorted(r["clover_id"] for r in rows)),
                    "matched": ["name"], "name": first["clover_name"] or first["name"], "site": first["site"],
                    "marked_different": marked, "members": rows})
    return out


def count_people(groups: list[dict]) -> int:
    """Unresolved groups counted as people: the cards group and the Clover group of the same person (Alexus:
    two cards, each with its own Clover employee) are one person to fix."""
    union = _Union()
    open_groups = [g for g in groups if not g.get("marked_different")]
    for index, group in enumerate(open_groups):
        union.find(("g", index))
        for member in group["members"]:
            if member.get("card_id") is not None:
                union.join(("g", index), ("c", member["card_id"]))
    return len({union.find(("g", index)) for index in range(len(open_groups))})


# ---------------------------------------------------------------------------
# The shared row and the run
# ---------------------------------------------------------------------------


def local_day(now_ts: float) -> tuple[str, int]:
    at = datetime.fromtimestamp(now_ts, timezone.utc).astimezone(ZONE)
    return at.date().isoformat(), at.hour


def _ensure_row(db) -> None:
    db.rollback()
    if db.get(RegistryDuplicateWatch, ROW_ID) is None:
        db.add(RegistryDuplicateWatch(id=ROW_ID, claimed_day=None, claimed_at=0.0, run_now_at=0.0, checked_at=0.0,
                                      unresolved=0, people=0, total=0, found=[]))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()                    # another worker made it first
    db.rollback()


def _claim(db, *conditions, **values) -> bool:
    """One UPDATE on the shared row, in its own short transaction: True for exactly one caller."""
    _ensure_row(db)
    res = db.execute(update(RegistryDuplicateWatch).where(RegistryDuplicateWatch.id == ROW_ID, *conditions)
                     .values(**values).execution_options(synchronize_session=False))
    db.commit()
    return res.rowcount == 1


def claim_day(db, day: str, now_ts: float) -> bool:
    return _claim(db, or_(RegistryDuplicateWatch.claimed_day.is_(None), RegistryDuplicateWatch.claimed_day < day),
                  claimed_day=day, claimed_at=now_ts)


def claim_run_now(db, now_ts: float, every: float = RUN_NOW_EVERY) -> bool:
    return _claim(db, RegistryDuplicateWatch.run_now_at <= now_ts - every, run_now_at=now_ts)


def run_check(db, now_ts: float | None = None) -> dict:
    """Finds the groups and keeps them on the shared row. Returns the saved result."""
    now = time.time() if now_ts is None else float(now_ts)
    groups = find_duplicates(db)
    unresolved = sum(1 for g in groups if not g["marked_different"])
    people = count_people(groups)
    db.rollback()
    _ensure_row(db)
    db.execute(update(RegistryDuplicateWatch).where(RegistryDuplicateWatch.id == ROW_ID)
               .values(checked_at=now, unresolved=unresolved, people=people, total=len(groups), found=groups)
               .execution_options(synchronize_session=False))
    db.commit()
    return {"checked_at": now, "unresolved": unresolved, "people": people, "total": len(groups), "groups": groups}


def latest(db) -> dict | None:
    """The last saved result, or None (never checked, switched off, or the table not there yet)."""
    if not enabled() or not available(db):
        return None
    try:
        row = db.get(RegistryDuplicateWatch, ROW_ID)
    except Exception:
        db.rollback()
        return None
    if row is None or not row.checked_at:
        return None
    at = datetime.fromtimestamp(row.checked_at, timezone.utc).astimezone(ZONE)
    return {"checked_at": row.checked_at, "date": date_text(at), "time": at.strftime("%I:%M %p").lstrip("0"),
            "unresolved": int(row.unresolved or 0), "people": int(row.people or 0), "total": int(row.total or 0),
            "groups": list(row.found or []), "emailed_day": row.emailed_day, "email_result": row.email_result}


def date_text(at: datetime) -> str:
    return at.strftime("%d/%m/%Y") if _it() else f"{at.day} {at.strftime('%b %Y')}"


# ---------------------------------------------------------------------------
# The email (once a day, only when something is unresolved)
# ---------------------------------------------------------------------------


def recipients(db) -> list[str]:
    """Every ACTIVE owner or administrator with an email (sign-in email, else contact email), once each."""
    out = []
    for account in db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.status == "ACTIVE",
            or_(m.RFOneAccount.is_admin.is_(True), m.RFOneAccount.is_owner.is_(True))).order_by(m.RFOneAccount.id)):
        email = (account.email or account.contact_email or "").strip()
        if email and "@" in email and email.casefold() not in {e.casefold() for e in out}:
            out.append(email)
    return out


def card_url(base: str, card_id) -> str:
    return f"{(base or '').rstrip('/')}/admin/roles?tab=people&person=employee:{card_id}"


def list_url(base: str) -> str:
    return f"{(base or '').rstrip('/')}/admin/registry/duplicates"


def subject(people: int) -> str:
    if people == 1:
        return _t("RF-One: 1 possible duplicate person", "RF-One: 1 possibile persona doppia")
    return _t(f"RF-One: {people} possible duplicate people", f"RF-One: {people} possibili persone doppie")


def _matched_words(matched) -> str:
    words = {"name": _t("name", "nome"), "email": "email"}
    return _t(" and ", " e ").join(words.get(x, x) for x in matched) or _t("name", "nome")


def describe(group: dict, base: str = "") -> list[str]:
    """The group in plain words, one line per card or Clover profile, with links to the Registry cards."""
    lines = []
    if group["kind"] == "cards":
        lines.append(_t(f"{group['name']}: {len(group['members'])} Registry cards with the same {_matched_words(group['matched'])}",
                        f"{group['name']}: {len(group['members'])} schede Registry con lo stesso {_matched_words(group['matched'])}"))
        for x in group["members"]:
            state = _t("dismissed", "cessata") if x["dismissed"] else _t("active", "attiva")
            clover = ", ".join(f"Clover ID {c['clover_id']} {_t('at', 'a')} {c['site']}" for c in x["clover"]) or _t("no Clover profile", "nessun profilo Clover")
            shifts = _t(f"{x['shifts']} shifts", f"{x['shifts']} turni") + (_t(f", last {x['last_shift']}", f", ultimo {x['last_shift']}") if x["last_shift"] else "")
            lines.append(f"  - {_t('Card', 'Scheda')} {x['card_id']} {x['name']} ({x['email'] or _t('no email', 'nessuna email')}; {state}; {clover}; {shifts}): {card_url(base, x['card_id'])}")
    else:
        lines.append(_t(f"{group['name']} at {group['site']}: {len(group['members'])} Clover employees with the same name",
                        f"{group['name']} a {group['site']}: {len(group['members'])} dipendenti Clover con lo stesso nome"))
        for x in group["members"]:
            if x["card_id"] is None:
                card = _t("no Registry card", "nessuna scheda Registry")
            else:
                card = (_t("card", "scheda") + f" {x['card_id']} {x['name']}" + (_t(" (dismissed)", " (cessata)") if x["dismissed"] else "")
                        + "; " + _t(f"{x['shifts']} shifts", f"{x['shifts']} turni") + f": {card_url(base, x['card_id'])}")
            lines.append(f"  - Clover ID {x['clover_id']} ({x['clover_name'] or '-'}): {card}")
    if group["marked_different"]:
        lines.append("  " + _t("Marked as different people.", "Segnate come persone diverse."))
    return lines


def email_body(result: dict, base: str = "") -> str:
    open_groups = [g for g in result["groups"] if not g["marked_different"]]
    at = datetime.fromtimestamp(result["checked_at"], timezone.utc).astimezone(ZONE)
    parts = [_t(f"The daily duplicate check of {date_text(at)} found {result['people']} possible duplicate "
                f"{'person' if result['people'] == 1 else 'people'} in Registry and Clover.",
                f"Il controllo giornaliero dei doppioni del {date_text(at)} ha trovato {result['people']} "
                f"{'possibile persona doppia' if result['people'] == 1 else 'possibili persone doppie'} in Registry e Clover."),
             _t("Fix each one today, before anyone works a shift on the wrong card or Clover profile. Nothing was "
                "changed, merged or deleted by this check.",
                "Sistemale oggi, prima che qualcuno lavori un turno sulla scheda o sul profilo Clover sbagliato. "
                "Questo controllo non ha cambiato, unito o cancellato nulla."), ""]
    for group in open_groups:
        parts.extend(describe(group, base))
        parts.append("")
    parts.append(_t(f"The full list: {list_url(base)}", f"L'elenco completo: {list_url(base)}"))
    parts.append("")
    parts.append(_t("RF-One sends this email once a day, only when something needs a look.",
                    "RF-One invia questa email una volta al giorno, solo quando c'è qualcosa da guardare."))
    return "\n".join(parts) + "\n"


def send_daily_email(db, result: dict, day: str, *, base: str = "", sender=None) -> dict | None:
    """One email a day, only when something is unresolved. The day's email is taken by one UPDATE first."""
    if result["unresolved"] <= 0:
        return None
    if not _claim(db, or_(RegistryDuplicateWatch.emailed_day.is_(None), RegistryDuplicateWatch.emailed_day < day),
                  emailed_day=day):
        return None
    if sender is None:
        from .technical import account_email
        sender = account_email.send_email
    to = recipients(db)
    db.rollback()
    text, title = email_body(result, base), subject(result["people"])
    sent = failed = 0
    for address in to:
        try:
            sender(to_address=address, subject=title, text_body=text)
            sent += 1
        except Exception:
            failed += 1                      # the address is never logged; the count is kept on the row
    outcome = {"recipients": len(to), "sent": sent, "failed": failed}
    db.execute(update(RegistryDuplicateWatch).where(RegistryDuplicateWatch.id == ROW_ID).values(email_result=outcome)
               .execution_options(synchronize_session=False))
    db.commit()
    return outcome


def look(factory, *, base: str = "", now_ts: float | None = None, sender=None) -> str:
    """The daily turn. Returns "off", "early" (before 07:00 New York), "missing" (table not there), "taken"
    (already run today, by any worker) or "ran"."""
    if not enabled():
        return "off"
    now = time.time() if now_ts is None else float(now_ts)
    day, hour = local_day(now)
    if hour < DAILY_HOUR:
        return "early"
    with factory() as db:
        if not available(db):
            return "missing"
        if not claim_day(db, day, now):
            return "taken"
        result = run_check(db, now)
        send_daily_email(db, result, day, base=base, sender=sender)
    return "ran"


def maybe_start(factory, *, base: str = "", logger=None, now_ts: float | None = None, sender=None) -> bool:
    """Called on web requests. At most one look per LOOK_EVERY seconds per worker, none once this worker saw
    today's run taken; the look itself runs in its own thread, after the answer."""
    if not enabled():
        return False
    now = time.time() if now_ts is None else float(now_ts)
    day, hour = local_day(now)
    with _STATE_LOCK:
        if hour < DAILY_HOUR or _STATE["done_day"] == day or _STATE["running"] or now - _STATE["last_look"] < LOOK_EVERY:
            return False
        _STATE["last_look"], _STATE["running"] = now, True

    def run():
        outcome = "failed"
        try:
            outcome = look(factory, base=base, now_ts=now, sender=sender)
        except Exception as exc:
            if logger is not None:
                logger.warning("Registry duplicate check could not run: %s", type(exc).__name__)
        finally:
            with _STATE_LOCK:
                _STATE["running"] = False
                if outcome in ("ran", "taken"):
                    _STATE["done_day"] = day
    try:
        threading.Thread(target=run, name="registry-duplicate-watch", daemon=True).start()
    except Exception:
        with _STATE_LOCK:
            _STATE["running"] = False
        return False
    return True
