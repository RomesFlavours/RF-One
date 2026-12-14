"""Hand a candidate to Training after Send to Training (HIRE_FLOW_001, 2026-12-03).

Training creates or reuses the Registry card, records the person as Trainee at the position's site,
sends one invitation and adds the person to Clover with the Trainee role; it answers with one outcome per
step, shown separately here, and the address of the entry page where an incomplete step is resumed.

Training owns the invitation (same one as Training -> Students -> Invite student,
"Selection" source). Selection only tells Training which candidate was hired and
by whom, signed with a key derived from the RFONE_FLASK_SECRET_KEY all RF-One apps
share. The Hired decision is already saved before this runs and never depends on it.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request

CONTEXT = b"rfone-training-auto-invite-v1"
PATH = "/training/manage/enrollment/auto"
TIMEOUT_SECONDS = 15


def _sign(secret: str, body: bytes) -> str:
    key = hmac.new(secret.encode(), CONTEXT, hashlib.sha256).digest()
    return hmac.new(key, body, hashlib.sha256).hexdigest()


def request_invite(base_url: str | None, *, position_candidate_id: int, actor_account_id: int) -> tuple[str, str, dict]:
    """Returns (status, message, data). status is 'sent', 'already', or a reason nothing was done;
    data holds the step outcomes ('steps') and the entry page ('entry_url') when Training answered."""
    secret = os.environ.get("RFONE_FLASK_SECRET_KEY") or ""
    if not base_url or not secret:
        return "off", "", {}
    body = json.dumps({"selection_id": position_candidate_id, "actor_id": actor_account_id,
                       "ts": int(time.time())}, separators=(",", ":")).encode()
    req = urllib.request.Request(base_url.rstrip("/") + PATH, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-RFOne-Signature": _sign(secret, body)})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 405):
            # Training without automatic invitations (not released yet): the decision works as before.
            return "off", "", {}
        try:
            data = json.loads(exc.read() or b"{}")
        except ValueError:
            data = {}
        data.setdefault("status", "error")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        data = {"status": "error"}
    status = str(data.get("status") or "error")
    message = str(data.get("message") or "")
    if status == "error" and not message:
        message = "Training could not be reached, so nothing was done there. Try Send to Training again later."
    return status, message, data


def _t(en: str, it: str) -> str:
    return it if os.environ.get("RFONE_UI_LANGUAGE") == "it" else en


STEP_TEXT = {
    "DONE": ("done", "fatto"), "FAILED": ("not done", "non riuscito"), "BLOCKED": ("blocked", "bloccato"),
    "UNCERTAIN": ("to be verified", "da verificare"), "PENDING": ("to do", "da fare"), "WORKING": ("in progress", "in corso"),
}


def _state(value: str) -> str:
    return _t(*STEP_TEXT[value]) if value in STEP_TEXT else str(value)


def step_messages(status: str, message: str, data: dict) -> list[tuple[str, bool]]:
    """One line per step: (text, ok). The card, the invitation and Clover are reported separately."""
    steps = (data or {}).get("steps")
    if not steps:
        return [(message, status in ("sent", "already"))] if message else []
    out = []
    if message:
        out.append((message, True))
    where = (data or {}).get("entry_url") or ""
    card_ok = steps.get("card") == "DONE"
    out.append((_t("Trainee in the Registry at the position's site, card ready.", "Trainee in Anagrafica nella sede della posizione, scheda pronta.") if card_ok else
                _t("Registry card to choose on Training: more than one card could be this person.",
                   "Scheda anagrafica da scegliere nel Training: più schede potrebbero essere questa persona."), card_ok))
    invite = steps.get("invitation")
    note = steps.get("invitation_message") or ""
    out.append((_t("Training invitation: ", "Invito al Training: ") + _state(invite) + "." + (f" {note}" if note else ""), invite == "DONE"))
    clover = steps.get("clover")
    extra = steps.get("clover_message") or ""
    out.append(("Clover: " + _state(clover) + "." + (f" {extra}" if extra else ""), clover == "DONE"))
    if where and not all(ok for _, ok in out):
        out.append((_t("Complete the missing step on Training: ", "Completa il passaggio mancante nel Training: ") + where, False))
    return out
