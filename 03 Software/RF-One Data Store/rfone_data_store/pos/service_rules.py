"""The rules of service for the tablet (Pino, 13 Dec 2026).

"The server inserts the desserts after the kitchen releases the food. Maybe the server should tell the
system what to do, or create in RF-One the rules of the service so it knows what to do with the single
items of the order. Also useful: a countdown from the moment the order is inserted up to the standard
release of the entire order, flexible with the number of items and their preparation time."

So each Clover category has a timing:
  * KITCHEN        - goes to the kitchen with the order and counts in the countdown;
  * AFTER_RELEASE  - is taken with the order but waits on the tablet until the kitchen releases the
                     food, then the server sends it with one tap (desserts);
  * BAR            - drinks and other items the kitchen does not prepare: sent at once, not counted.
and optionally its own preparation minutes. The countdown of a send is
    the longest preparation minutes among its kitchen dishes (or the standard minutes)
    + the extra seconds per dish for every kitchen dish after the first.
Nothing is assumed about the minutes: until somebody saves them, there is no countdown.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy import select

from .models import PosServiceRules

KITCHEN, AFTER_RELEASE, BAR = "KITCHEN", "AFTER_RELEASE", "BAR"
TIMINGS = (KITCHEN, AFTER_RELEASE, BAR)
MAX_MINUTES = 180
MAX_EXTRA_SECONDS = 900

# Same reading of Clover categories as the Kitchen Board (kitchen_filter.is_beverage): these never go to
# the kitchen screen, so they are bar items unless somebody says otherwise.
_BAR_NAMES = {'drink', 'drinks', 'beverage', 'beverages', 'beer', 'beers', 'wine', 'wines', 'cocktail',
              'cocktails', 'spirits', 'coffee milk tea', 'various'}


def _plain(name: str) -> str:
    return ' '.join((name or '').casefold().replace('-', ' ').split())


def default_timing(category_name: str) -> str:
    n = _plain(category_name)
    if n in _BAR_NAMES or n.startswith('wine ') or n.endswith(' wines'):
        return BAR
    if n.startswith('dessert'):
        return AFTER_RELEASE      # Pino, 13 Dec 2026: desserts go in after the kitchen releases the food
    return KITCHEN


def _int_or_none(value, top):
    if value in (None, ''):
        return None
    try:
        n = int(str(value).strip())
    except ValueError:
        raise ValueError('number')
    if not 0 <= n <= top:
        raise ValueError('range')
    return n


def load(db, location_id: int) -> dict:
    row = db.get(PosServiceRules, location_id)
    raw = dict(row.rules) if row is not None else {}
    cats = raw.get('categories') if isinstance(raw.get('categories'), dict) else {}
    return {'categories': cats,
            'standard_minutes': raw.get('standard_minutes'),
            'extra_seconds': raw.get('extra_seconds') or 0,
            'saved': row is not None,
            'updated_at': row.updated_at.isoformat() if row is not None else None}


def effective(rules: dict, catalog: dict) -> list[dict]:
    """Every category of the Clover menu, in Clover order, with its timing and minutes."""
    out = []
    for c in catalog['categories']:
        saved = rules['categories'].get(c['id']) or {}
        timing = saved.get('timing') if saved.get('timing') in TIMINGS else default_timing(c['name'])
        out.append({'id': c['id'], 'name': c['name'], 'timing': timing, 'minutes': saved.get('minutes'),
                    'count': len(c['items']), 'default': not saved})
    return out


def item_rules(rules: dict, catalog: dict) -> dict:
    """item id -> {timing, minutes}. An item listed in more than one category follows the first one in
    Clover order (the one the Clover station shows it under first)."""
    out = {}
    for c in effective(rules, catalog):
        for iid in next(x for x in catalog['categories'] if x['id'] == c['id'])['items']:
            out.setdefault(iid, {'timing': c['timing'], 'minutes': c['minutes']})
    return out


def save(db, location_id: int, account_id: int, form: dict, catalog: dict) -> None:
    """form: {'standard_minutes', 'extra_seconds', 'timing_<cat>', 'minutes_<cat>'}. Raises ValueError
    with the category name when a value is out of range; nothing is saved then."""
    cats = {}
    for c in catalog['categories']:
        timing = form.get(f"timing_{c['id']}") or default_timing(c['name'])
        if timing not in TIMINGS:
            raise ValueError(c['name'])
        try:
            minutes = _int_or_none(form.get(f"minutes_{c['id']}"), MAX_MINUTES)
        except ValueError:
            raise ValueError(c['name'])
        cats[c['id']] = {'name': c['name'], 'timing': timing, 'minutes': minutes}
    try:
        standard = _int_or_none(form.get('standard_minutes'), MAX_MINUTES)
    except ValueError:
        raise ValueError('standard')
    try:
        extra = _int_or_none(form.get('extra_seconds'), MAX_EXTRA_SECONDS) or 0
    except ValueError:
        raise ValueError('extra')
    now = datetime.now(timezone.utc)
    rules = {'categories': cats, 'standard_minutes': standard, 'extra_seconds': extra}
    row = db.get(PosServiceRules, location_id)
    if row is None:
        db.add(PosServiceRules(location_id=location_id, rules=rules, updated_by_id=account_id, updated_at=now))
    else:
        row.rules, row.updated_by_id, row.updated_at = rules, account_id, now
    db.commit()


def tag_lines(lines: list[dict], rules: dict, catalog: dict) -> list[dict]:
    """Writes each line's timing and preparation minutes on it when it is sent, so the countdown of that
    send does not change if the rules change later."""
    per_item = item_rules(rules, catalog)
    for ln in lines:
        r = per_item.get(ln['item_id']) or {'timing': KITCHEN, 'minutes': None}
        ln['timing'], ln['prep'] = r['timing'], r['minutes']
    return lines


def target_minutes(lines: list[dict], standard, extra_seconds) -> int | None:
    """Minutes from the send to the standard release of its kitchen dishes; None when nothing in it goes
    to the kitchen or no minutes are set."""
    kitchen = [ln for ln in lines if (ln.get('timing') or KITCHEN) == KITCHEN]
    if not kitchen:
        return None
    each = [ln.get('prep') if ln.get('prep') is not None else standard for ln in kitchen]
    each = [x for x in each if x is not None]
    if not each:
        return None
    return max(each) + math.ceil((extra_seconds or 0) * (len(kitchen) - 1) / 60)


# The Kitchen Board's tickets (Kitchen Board/store.py), read without importing that app: the ticket of an
# order has the Clover order id; an addition is "<id>-add<n>"; drinks are "bar:<id>".
_tickets = sa.table('kitchen_tickets', sa.column('location_id', sa.Integer), sa.column('order_id', sa.String),
                    sa.column('created_at', sa.DateTime(timezone=True)), sa.column('released_at', sa.DateTime(timezone=True)),
                    sa.column('payload', sa.JSON))


# One bill per table (Shelbi, 17 Dec 2026). Clover Dining names a table's bill after the table map:
# "In 05 - Main Dining Room". Mount Dora writes the same table "In 05" or "In05", so spaces never count.
def table_key(text: str) -> str:
    return re.sub(r'\s+', '', text or '').casefold()


def station_table(title: str) -> str | None:
    """'In 05 - Main Dining Room' -> 'In 05'; None for a title that is not a table map bill."""
    text = (title or '').strip()
    cut = text.find(' - ')
    return text[:cut].strip() or None if cut > 0 else None


def ticket_order_id(ticket_id: str) -> str:
    """The Clover order of a Kitchen Board ticket id: 'bar:X-add1' -> 'X'."""
    oid = ticket_id[4:] if ticket_id.startswith('bar:') else ticket_id
    return re.sub(r'-(add|part)\d+$', '', oid)


def other_bills(db, location_id: int, table: str, since, own_order_id: str | None) -> list[dict]:
    """Bills typed on the Clover station for this table since `since` (when the tablet opened the table),
    other than the tablet's own: read from the Kitchen Board's tickets, so nothing is asked of Clover.
    A bill shows here once something on it reached the kitchen or the bar screen."""
    key = table_key(table)
    if not key or since is None:
        return []
    try:
        with db.begin_nested():
            rows = db.execute(select(_tickets.c.order_id, _tickets.c.payload).where(
                _tickets.c.location_id == location_id, _tickets.c.created_at >= since)).all()
    except Exception:
        return []          # no Kitchen Board here (a test or a local copy)
    found = {}
    for ticket_id, payload in rows:
        oid = ticket_order_id(ticket_id)
        if oid == own_order_id or oid in found:
            continue
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                continue
        title = (payload or {}).get('title') or ''
        if table_key(station_table(title) or '') == key:
            found[oid] = title
    return [{'id': k, 'title': v} for k, v in found.items()]


def kitchen_tickets(db, location_id: int, clover_order_id: str | None) -> list[dict]:
    if not clover_order_id:
        return []
    try:
        with db.begin_nested():
            rows = db.execute(select(_tickets.c.order_id, _tickets.c.released_at).where(
                _tickets.c.location_id == location_id,
                sa.or_(_tickets.c.order_id == clover_order_id,
                       _tickets.c.order_id.like(clover_order_id + '-add%')))).all()
    except Exception:
        return []          # no Kitchen Board here (a test or a local copy): nothing is known about release
    return [{'order_id': r[0], 'released_at': r[1]} for r in rows]


def _iso(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def kitchen_status(db, location_id: int, order, rules: dict) -> dict | None:
    """What the tablet needs for the countdown and the waiting items of one table:
      sent_at / minutes - the last send that has kitchen dishes, and its standard minutes;
      released          - the kitchen has released the food of this table (its ticket and additions);
      food_sent         - something for the kitchen was sent (otherwise waiting items have nothing to wait for)."""
    if order is None or order.order_state != 'CREATED':
        return None
    payload = order.payload or {}
    sends = [{'at': _iso(order.attempt_started_at or order.created_at), 'lines': payload.get('lines') or []}]
    for r in payload.get('rounds') or []:
        if r.get('state') == 'CREATED':
            sends.append({'at': r.get('started_at'), 'lines': r.get('lines') or []})
    kitchen_sends = [s for s in sends if any((ln.get('timing') or KITCHEN) == KITCHEN for ln in s['lines'])]
    last = kitchen_sends[-1] if kitchen_sends else None
    tickets = kitchen_tickets(db, location_id, order.clover_order_id)
    main = next((t for t in tickets if t['order_id'] == order.clover_order_id), None)
    released_at = None
    if main is not None and all(t['released_at'] is not None for t in tickets):
        released_at = max(t['released_at'] for t in tickets)
    return {'sent_at': last['at'] if last else None,
            'minutes': target_minutes(last['lines'], rules.get('standard_minutes'), rules.get('extra_seconds')) if last else None,
            'food_sent': bool(kitchen_sends),
            'on_board': main is not None,
            'released': released_at is not None and main['released_at'] is not None,
            'released_at': _iso(released_at),
            'other_bills': _other_bills_of(db, location_id, order)}


def _other_bills_of(db, location_id: int, order) -> list[dict]:
    from .. import models as m
    from .models import PosTableAssignment
    a = db.get(PosTableAssignment, order.assignment_id)
    table = db.get(m.PhysicalTable, a.physical_table_id) if a is not None else None
    if table is None:
        return []
    label = (table.name or table.table_number or '').strip()
    return other_bills(db, location_id, label, a.opened_at, order.clover_order_id)
