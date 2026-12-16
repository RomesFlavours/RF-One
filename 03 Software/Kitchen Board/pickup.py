"""Pickup: from "sent out at the pass" to "picked up", so nothing waits at the pass unseen.

Shelbi, 30 Nov 2026, building on Pino's Kitchen Flow vision (7 Nov, phase 3):
1. The pass presses Send out. The released ticket leaves the kitchen screen and the server
   who took the order in Clover gets a Kitchen Call alert with the table.
2. The server taps Coming on their phone (an acknowledgement, not a pickup).
3. The pass taps Picked up when the plates leave the window. The pickup is finished.

Nothing stacks up:
- no Coming after CALL_ALL_AFTER: every Kitchen Call phone at that restaurant is called;
- not picked up after MANAGER_AFTER: the manager phones are called;
- after CLOSE_AFTER it closes by itself, recorded as "not confirmed".

State lives in the released ticket's payload under 'pickup' (no new table). The timers run
when the pass tablet asks for the list, every two seconds during service, so no extra worker
is needed. Each step is recorded with its time, which gives ready, accepted and picked-up times.
"""
import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from store import BAR, Ticket, now, shown_server, shown_title

CALL_ALL_AFTER = timedelta(minutes=2)
MANAGER_AFTER = timedelta(minutes=5)
CLOSE_AFTER = timedelta(minutes=15)
LOOK_BACK = CLOSE_AFTER + timedelta(minutes=5)

PICKED_UP, NOT_CONFIRMED, UNDONE = 'picked up', 'not confirmed', 'undone'


def _at(value):
    stamp = datetime.fromisoformat(value)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


class NoPhones:
    """Used when Kitchen Call is not connected: the pass still sees and closes every pickup."""
    connected = False

    def call(self, location_id, ref, label, names=(), everyone=False, managers=False):
        return {'reached': [], 'missing': list(names)}

    def status(self, refs):
        return {}

    def cancel(self, refs):
        return None


class KitchenCallLink:
    """Talks to the Kitchen Call service with a machine key. A failure never blocks the pass."""
    connected = True

    def __init__(self, url, token, timeout=3):
        self.url, self.token, self.timeout = url.rstrip('/'), token, timeout

    def _send(self, path, body):
        request = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), method='POST',
                                         headers={'Content-Type': 'application/json', 'X-Board-Token': self.token})
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.loads(response.read() or b'{}')

    def call(self, location_id, ref, label, names=(), everyone=False, managers=False):
        try:
            data = self._send('/api/board/call', {'ref': ref, 'location_id': location_id, 'label': label,
                                                  'names': list(names), 'everyone': everyone, 'managers': managers})
            return {'reached': data.get('reached', []), 'missing': data.get('missing', list(names))}
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print('kitchen call failed:', str(exc)[:200], flush=True)
            return {'reached': [], 'missing': list(names), 'error': True}

    def status(self, refs):
        if not refs:
            return {}
        try:
            return self._send('/api/board/status', {'refs': list(refs)}).get('answered', {})
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print('kitchen call status failed:', str(exc)[:200], flush=True)
            return {}

    def cancel(self, refs):
        if not refs:
            return
        try:
            self._send('/api/board/cancel', {'refs': list(refs)})
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print('kitchen call cancel failed:', str(exc)[:200], flush=True)


def _ref(location_id, ticket_id, kind):
    return f'{location_id}:{ticket_id}:{kind}'


def _call(link, location_id, ticket, pickup, kind, stamp):
    # Drinks from the bar say so on the server's phone.
    label = ('DRINKS \u00b7 ' if ticket.order_id.startswith(BAR) else '') + pickup['title']
    if kind == 'server':
        result = link.call(location_id, _ref(location_id, ticket.order_id, kind), label, names=[pickup['server']])
    elif kind == 'all':
        result = link.call(location_id, _ref(location_id, ticket.order_id, kind), label, everyone=True)
    else:
        result = link.call(location_id, _ref(location_id, ticket.order_id, kind), label, managers=True)
    pickup['calls'].append({'kind': kind, 'at': stamp.isoformat(), 'ref': _ref(location_id, ticket.order_id, kind),
                            'reached': result.get('reached', [])})
    return bool(result.get('reached'))


def _save(ticket, pickup):
    ticket.payload = {**ticket.payload, 'pickup': pickup}


def start(session, location_id, ticket_id, link):
    """Called right after a release. The released ticket becomes one pickup."""
    ticket = session.get(Ticket, (location_id, ticket_id))
    if ticket is None or ticket.released_at is None:
        return None
    if ticket.payload.get('pickup') and not ticket.payload['pickup'].get('closed'):
        return ticket.payload['pickup']  # a retried release: already called
    stamp = now()
    pickup = {'ready_at': stamp.isoformat(), 'title': shown_title(ticket.payload, ticket_id),
              'server': ticket.payload.get('server'), 'calls': [], 'coming_by': None, 'coming_at': None,
              'closed': None, 'closed_at': None, 'closed_by': None}
    reached = bool(pickup['server']) and _call(link, location_id, ticket, pickup, 'server', stamp)
    if not reached:
        # No server on the order, or no phone for them: everyone is called straight away.
        _call(link, location_id, ticket, pickup, 'all', stamp)
    _save(ticket, pickup)
    session.commit()
    return pickup


def _refs(pickup):
    return [c['ref'] for c in pickup.get('calls', [])]


def _close(link, ticket, pickup, outcome, actor, stamp):
    pickup.update(closed=outcome, closed_at=stamp.isoformat(), closed_by=actor)
    _save(ticket, pickup)
    link.cancel(_refs(pickup))


def _open_rows(session, location_id, stamp):
    query = select(Ticket).where(Ticket.location_id == location_id, Ticket.released_at.is_not(None),
                                 Ticket.released_at >= stamp - LOOK_BACK).order_by(Ticket.released_at, Ticket.order_id)
    if session.get_bind().dialect.name == 'postgresql':
        # Two pass tablets polling at once must not escalate the same pickup twice.
        query = query.with_for_update(skip_locked=True)
    return [t for t in session.scalars(query) if t.payload.get('pickup') and not t.payload['pickup'].get('closed')]


def tick(session, location_id, link, stamp=None):
    """Apply the timers and the phones' answers; return the pickups still open."""
    stamp = stamp or now()
    rows = _open_rows(session, location_id, stamp)
    answers = link.status([ref for t in rows for ref in _refs(t.payload['pickup'])]) if rows else {}
    for ticket in rows:
        pickup = dict(ticket.payload['pickup'])
        pickup['calls'] = list(pickup.get('calls', []))
        waited = stamp - _at(pickup['ready_at'])
        if not pickup.get('coming_by'):
            got = [answers[r] for r in _refs(pickup) if r in answers]
            if got:
                first = min(got, key=lambda a: a.get('at') or '')
                pickup.update(coming_by=first.get('by'), coming_at=first.get('at') or stamp.isoformat())
                # The first Coming takes it; the other phones stop beeping.
                link.cancel([r for r in _refs(pickup) if r not in answers])
        kinds = {c['kind'] for c in pickup['calls']}
        if waited >= CLOSE_AFTER:
            _close(link, ticket, pickup, NOT_CONFIRMED, 'timer', stamp)
            continue
        if not pickup.get('coming_by') and waited >= CALL_ALL_AFTER and 'all' not in kinds:
            _call(link, location_id, ticket, pickup, 'all', stamp)
        if waited >= MANAGER_AFTER and 'manager' not in kinds:
            _call(link, location_id, ticket, pickup, 'manager', stamp)
        if pickup != ticket.payload['pickup']:
            _save(ticket, pickup)
    still_open = [view(t, stamp) for t in rows if not t.payload['pickup'].get('closed')]
    session.commit()
    return still_open


def picked_up(session, location_id, ticket_id, actor, link):
    ticket = session.get(Ticket, (location_id, ticket_id))
    if ticket is None or not ticket.payload.get('pickup'):
        raise LookupError('No pickup for this ticket')
    pickup = dict(ticket.payload['pickup'])
    if not pickup.get('closed'):
        _close(link, ticket, pickup, PICKED_UP, actor, now())
        session.commit()
    return pickup


def open_refs(session, location_id, ticket_id):
    """Read before an undo: a part ticket is deleted by the undo itself."""
    ticket = session.get(Ticket, (location_id, ticket_id))
    if ticket is None or not ticket.payload.get('pickup') or ticket.payload['pickup'].get('closed'):
        return []
    return _refs(ticket.payload['pickup'])


def mark_undone(session, location_id, ticket_id, refs, link):
    link.cancel(refs)
    ticket = session.get(Ticket, (location_id, ticket_id))
    if ticket is not None and ticket.payload.get('pickup') and not ticket.payload['pickup'].get('closed'):
        pickup = dict(ticket.payload['pickup'])
        pickup.update(closed=UNDONE, closed_at=now().isoformat(), closed_by='Pass')
        _save(ticket, pickup)
        session.commit()


def view(ticket, stamp=None):
    stamp = stamp or now()
    pickup = ticket.payload['pickup']
    kinds = [c['kind'] for c in pickup.get('calls', [])]
    reached = [n for c in pickup.get('calls', []) for n in c.get('reached', [])]
    server_call = next((c for c in pickup.get('calls', []) if c['kind'] == 'server'), None)
    return {'ticket_id': ticket.order_id, 'title': pickup.get('title'), 'server': shown_server(pickup.get('server')),
            'station': 'bar' if ticket.order_id.startswith(BAR) else 'kitchen',
            'bar_seat': (pickup.get('title') or '').startswith('BAR'),
            'part': ticket.payload.get('part'), 'dishes': len(ticket.payload.get('lines') or []),
            'ready_at': pickup['ready_at'], 'waiting_seconds': int((stamp - _at(pickup['ready_at'])).total_seconds()),
            'coming_by': shown_server(pickup.get('coming_by')), 'called_all': 'all' in kinds, 'called_manager': 'manager' in kinds,
            'server_has_phone': bool(server_call and server_call.get('reached')),
            'nobody_reached': not reached}


def for_station(items, station):
    """The kitchen board sees the kitchen's pickups. The bar board sees its drinks and, for
    guests sitting at the bar, the food the kitchen sent out (the bartender takes it to them)."""
    if station == 'bar':
        return [i for i in items if i['station'] == 'bar' or i['bar_seat']]
    return [i for i in items if i['station'] == 'kitchen']
