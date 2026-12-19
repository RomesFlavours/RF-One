"""The table's draft kept on the server (Shelbi, 18 Dec 2026).

Until now what a server tapped in but had not sent (and every item set to "wait until the kitchen releases
the food") lived only in the tablet's own storage. On a busy night a tablet that dies, or a server who picks
up another tablet, must not lose a dessert. The draft is now saved here on every change; the tablet's own
copy stays only as a fallback while the network is down.

A draft is {"lines": [...], "key": "...", "sending": [...], "gone": [...]}: the lines, the key of the next send
(so a retry from ANY tablet is recognised as the same send), the lines that send carries, and the uids that
already went to Clover (kept by the server only: a tablet that was offline merges its own changes in without
bringing a sent item back).

Rules:
  * one draft per table assignment, `version` goes up by one on every change;
  * a save names the version it started from; if another tablet saved in between, nothing is overwritten:
    the caller gets the newer draft back and shows it;
  * lines leave the draft only when Clover has them (`take`, called by the send itself in the same request),
    so a tablet that dies right after Send can never make another tablet send them a second time, and a send
    Clover refused leaves them in the draft to fix.
The table exists from migration p5d120261218. Before it is applied the tablet keeps working as before (its
own storage only): `available()` says so and nothing else here is called.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone

from sqlalchemy import inspect, select

from .models import PosDraft

MAX_LINES = 150
MAX_FIELD = 300
MAX_GONE = 200          # uids that left the draft for Clover, remembered so a tablet never brings them back
_KEYS = ("uid", "item_id", "modifier_ids", "note", "pivot", "qty", "hold")

_AVAILABLE: dict[str, bool] = {}


class DraftConflict(Exception):
    """Another tablet saved first. `.draft` is the newer one."""

    def __init__(self, draft: dict):
        super().__init__("draft_conflict")
        self.draft = draft


def available(db) -> bool:
    """Is the pos_drafts table there? Read once per database and process (False is read again later, so
    the tablets start using it by themselves once the migration is applied)."""
    key = str(db.get_bind().url)
    if not _AVAILABLE.get(key):
        try:
            _AVAILABLE[key] = inspect(db.connection()).has_table("pos_drafts")
        except Exception:
            db.rollback()
            _AVAILABLE[key] = False
    return _AVAILABLE[key]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def clean_lines(lines) -> list[dict]:
    """Only the fields the tablet uses, with sane sizes. Raises ValueError on anything else. The lines are
    checked against the Clover menu when they are sent, not here: a draft can hold an item that has since
    run out, the server sees it and removes it."""
    if not isinstance(lines, list) or len(lines) > MAX_LINES:
        raise ValueError("lines")
    out, seen = [], set()
    for ln in lines:
        if not isinstance(ln, dict):
            raise ValueError("line")
        uid = str(ln.get("uid") or "")[:64]
        if not uid or uid in seen:
            raise ValueError("uid")
        seen.add(uid)
        mods = ln.get("modifier_ids") or []
        if not isinstance(mods, list) or len(mods) > 40:
            raise ValueError("modifier_ids")
        try:
            pivot, qty = int(ln.get("pivot") or 0), max(1, min(99, int(ln.get("qty") or 1)))
        except (TypeError, ValueError):
            raise ValueError("number") from None
        out.append({"uid": uid, "item_id": str(ln.get("item_id") or "")[:64],
                    "modifier_ids": [str(x)[:64] for x in mods], "note": str(ln.get("note") or "")[:MAX_FIELD],
                    "pivot": pivot, "qty": qty, "hold": bool(ln.get("hold"))})
    return out


def clean(draft) -> dict:
    if not isinstance(draft, dict):
        raise ValueError("draft")
    lines = clean_lines(draft.get("lines") or [])
    uids = {ln["uid"] for ln in lines}
    sending = [str(u)[:64] for u in (draft.get("sending") or []) if str(u) in uids] \
        if isinstance(draft.get("sending"), list) else []
    return {"lines": lines, "key": str(draft.get("key") or "")[:64], "sending": sending}


def view(row: PosDraft | None) -> dict:
    if row is None:
        return {"lines": [], "key": "", "sending": [], "gone": [], "version": 0, "updated_at": None}
    d = copy.deepcopy(row.draft or {})
    return {"lines": d.get("lines") or [], "key": d.get("key") or "", "sending": d.get("sending") or [],
            "gone": d.get("gone") or [], "version": int(row.version or 0),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None}


def get(db, assignment_id: int) -> dict:
    return view(db.get(PosDraft, assignment_id))


def _locked(db, assignment_id: int) -> PosDraft | None:
    return db.scalars(select(PosDraft).where(PosDraft.assignment_id == assignment_id).with_for_update()
                      .execution_options(populate_existing=True)).first()


def save(db, assignment_id: int, draft, base_version: int) -> dict:
    """Replaces the draft if nobody changed it since `base_version`; else raises DraftConflict. Commits."""
    draft = clean(draft)
    row = _locked(db, assignment_id)
    current = int(row.version or 0) if row is not None else 0
    if int(base_version or 0) != current:
        out = view(row)
        db.rollback()
        raise DraftConflict(out)
    if row is None:
        row = PosDraft(assignment_id=assignment_id, draft={"lines": [], "key": "", "sending": [], "gone": []}, version=0,
                       updated_at=_now())
        db.add(row)
    gone = list((row.draft or {}).get("gone") or [])
    draft["gone"] = gone                                # the server's own record, never the tablet's
    draft["lines"] = [ln for ln in draft["lines"] if ln["uid"] not in set(gone)]
    if (row.draft or {}) != draft:
        row.draft, row.version, row.updated_at = draft, current + 1, _now()
    db.commit()
    return view(row)


def take(db, assignment_id: int, uids, *, new_key: bool = True) -> None:
    """Clover has these lines now: they leave the draft (with a new send key after a send to the kitchen), and
    the version goes up so every tablet reloads. Does not commit (the caller does)."""
    uids = {str(u) for u in (uids or []) if u}
    if not uids:
        return
    row = _locked(db, assignment_id)
    if row is None:
        return
    d = copy.deepcopy(row.draft or {})
    lines = d.get("lines") or []
    kept = [ln for ln in lines if str(ln.get("uid")) not in uids]
    if len(kept) == len(lines):
        return
    import secrets
    gone = [u for u in (d.get("gone") or []) if u not in uids] + sorted(uids)
    row.draft = {"lines": kept, "key": secrets.token_hex(12) if new_key else (d.get("key") or ""),
                 "sending": [u for u in (d.get("sending") or []) if u not in uids], "gone": gone[-MAX_GONE:]}
    row.version, row.updated_at = int(row.version or 0) + 1, _now()


def set_aside(db, assignment_id: int, record: dict) -> int:
    """The table is closed: whatever was still in its draft is set aside (kept on the row under "set_aside", with
    who closed the table and when), and the draft is empty, so no tablet can send it any more. Returns the number
    of items set aside. Does not commit (the caller does)."""
    row = _locked(db, assignment_id)
    if row is None:
        return 0
    d = copy.deepcopy(row.draft or {})
    lines = d.get("lines") or []
    if not lines:
        return 0
    d["set_aside"] = {"lines": lines, **{k: record.get(k) for k in ("how", "by", "at")}}
    d["lines"], d["sending"] = [], []
    row.draft, row.version, row.updated_at = d, int(row.version or 0) + 1, _now()
    return sum(int(ln.get("qty") or 1) for ln in lines)


def waiting_counts(db, assignment_ids) -> dict[int, int]:
    """Items set to wait, per assignment, still in the draft (not on the bill yet)."""
    ids = list(assignment_ids)
    if not ids:
        return {}
    out = {}
    for row in db.scalars(select(PosDraft).where(PosDraft.assignment_id.in_(ids))):
        n = sum(int(ln.get("qty") or 1) for ln in ((row.draft or {}).get("lines") or []) if ln.get("hold"))
        if n:
            out[row.assignment_id] = n
    return out
