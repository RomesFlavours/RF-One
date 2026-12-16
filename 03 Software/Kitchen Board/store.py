"""Kitchen-owned state in the canonical RF-One database, not a second POS DB."""
from datetime import datetime, timezone

import bootstrap  # noqa: F401
from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String, Text, select, update
from sqlalchemy.orm import Mapped, mapped_column
from rfone_data_store import models as m
from rfone_data_store.display_format import employee_first_name_initial


def now():
    return datetime.now(timezone.utc)


class Board(m.Base):
    __tablename__ = 'kitchen_boards'
    location_id: Mapped[int] = mapped_column(ForeignKey('locations.id'), primary_key=True)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    visible_count: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    last_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sync_error: Mapped[str | None] = mapped_column(Text)


class Ticket(m.Base):
    __tablename__ = 'kitchen_tickets'
    location_id: Mapped[int] = mapped_column(ForeignKey('kitchen_boards.location_id'), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    rfone_order_id: Mapped[int] = mapped_column(ForeignKey('orders.id'), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    released_by: Mapped[str | None] = mapped_column(String(255))


def initialize(engine, location_id, since):
    from display_settings import DisplaySettings
    # Explicit DDL; only Kitchen Board's additive tables, never Base.create_all.
    m.Base.metadata.create_all(engine, tables=[Board.__table__, Ticket.__table__, DisplaySettings.__table__])
    from sqlalchemy.orm import Session
    with Session(engine) as session:
        if not session.get(m.Location, location_id):
            raise ValueError('Location does not exist')
        if not session.get(Board, location_id):
            session.add(Board(location_id=location_id, since=since, visible_count=5))
            session.commit()


# Shelbi, 11 Dec 2026: the bar board. The drinks of an order are their own ticket in the same
# table, keyed "bar:" + the Clover order id, so the kitchen's tickets are never touched.
BAR = 'bar:'


def bar_id(order_id):
    return BAR + order_id


def clover_id(ticket_id):
    """The Clover order of any ticket id: 'bar:X-add1' -> 'X'."""
    base = ticket_id[len(BAR):] if ticket_id.startswith(BAR) else ticket_id
    for mark in ('-add', '-part'):
        if mark in base:
            base = base.split(mark, 1)[0]
    return base


def at_station(station):
    """SQL filter for one board: 'kitchen' (default) or 'bar'."""
    return Ticket.order_id.like(BAR + '%') if station == 'bar' else ~Ticket.order_id.like(BAR + '%')


def pending(session, location_id, station='kitchen'):
    return list(session.scalars(select(Ticket).where(
        Ticket.location_id == location_id, Ticket.released_at.is_(None), at_station(station)
    ).order_by(Ticket.created_at, Ticket.order_id)))


# Keys the sync never receives from Clover; they survive every payload refresh.
KEPT_KEYS = ('changes', 'release_history', 'addition_to', 'addition', 'released_line_ids', 'released_parts',
             'deleted_in_clover')
UNDO_MINUTES = 15


def shown_title(payload, ticket_id):
    """Clover gives no table name for bar orders, only its order number.
    Those show as BAR and the first name of who rang it in."""
    base = payload.get('addition_to') or payload.get('part_of') or ticket_id
    title = payload.get('title') or base
    if title not in (base, ticket_id, clover_id(ticket_id)):
        return title
    first = (payload.get('server') or '').split()
    return f'BAR \u00b7 {first[0]}' if first else 'BAR'


def shown_server(name):
    """Shelbi, 16 Dec 2026: the screens say "Anna F." The full name stays on the ticket, because
    Kitchen Call finds the server's tablet or phone by it."""
    return employee_first_name_initial(name, empty='') or None


def is_bar_seat(payload, ticket_id):
    """An order with no table: the bartender serves it, nobody is called for its drinks."""
    return shown_title(payload, ticket_id).startswith('BAR')


def _line_view(line):
    return (line.get('name'), line.get('quantity'), line.get('note'), tuple(line.get('modifiers') or ()))


def _as_sent(line):
    """What the kitchen first saw of a dish, kept so a change never erases it."""
    return {'name': line.get('name') or '', 'quantity': line.get('quantity'), 'note': line.get('note'),
            'modifiers': list(line.get('modifiers') or ())}


def _gone(i, line):
    """A removed dish keeps its guest and course, so it stays struck out in its place."""
    return {'id': i, 'name': line.get('name') or '', 'quantity': line.get('quantity'),
            'guest': line.get('guest'), 'service_timing': list(line.get('service_timing') or ())}


def _track_changes(old, new):
    """Remember what changed on an open ticket after the kitchen first saw it."""
    previous = old.get('changes') or {}
    old_lines = {l.get('id'): l for l in old.get('lines', []) if l.get('id')}
    new_lines = {l.get('id'): l for l in new.get('lines', []) if l.get('id')}
    added = [i for i in new_lines if i not in old_lines]
    edited = [i for i in new_lines if i in old_lines and _line_view(new_lines[i]) != _line_view(old_lines[i])]
    gone = [_gone(i, l) for i, l in old_lines.items() if i not in new_lines]
    if not (added or edited or gone) or not (old_lines or previous):
        # Nothing new, or the kitchen had seen nothing on this ticket yet.
        return previous or None
    keep = lambda ids: [i for i in ids if i in new_lines]
    removed = [r for r in previous.get('removed', []) if r['id'] not in new_lines]
    removed += [r for r in gone if r['id'] not in {x['id'] for x in removed}]
    new_ids = keep(list(dict.fromkeys(previous.get('new', []) + added)))
    was = {i: v for i, v in (previous.get('was') or {}).items() if i in new_lines}
    for i in edited:
        if i not in was and i not in new_ids:
            was[i] = _as_sent(old_lines[i])
    return {
        'new': new_ids,
        'was': was,
        'changed': [i for i in dict.fromkeys(previous.get('changed', []) + edited)
                    if i in new_lines and i not in added and i not in previous.get('new', [])],
        'removed': removed,
        'at': now().isoformat(),
    }


def additions(session, location_id, order_id):
    """Addition tickets of an order (not partial releases of them)."""
    return [t for t in related(session, location_id, order_id)
            if t.order_id.startswith(order_id + '-add') and t.order_id[len(order_id) + 4:].isdigit()]


def related(session, location_id, order_id):
    """Every ticket split from an order: additions, partial releases, and theirs."""
    return list(session.scalars(select(Ticket).where(
        Ticket.location_id == location_id,
        Ticket.order_id.like(order_id + '-add%') | Ticket.order_id.like(order_id + '-part%')
    ).order_by(Ticket.created_at, Ticket.order_id)))


def _without_released(payload, kept):
    """Dishes already released on their own never come back to the open ticket."""
    gone = set(kept.get('released_line_ids') or ())
    return {**payload, 'lines': [l for l in payload.get('lines', []) if l.get('id') not in gone]} if gone else payload


def save_ticket(session, *, location_id, order, payload, synced_at, ticket_id=None):
    ticket_id = ticket_id or order.source_order_id
    key = (location_id, ticket_id)
    ticket = session.get(Ticket, key)
    if ticket is None:
        session.add(Ticket(location_id=location_id, order_id=ticket_id,
                           rfone_order_id=order.id, created_at=order.created_at,
                           payload=payload, synced_at=synced_at))
        return
    if ticket.released_at is not None:
        _save_addition(session, location_id, order, ticket, payload, synced_at)
        return
    gone_out = set(ticket.payload.get('released_line_ids') or ())
    if gone_out:
        # A dish that already went out in a partial release and was then changed
        # or removed in Clover is reported on an ADDITION ticket, never dropped.
        out_now = [l for l in payload.get('lines', []) if l.get('id') in gone_out]
        _save_addition(session, location_id, order, ticket, {**payload, 'lines': out_now}, synced_at,
                       parent_open=True)
    payload = _without_released(payload, ticket.payload)
    merged = {**payload, **{k: ticket.payload[k] for k in KEPT_KEYS if k in ticket.payload}}
    changes = _track_changes(ticket.payload, payload)
    if changes:
        merged['changes'] = changes
    # Conditional SQL also protects against a release in another web process.
    session.execute(update(Ticket).where(
        Ticket.location_id == location_id, Ticket.order_id == ticket_id,
        Ticket.released_at.is_(None)
    ).values(payload=merged, synced_at=synced_at).execution_options(synchronize_session=False))


def _created(t):
    c = t.created_at
    return c if c is None or c.tzinfo else c.replace(tzinfo=timezone.utc)


def _save_addition(session, location_id, order, ticket, payload, synced_at, parent_open=False):
    """After a release, anything new in Clover becomes an ADDITION ticket, never lost:
    dishes added, dishes changed after they went out (quantity, note, modifiers),
    and dishes removed after they went out (shown struck out, so the kitchen stops)."""
    family = related(session, location_id, ticket.order_id)
    # While the parent is still open only its released parts left the kitchen.
    out = sorted(([] if parent_open else [ticket]) + [t for t in family if t.released_at],
                 key=lambda t: (_created(t) or now(), t.order_id))
    kitchen_view = {}
    for t in out:  # the last version of each dish that left the kitchen
        for line in t.payload.get('lines', []):
            if line.get('id'):
                kitchen_view[line['id']] = line
    reported = {r['id'] for t in [ticket] + family for r in (t.payload.get('changes') or {}).get('removed', [])}
    current = {l.get('id'): l for l in payload.get('lines', []) if l.get('id')}
    added = [i for i in current if i not in kitchen_view]
    edited = [i for i in current if i in kitchen_view and _line_view(current[i]) != _line_view(kitchen_view[i])]
    removed = [_gone(i, l) for i, l in kitchen_view.items() if i not in current and i not in reported]
    lines = [current[i] for i in current if i in added or i in edited]
    extra = additions(session, location_id, ticket.order_id)
    open_extra = next((t for t in extra if t.released_at is None), None)

    def changes_for(previous=None):
        previous = previous or {}
        gone = previous.get('removed', []) + [r for r in removed if r['id'] not in {x['id'] for x in previous.get('removed', [])}]
        if not (edited or gone or previous.get('at')):
            return None
        was = {**{i: _as_sent(kitchen_view[i]) for i in edited}, **(previous.get('was') or {})}
        return {'new': [], 'changed': edited, 'removed': gone, 'was': {i: v for i, v in was.items() if i in edited},
                'at': previous.get('at') if not (edited or removed) else now().isoformat()}

    if open_extra is not None:
        lines = _without_released({'lines': lines}, open_extra.payload)['lines']
        body = {**payload, 'lines': lines, **{k: open_extra.payload[k] for k in KEPT_KEYS if k in open_extra.payload}}
        changes = changes_for(open_extra.payload.get('changes'))
        # Dishes already on the open addition: a later change or removal is flagged too.
        changes = _track_changes({**open_extra.payload, 'changes': changes or {}}, body) or changes
        if changes:
            body['changes'] = changes
        elif 'changes' in body:
            del body['changes']
        session.execute(update(Ticket).where(
            Ticket.location_id == location_id, Ticket.order_id == open_extra.order_id,
            Ticket.released_at.is_(None)
        ).values(payload=body, synced_at=synced_at).execution_options(synchronize_session=False))
    elif lines or removed:
        number = max([int(t.order_id.rsplit('-add', 1)[1]) for t in extra] or [0]) + 1
        body = {**payload, 'lines': lines, 'addition_to': ticket.order_id, 'addition': number}
        changes = changes_for()
        if changes:
            body['changes'] = changes
        # created_at is the moment of writing, after the release it follows, so the
        # undo check can never miss an addition made during the same sync cycle.
        session.add(Ticket(location_id=location_id, order_id=f'{ticket.order_id}-add{number}',
                           rfone_order_id=order.id, created_at=now(), payload=body, synced_at=synced_at))


def nothing_for_kitchen(ticket):
    """An open ticket the kitchen cannot see and has no reason to see."""
    p = ticket.payload
    return (ticket.released_at is None and not p.get('lines') and not (p.get('changes') or {}).get('removed')
            and not p.get('deleted_in_clover') and not p.get('released_line_ids') and not p.get('release_history'))


def drop_if_empty(session, location_id, order_id):
    """Remove the hidden ticket of a paid order that never had a dish for the kitchen
    (a bar or drinks-only order). Nothing the kitchen saw is ever removed."""
    ticket = session.get(Ticket, (location_id, order_id))
    if ticket is None or not nothing_for_kitchen(ticket) or related(session, location_id, order_id):
        return False
    session.delete(ticket)
    return True


def mark_deleted(session, location_id, order_id):
    """Flag every open ticket of an order deleted in Clover. They stay on the board,
    marked DELETED IN CLOVER, until the kitchen clears them with Release."""
    stamp = now().isoformat()
    for t in [session.get(Ticket, (location_id, order_id))] + related(session, location_id, order_id):
        if t is None or t.released_at is not None or t.payload.get('deleted_in_clover'):
            continue
        session.execute(update(Ticket).where(
            Ticket.location_id == location_id, Ticket.order_id == t.order_id, Ticket.released_at.is_(None)
        ).values(payload={**t.payload, 'deleted_in_clover': stamp}).execution_options(synchronize_session=False))


def release(session, location_id, order_id, actor, line_ids=None):
    if line_ids is not None:
        return _release_part(session, location_id, order_id, actor, list(dict.fromkeys(line_ids)))
    changed = session.execute(update(Ticket).where(
        Ticket.location_id == location_id, Ticket.order_id == order_id,
        Ticket.released_at.is_(None)
    ).values(released_at=now(), released_by=actor)).rowcount
    if session.get(Ticket, (location_id, order_id)) is None:
        raise LookupError('Order not found')
    session.commit()
    return {'order_id': order_id, 'released': True, 'already_released': not bool(changed)}


CLEARED_AT_CLOSE = 'cleared at close'


def clear_open(session, location_id, before, actor=CLEARED_AT_CLOSE):
    """KITCHEN_CLEAR_AT_CLOSE_001: release every ticket still open from before `before`.

    Nothing is deleted: the tickets move to the archive with `actor` as who released them,
    so a board that nobody cleared during service starts the next service empty."""
    changed = session.execute(update(Ticket).where(
        Ticket.location_id == location_id, Ticket.released_at.is_(None), Ticket.created_at < before
    ).values(released_at=now(), released_by=actor).execution_options(synchronize_session=False)).rowcount
    session.commit()
    session.expire_all()
    return changed


def undo_release(session, location_id, order_id, actor):
    """Bring a ticket back to the board shortly after a mistaken release."""
    ticket = session.get(Ticket, (location_id, order_id))
    if ticket is None:
        raise LookupError('Order not found')
    if ticket.released_at is None:
        return {'order_id': order_id, 'released': False, 'already_open': True}
    released = ticket.released_at if ticket.released_at.tzinfo else ticket.released_at.replace(tzinfo=timezone.utc)
    if (now() - released).total_seconds() > UNDO_MINUTES * 60:
        raise PermissionError('Too late to undo')
    if ticket.payload.get('part_of'):
        return _undo_part(session, location_id, ticket, actor)
    if any(t.created_at and (t.created_at if t.created_at.tzinfo else t.created_at.replace(tzinfo=timezone.utc)) >= released
           for t in additions(session, location_id, order_id)):
        # Lines added after this release already sit on their own ticket.
        raise PermissionError('An addition ticket already exists')
    history = list(ticket.payload.get('release_history', []))
    history.append({'released_at': released.isoformat(), 'released_by': ticket.released_by,
                    'undone_at': now().isoformat(), 'undone_by': actor})
    changed = session.execute(update(Ticket).where(
        Ticket.location_id == location_id, Ticket.order_id == order_id,
        Ticket.released_at == ticket.released_at
    ).values(released_at=None, released_by=None,
             payload={**ticket.payload, 'release_history': history})).rowcount
    session.commit()
    return {'order_id': order_id, 'released': False, 'already_open': not bool(changed)}


def _release_part(session, location_id, order_id, actor, line_ids):
    """Release only the chosen dishes; the rest of the order stays on the board."""
    ticket = session.get(Ticket, (location_id, order_id))
    if ticket is None:
        raise LookupError('Order not found')
    done = set(ticket.payload.get('released_line_ids') or ())
    if ticket.released_at is not None or (done and set(line_ids) <= done):
        # A retried request: these dishes (or the whole order) already went out.
        return {'order_id': order_id, 'released': True, 'already_released': True, 'partial': True}
    lines = ticket.payload.get('lines', [])
    current = {l.get('id') for l in lines}
    wanted = set(line_ids)
    if not wanted or not wanted <= current:
        raise ValueError('Those dishes are not open on this ticket')
    if wanted == current:
        return {**release(session, location_id, order_id, actor), 'partial': False}
    number = int(ticket.payload.get('released_parts') or 0) + 1
    part_id = f'{order_id}-part{number}'
    stamp = now()
    chosen = [l for l in lines if l.get('id') in wanted]
    rest = [l for l in lines if l.get('id') not in wanted]
    session.add(Ticket(location_id=location_id, order_id=part_id, rfone_order_id=ticket.rfone_order_id,
                       created_at=ticket.created_at, synced_at=stamp, released_at=stamp, released_by=actor,
                       payload={**{k: v for k, v in ticket.payload.items()
                                   if k not in ('changes', 'released_line_ids', 'released_parts', 'release_history')},
                                'lines': chosen, 'part_of': order_id, 'part': number}))
    # The open ticket keeps the rest; a release by another device in between wins.
    changed = session.execute(update(Ticket).where(
        Ticket.location_id == location_id, Ticket.order_id == order_id, Ticket.released_at.is_(None)
    ).values(payload={**ticket.payload, 'lines': rest, 'released_parts': number,
                      'released_line_ids': sorted(done | wanted)})).rowcount
    if not changed:
        session.rollback()
        return {'order_id': order_id, 'released': True, 'already_released': True, 'partial': True}
    session.commit()
    return {'order_id': order_id, 'released': True, 'already_released': False, 'partial': True,
            'part_id': part_id, 'remaining_line_ids': [l.get('id') for l in rest]}


def _undo_part(session, location_id, part, actor):
    """Put the dishes of a partial release back on their open ticket."""
    parent = session.get(Ticket, (location_id, part.payload['part_of']))
    if parent is None or parent.released_at is not None:
        raise PermissionError('The rest of the order was already released')
    released_at = part.released_at if part.released_at.tzinfo else part.released_at.replace(tzinfo=timezone.utc)
    if any(_created(t) >= released_at for t in additions(session, location_id, parent.order_id)):
        raise PermissionError('An addition ticket already exists')
    ids = {l.get('id') for l in part.payload.get('lines', [])}
    released = part.released_at if part.released_at.tzinfo else part.released_at.replace(tzinfo=timezone.utc)
    history = list(parent.payload.get('release_history', []))
    history.append({'part': part.order_id, 'released_at': released.isoformat(),
                    'released_by': part.released_by, 'undone_at': now().isoformat(), 'undone_by': actor})
    back = {**parent.payload, 'lines': parent.payload.get('lines', []) + part.payload.get('lines', []),
            'released_line_ids': [i for i in parent.payload.get('released_line_ids', []) if i not in ids],
            'release_history': history}
    session.execute(update(Ticket).where(
        Ticket.location_id == location_id, Ticket.order_id == parent.order_id, Ticket.released_at.is_(None)
    ).values(payload=back))
    session.delete(part)
    session.commit()
    return {'order_id': part.order_id, 'released': False, 'already_open': False, 'returned_to': parent.order_id}
