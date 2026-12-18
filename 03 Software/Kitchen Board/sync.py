"""Order-only specialization of the existing Clover Live Sync acquisition path."""
import json
import logging
import os
import signal
import threading
from datetime import datetime, timedelta, timezone

import bootstrap  # noqa: F401
from sqlalchemy import inspect, select, text
from rfone_data_store import models as m
from rfone_data_store.technical.connectors.clover import acquisition as a
from rfone_data_store.technical.connectors.clover.historical_backfill_detail import ingest_order_item_and_modifier_detail
from rfone_data_store.technical.connectors.clover.source_guard import require_complete, require_ok
from kitchen_filter import categories_by_line, is_beverage
from store import Board, Ticket, bar_id, clear_open, clover_id, drop_if_empty, mark_deleted, now, pending, related, save_ticket

LOG = logging.getLogger('kitchen_live_sync')

# The kitchen worker's own lock rows carry this tag, so a lock left by a crashed
# kitchen worker can be cleared in minutes instead of the general 30-minute rule.
LOCK_TAG = 'KITCHEN_BOARD'
# A kitchen cycle takes seconds; a kitchen lock older than this is a crashed worker.
KITCHEN_LOCK_STALE = timedelta(minutes=3)
# Open tickets are re-checked with Clover for this long after the order was created.
RECHECK_FOR = timedelta(hours=24)


class DetailCapture:
    """Observe the existing ingester's paginated GETs, without a second fetch."""
    def __init__(self, client):
        self.client = client
        self.merchant_id = client.merchant_id
        self.lines = []

    def get(self, path, params=None):
        result = self.client.get(path, params=params)
        if result.ok and path.endswith('/line_items'):
            self.lines.extend(result.data.get('elements', []))
        return result


def sent_only():
    """Show only dishes the server sent to the kitchen (Clover 'printed'), like the paper ticket.
    KITCHEN_BOARD_SENT_ONLY=0 shows every dish as soon as it is rung in."""
    return os.environ.get('KITCHEN_BOARD_SENT_ONLY', '1').strip() != '0'


def _tablet_rounds(session, order_id):
    if not inspect(session.connection()).has_table('pos_orders'):
        return []
    out = []
    for (payload,) in session.execute(text('SELECT payload FROM pos_orders WHERE clover_order_id = :o'), {'o': order_id}):
        payload = json.loads(payload) if isinstance(payload, str) else payload
        out.extend(r for r in (payload or {}).get('rounds') or [] if r.get('state') == 'CREATED')
    return out


def _waits(r):
    return bool(r.get('held')) and not r.get('fired')


def tablet_sent(session, order_id):
    """Clover line ids that a server sent from the tablet after the first send of the order.
    Clover does not always mark those 'printed' (Mount Dora, 16 Dec 2026), and a tablet only puts
    on Clover what the server sent, so the board never waits for that mark to show them.
    Items put on the bill to wait (a dessert, Shelbi 18 Dec 2026) count only once fired."""
    sent = set()
    for r in _tablet_rounds(session, order_id):
        if not _waits(r):
            sent.update(i for i in r.get('line_ids') or [] if i)
    return sent


def tablet_held(session, order_id):
    """Clover line ids the tablet put on the bill to WAIT for the kitchen to release the food. They are on
    Clover marked 'printed' (so Clover does not print them with the next round) and must never show on the
    kitchen or bar screen until the server taps Send now on the tablet."""
    held = set()
    for r in _tablet_rounds(session, order_id):
        if _waits(r):
            held.update(i for i in r.get('line_ids') or [] if i)
    return held


# Shelbi and Pino, 17 Dec 2026: at Mount Dora both printers hang off Clover devices, so Clover
# cannot send drinks to the bar printer and often never marks them sent. The bar screen then
# shows drinks as soon as they are rung in on Clover, without waiting for that mark. Only on the
# worker that has KITCHEN_BOARD_BAR_NOW_SINCE (an ISO time): orders created before it keep the old
# rule, so open bills from before the switch never flood the bar screen.
# Never at once: coffee, milk and tea (often rung in early and held for dessert), the 'Various'
# fees and gift certificates, the '# Guest' count, and orders with no table (the bartender rang
# those in for a guest at the bar). Those keep waiting for Clover's mark, as before.
BAR_NOW_HELD = {'coffee milk tea', 'various'}


def bar_now_since():
    value = os.environ.get('KITCHEN_BOARD_BAR_NOW_SINCE', '').strip()
    if not value:
        return None
    try:
        since = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        LOG.error('KITCHEN_BOARD_BAR_NOW_SINCE is not an ISO time; the bar waits for Clover as before')
        return None
    return since if since.tzinfo else since.replace(tzinfo=timezone.utc)


def bar_now_ids(order_raw, lines, categories):
    """Drink lines of this order the bar sees at once, without Clover's 'printed' mark."""
    since = bar_now_since()
    created = order_raw.get('createdTime')
    title = (order_raw.get('title') or '').strip()
    if since is None or created is None or not title or title == order_raw.get('id'):
        return frozenset()
    if datetime.fromtimestamp(created / 1000, timezone.utc) < since:
        return frozenset()
    norm = lambda name: ' '.join(name.casefold().replace('-', ' ').split())
    return frozenset(line['id'] for line in lines
                     if line.get('id') and not line.get('isOrderFee')
                     and (line.get('name') or '').strip() != '# Guest'
                     and is_beverage(categories.get(line['id'], ()))
                     and not any(norm(c) in BAR_NOW_HELD for c in categories.get(line['id'], ())))


def is_paid(order_raw):
    return order_raw.get('paymentState') == 'PAID' or order_raw.get('state') == 'locked'


def bar_on():
    """Shelbi, 11 Dec: the bar board (drinks for the bartender). KITCHEN_BOARD_BAR=1 on the
    worker of a restaurant that uses it; off by default, so nothing changes elsewhere."""
    return os.environ.get('KITCHEN_BOARD_BAR', '0').strip() == '1'


def ticket_payload(order_raw, lines, beverage_ids=frozenset(), drinks=False, sent=frozenset(), now_ids=frozenset(),
                   held=frozenset()):
    """Provider values stay verbatim; never infer seats, quantities or covers.
    Drinks (by Clover category) never reach the kitchen ticket; with drinks=True
    this is the bar ticket, which has only the drinks."""
    food = [line for line in lines if not line.get('isOrderFee')
            and ((line.get('id') in beverage_ids) if drinks else (line.get('id') not in beverage_ids))]
    now_ids = now_ids if drinks else frozenset()   # the kitchen ticket never skips Clover's mark
    out = lambda line: line.get('id') not in held and (
        line.get('printed') is True or line.get('id') in sent or line.get('id') in now_ids)
    shown = [line for line in food if out(line)] if sent_only() else food
    return {
        'title': order_raw.get('title') or order_raw['id'],
        'note': order_raw.get('note'),
        # The employee Clover already returns with the order (expand=employee).
        'server': ((order_raw.get('employee') or {}).get('name') or None),
        # Bookkeeping for the minute check: what Clover had when this was read.
        'modified': order_raw.get('modifiedTime'),
        'paid': is_paid(order_raw),
        'printed_ids': sorted(line['id'] for line in lines if line.get('id') and out(line)
                              and not line.get('isOrderFee')),
        'unsent': len(food) - len(shown),
        'lines': [{
            'id': line.get('id'), 'name': line.get('name') or '',
            'quantity': (line['unitQty'] / 1000 if line.get('unitQty') is not None else None),
            'guest': line.get('binName') or '', 'note': line.get('note'),
            'modifiers': [mod.get('name') or '' for mod in (line.get('modifications') or {}).get('elements', [])],
        } for line in shown],
    }


def _family(session, location_id, order_id):
    main = session.get(Ticket, (location_id, order_id))
    return ([main] if main is not None else []) + related(session, location_id, order_id)


def _both(session, location_id, order_id):
    """Kitchen and bar tickets of one Clover order."""
    return _family(session, location_id, order_id) + _family(session, location_id, bar_id(order_id))


def _already_read(session, location_id, raw):
    """Skip an order Clover has not modified since the board last read it.
    The 2-minute overlap would otherwise re-read every busy order about 9 times."""
    stamp = raw.get('modifiedTime')
    tickets = _both(session, location_id, raw['id'])
    if stamp is None or not any(t.payload.get('modified') == stamp for t in tickets):
        return False
    known = {i for t in tickets for i in t.payload.get('printed_ids') or ()}
    on_clover = {l.get('id') for l in (raw.get('lineItems') or {}).get('elements', [])}
    return not ((tablet_sent(session, raw['id']) & on_clover) - known)


def _process(session, client, raw, *, location_id, source_system_id, employees, lock, end):
    """Ingest one Clover order and refresh its kitchen ticket."""
    if not raw.get('id') or raw.get('createdTime') is None:
        raise ValueError('Clover order is missing its identifier or creation time')
    before = session.execute(select(m.Order.employee_id, m.Order.source_employee_id).where(
        m.Order.source_system_id == source_system_id, m.Order.source_order_id == raw['id'])).first()
    order, _ = a._ingest_order(session, raw, location_id=location_id,
        source_system_id=source_system_id, employee_by_source_id=employees,
        ingestion_run_id=lock.id, retrieved_at=end)
    # KITCHEN_BOARD_KEEPS_SERVER_001: the board never erases who served an order. If the same
    # Clover employee could not be found here, the person the main Clover import set stays.
    if order.employee_id is None and before is not None and before.employee_id is not None \
            and before.source_employee_id == order.source_employee_id:
        order.employee_id = before.employee_id
    capture = DetailCapture(client)
    ingest_order_item_and_modifier_detail(session, capture, raw, order,
        source_system_id=source_system_id, ingestion_run_id=lock.id,
        retrieved_at=end, mirror_source_record=a._mirror_source_record)
    session.flush()
    categories = categories_by_line(session, location_id, [raw['id']])
    drinks = {line_id for line_id, names in categories.items() if is_beverage(names)}
    sent, held = tablet_sent(session, raw['id']), tablet_held(session, raw['id'])
    payload = ticket_payload(raw, capture.lines, drinks, sent=sent, held=held)
    # A ticket also exists while kitchen dishes wait to be sent, so the minute
    # check can see them go out even if Clover does not mark the order modified.
    if payload['lines'] or (payload['unsent'] and not payload['paid']) \
            or session.get(Ticket, (location_id, raw['id'])) is not None:
        save_ticket(session, location_id=location_id, order=order, payload=payload, synced_at=end)
    if bar_on():
        drinks_payload = ticket_payload(raw, capture.lines, drinks, drinks=True, sent=sent, held=held,
                                        now_ids=bar_now_ids(raw, capture.lines, categories))
        if drinks_payload['lines'] or (drinks_payload['unsent'] and not drinks_payload['paid']) \
                or session.get(Ticket, (location_id, bar_id(raw['id']))) is not None:
            save_ticket(session, location_id=location_id, order=order, payload=drinks_payload,
                        synced_at=end, ticket_id=bar_id(raw['id']))


def check_open_tickets(session, client, merchant_id, location_id, seen, process):
    """Once a minute, ask Clover about each open ticket's order (one GET each):
    - deleted in Clover: the ticket stays, flagged DELETED IN CLOVER, until cleared;
    - a dish sent to the kitchen that the board has not shown yet: read it now,
      in case Clover did not mark the order as modified when it was sent;
    - paid with nothing for the kitchen (a bar order): its hidden ticket is dropped.
    Returns the number of orders that could not be read."""
    cutoff = now() - RECHECK_FOR
    failed = 0
    sources = {clover_id(t.order_id)
               for t in pending(session, location_id) + pending(session, location_id, 'bar')
               if (t.created_at if t.created_at.tzinfo else t.created_at.replace(tzinfo=timezone.utc)) >= cutoff}
    for order_id in sorted(sources - seen):
        result = client.get(f'/v3/merchants/{merchant_id}/orders/{order_id}',
                            params={'expand': 'employee,lineItems'})
        if (not result.ok and result.status_code == 404) or (result.ok and (result.data or {}).get('deleted')):
            mark_deleted(session, location_id, order_id)
            mark_deleted(session, location_id, bar_id(order_id))
            continue
        if not result.ok or not isinstance(result.data, dict) or result.data.get('id') != order_id:
            continue  # unknown answer: try again next minute, change nothing
        raw = result.data
        items = (raw.get('lineItems') or {}).get('elements', [])
        printed = {l['id'] for l in items if l.get('id') and l.get('printed') is True and not l.get('isOrderFee')}
        printed |= tablet_sent(session, order_id) & {l.get('id') for l in items}
        printed -= tablet_held(session, order_id)
        known = set()
        for t in _both(session, location_id, order_id):
            known.update(t.payload.get('printed_ids') or ())
        if printed - known:
            try:
                with session.begin_nested():
                    process(raw)
            except Exception:
                failed += 1
                LOG.error('Kitchen re-check could not read one Clover order for Location %s', location_id)
        elif is_paid(raw):
            drop_if_empty(session, location_id, order_id)
            drop_if_empty(session, location_id, bar_id(order_id))
    return failed


def _tag_lock(session, lock):
    lock.notes = f'{LOCK_TAG} kitchen orders; RUNNING'
    session.commit()


def _clear_crashed_kitchen_lock(session, location_id):
    """A kitchen worker that died mid-cycle leaves its lock RUNNING. Only a lock
    tagged by the kitchen worker and older than any real kitchen cycle is cleared."""
    run = session.scalars(select(m.IngestionRun).where(
        m.IngestionRun.lock_key == a._acquisition_lock_key(location_id),
        m.IngestionRun.status == a.STATUS_RUNNING)).first()
    if run is None or not (run.notes or '').startswith(LOCK_TAG):
        return False
    started = run.started_at if run.started_at.tzinfo else run.started_at.replace(tzinfo=timezone.utc)
    if now() - started < KITCHEN_LOCK_STALE:
        return False
    run.status = 'FAILED'
    run.finished_at = now()
    run.lock_key = None
    run.error_summary = 'Kitchen worker interrupted mid-cycle; lock cleared by the next kitchen cycle.'
    session.commit()
    return True


def server_ids(session, location_id, merchant_id, source_system_id):
    """Clover employee ID -> RF-One person, the same way the main Clover import finds people:
    the Registry's Clover links for this site's merchant (employee_clover_links), on top of the
    old per-person Clover ID kept for people never linked that way."""
    ids = a._existing_ids_by_source(session, m.Employee,
        source_system_id=source_system_id, source_id_column='source_employee_id')
    ids.update({external: employee for external, employee in session.execute(select(
        m.EmployeeCloverLink.external_employee_id, m.EmployeeCloverLink.employee_id).where(
        m.EmployeeCloverLink.location_id == location_id, m.EmployeeCloverLink.merchant_id == merchant_id,
        m.EmployeeCloverLink.employee_id.is_not(None)))})
    return ids


def run_cycle(session, location_id, client=None, check_deleted=True):
    board = session.get(Board, location_id)
    if board is None:
        raise ValueError('Kitchen Board is not initialized for this Location')
    merchant = a._resolve_clover_merchant(session, location_id)
    if merchant is None:
        raise ValueError('Location is not a configured Clover Location')
    source_system_id, merchant_id = merchant
    # Each restaurant has its own Clover connection (Mount Dora is not Winter Park's).
    client = client or a.get_location_client(merchant_id)
    end = now()
    start = a._aware_utc(board.last_sync or board.since) - timedelta(minutes=2)
    lock = None
    for attempt in range(2):
        try:
            # CORRECTION lock mode is deliberately excluded from other consumers' Live
            # Cursor: an order-only run must never claim payment/refund coverage.
            lock = a._acquire_import_lock(session, location_id=location_id,
                source_system_id=source_system_id, period_start=start, period_end=end,
                mode=a.MODE_CORRECTION if hasattr(a, 'MODE_CORRECTION') else 'CORRECTION')
            break
        except a.ImportAlreadyRunningError:
            session.rollback()
            if attempt == 0 and _clear_crashed_kitchen_lock(session, location_id):
                continue
            # Another Clover download holds the lock. Say so on the board if it lasts.
            board = session.get(Board, location_id)
            last = a._aware_utc(board.last_sync) if board.last_sync else None
            if last is None or (now() - last).total_seconds() > 60:
                board.sync_error = 'Another Clover download is running; the board updates when it finishes.'
                session.commit()
            return False
    _tag_lock(session, lock)
    summary = a.ImportSummary(location_id=location_id, period_start=start, period_end=end)
    try:
        if getattr(client, 'merchant_id', None) != merchant_id:
            raise ValueError('Clover credentials do not match this Location')
        account = require_ok(client.get(f'/v3/merchants/{merchant_id}'), 'merchant account')
        if account.get('id') != merchant_id:
            raise ValueError('Clover returned a different merchant')
        result = a.paginate(client, f'/v3/merchants/{merchant_id}/orders', extra_params={
            'filter': [f'modifiedTime>={int(start.timestamp()*1000)}', f'modifiedTime<={int(end.timestamp()*1000)}'],
            'expand': 'employee,lineItems',
        })
        orders = require_complete(result, 'Kitchen orders')
        employees = server_ids(session, location_id, merchant_id, source_system_id)
        since = a._aware_utc(board.since)

        def process(raw):
            _process(session, client, raw, location_id=location_id, source_system_id=source_system_id,
                     employees=employees, lock=lock, end=end)

        seen, failed = set(), 0
        for raw in orders:
            if raw.get('id') and raw.get('createdTime') is not None:
                if datetime.fromtimestamp(raw['createdTime']/1000, timezone.utc) < since:
                    continue
                seen.add(raw['id'])
                if _already_read(session, location_id, raw):
                    continue
            # One unreadable order never blocks every other ticket: it is retried
            # (the cursor does not advance) and the board says something is wrong.
            try:
                with session.begin_nested():
                    process(raw)
                summary.orders_updated += 1
            except Exception:
                failed += 1
                LOG.error('Kitchen sync could not read one Clover order for Location %s; will retry', location_id)
            lock.heartbeat_at = now()
        if check_deleted:
            failed += check_open_tickets(session, client, merchant_id, location_id, seen, process)
        board = session.get(Board, location_id)
        if failed:
            board.sync_error = (f'{failed} Clover order(s) could not be read; retrying automatically. '
                                'Check the paper ticket for recent changes.')
            summary.errors.append(board.sync_error)
        else:
            board.last_sync = end
            board.sync_error = None
        a._finalize_import_run(lock, summary, location_id=location_id, mode='CORRECTION')
        lock.resource_type = 'kitchen_orders'
        session.commit()
        return not failed
    except Exception:
        # Roll back the entire window. Retry from the last complete checkpoint;
        # an empty/failed response must not erase tickets or advance the cursor.
        session.rollback()
        board = session.get(Board, location_id)
        board.sync_error = 'Clover synchronization failed; retrying automatically.'
        lock = session.get(m.IngestionRun, lock.id)
        summary.window_scan_failed = True
        summary.errors.append(board.sync_error)
        a._finalize_import_run(lock, summary, location_id=location_id, mode='CORRECTION')
        lock.resource_type = 'kitchen_orders'
        session.commit()
        raise


def clear_hour():
    """Local hour for the nightly clear (KITCHEN_BOARD_CLEAR_HOUR, default 4); 'off' disables it."""
    value = os.environ.get('KITCHEN_BOARD_CLEAR_HOUR', '4').strip().lower()
    return None if value in ('off', '') else int(value)


def nightly_clear_due(local_now, hour, last_day):
    """The boundary to clear before, once per local day after `hour`, else None."""
    if hour is None or local_now.hour < hour or last_day == local_now.date():
        return None
    return local_now.replace(hour=hour, minute=0, second=0, microsecond=0)


def run_forever(session_factory, location_id, interval=15):
    from zoneinfo import ZoneInfo
    stop = threading.Event()
    hour, last_clear = clear_hour(), None
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    cycle = 0
    while not stop.is_set():
        try:
            with session_factory() as session:
                # Open-ticket check about once a minute, not every 15 seconds.
                run_cycle(session, location_id, check_deleted=(cycle % 4 == 0))
                location = session.get(m.Location, location_id)
                local_now = datetime.now(ZoneInfo(location.timezone or 'America/New_York'))
                boundary = nightly_clear_due(local_now, hour, last_clear)
                if boundary is not None:
                    cleared = clear_open(session, location_id, boundary)
                    last_clear = local_now.date()
                    LOG.info('Nightly clear for Location %s: %s open tickets moved to the archive', location_id, cleared)
        except Exception:
            # Do not log credentials, raw responses or exception strings.
            LOG.error('Kitchen order sync failed for Location %s; next cycle will retry', location_id)
        cycle += 1
        stop.wait(interval)
