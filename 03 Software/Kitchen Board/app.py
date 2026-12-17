"""Kitchen Board HTTP factory. No DDL, network calls or background jobs at import."""
import hmac
import os
import base64
import hashlib
import re
import secrets
from pathlib import Path
from datetime import timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo

import bootstrap  # noqa: F401
from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import select
from rfone_data_store import models as m
from store import BAR, Board, Ticket, at_station, clover_id, is_bar_seat, now, pending, release, undo_release, shown_server, shown_title, UNDO_MINUTES
from kitchen_filter import categories_by_line, kitchen_payload, timing_by_line
from display_settings import read_settings, save_settings, validated, SettingsError, SettingsConflict
import pickup as pickups
import due


# The screen and pass codes are typed by people, so they may be short; the session
# secret is never typed and stays long. Short codes are protected by the lockout below.
MIN_SECRET_LENGTH = 32
MIN_CODE_LENGTH = 6
MAX_FAILED_ATTEMPTS = 5
LOCKOUT = timedelta(minutes=15)
SIGNED_IN_FOR = timedelta(days=365)


def create_app(session_factory, *, secret, view_token, release_token, local=False, language=None,
               call_link=None, link_token=None):
    if len(secret or '') < MIN_SECRET_LENGTH:
        raise ValueError(f'The Kitchen Board session secret must contain at least {MIN_SECRET_LENGTH} characters')
    if any(len(value or '') < MIN_CODE_LENGTH for value in (view_token, release_token)):
        raise ValueError(f'The screen and pass codes must each contain at least {MIN_CODE_LENGTH} characters')
    if len({secret, view_token, release_token}) != 3:
        raise ValueError('Use three distinct Kitchen Board secrets')
    if link_token is not None and (len(link_token) < MIN_SECRET_LENGTH or link_token in (secret, view_token, release_token)):
        raise ValueError(f'The Kitchen Call link key must be its own key of at least {MIN_SECRET_LENGTH} characters')
    app = Flask(__name__)
    app.secret_key = secret
    # A screen or tablet signs in once and stays signed in across browser restarts.
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict',
                      SESSION_COOKIE_SECURE=not local, MAX_CONTENT_LENGTH=4096,
                      PERMANENT_SESSION_LIFETIME=SIGNED_IN_FOR)
    failures = {}  # client address -> (failed attempts, locked until)

    def client_address():
        # App Runner appends the real client last in X-Forwarded-For; earlier entries can be forged.
        forwarded = request.headers.get('X-Forwarded-For', '')
        return forwarded.split(',')[-1].strip() or request.remote_addr or ''

    def locked_out():
        count, until = failures.get(client_address(), (0, None))
        if until is not None and now() < until:
            return True
        if until is not None:
            failures.pop(client_address(), None)
        return False

    def record_failure():
        address = client_address()
        if len(failures) > 10000:
            failures.clear()
        count, _ = failures.get(address, (0, None))
        count += 1
        failures[address] = (count, now() + LOCKOUT if count >= MAX_FAILED_ATTEMPTS else None)

    def record_success():
        failures.pop(client_address(), None)
    locale = language or ('it' if local else 'en')
    # Kitchen Call: the servers' phones. Without it the pass still sees and closes every pickup.
    link = call_link or pickups.NoPhones()
    if locale not in ('en','it'):
        raise ValueError('Supported interface languages: en, it')
    component = (Path(__file__).parent / 'templates' / '_how_works.html').read_text(encoding='utf-8')
    help_hashes = ' '.join("'sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() + "'"
                           for script in re.findall(r'<script>(.*?)</script>', component, re.S))

    def bearer():
        header = request.headers.get('Authorization', '')
        return header[7:] if header.startswith('Bearer ') else ''

    def is_token(candidate, expected):
        return hmac.compare_digest(candidate.encode(), expected.encode())

    def kitchen_screen_csrf():
        # The kitchen screen (TV) may press Picked up from its own page, with that page's code.
        return bool(session.get('board_view') and session.get('board_csrf')
                    and is_token(request.headers.get('X-CSRF-Token', ''), session['board_csrf']))

    def allowed(write=False, configuration=False, kitchen_screen=False):
        def decorate(fn):
            @wraps(fn)
            def wrapped(*args, **kwargs):
                token = bearer()
                if token and locked_out():
                    abort(429)
                valid = is_token(token, release_token) or (not write and is_token(token, view_token))
                if token and not valid:
                    record_failure()
                if not write and session.get('board_view'):
                    valid = True
                if configuration and session.get('board_manage'):
                    valid = True
                # The pass tablet, signed in with the release code, releases from its own page.
                # A browser write must carry the page's CSRF code, so no other site can trigger it.
                if (write and not configuration and session.get('board_manage') and session.get('pass_csrf')
                        and is_token(request.headers.get('X-CSRF-Token', ''), session['pass_csrf'])):
                    valid = True
                if kitchen_screen and kitchen_screen_csrf():
                    valid = True
                if not valid:
                    if request.path.startswith('/api/'):
                        abort(401)
                    return redirect(url_for('login', next=request.path))
                return fn(*args, **kwargs)
            return wrapped
        return decorate

    @app.after_request
    def secure(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = f"default-src 'self'; script-src 'self' {help_hashes}; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'"
        return response

    @app.context_processor
    def labels():
        return {'locale': locale, 'it': locale == 'it'}

    def configured(db, location_id):
        board = db.get(Board, location_id)
        location = db.get(m.Location, location_id)
        if board is None or location is None:
            abort(404)
        if not location.timezone:
            abort(409, description='Location timezone is required')
        return board, location

    def source_ids(tickets):
        # Addition tickets read categories and timing from their original Clover order.
        return sorted({clover_id(t.order_id) for t in tickets})

    def bar_no_call(location_id):
        """Shelbi, 17 Dec 2026: at Mount Dora the bar is a few steps from every table, so the
        bartender clears a table's drinks with one tap (Picked up) and nobody is called.
        KITCHEN_BOARD_BAR_NO_CALL lists the locations, e.g. "2"; empty keeps the call."""
        raw = os.environ.get('KITCHEN_BOARD_BAR_NO_CALL', '')
        return str(location_id) in {p.strip() for p in raw.split(',') if p.strip()}

    def serialize(ticket, location, category_lookup=None, timing_lookup=None):
        created = ticket.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        bar = ticket.order_id.startswith(BAR)
        return {**kitchen_payload(ticket.payload, category_lookup or {}, timing_lookup, bar=bar), 'order_id': ticket.order_id, 'rfone_order_id': ticket.rfone_order_id,
                'station': 'bar' if bar else 'kitchen', 'bar_seat': is_bar_seat(ticket.payload, ticket.order_id),
                'no_call': bar and bar_no_call(ticket.location_id),
                'created_at': created.isoformat(), 'local_time': created.astimezone(ZoneInfo(location.timezone)).strftime('%H:%M'),
                'released_at': ticket.released_at.isoformat() if ticket.released_at else None,
                'released_by': ticket.released_by,
                'title': shown_title(ticket.payload, ticket.order_id),
                'server': shown_server(ticket.payload.get('server')),
                'source_order_id': ticket.payload.get('addition_to') or ticket.payload.get('part_of') or ticket.order_id}

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        error = False
        locked = False
        if request.method == 'POST' and locked_out():
            locked = True
        elif request.method == 'POST':
            candidate=request.form.get('token','')
            manager=is_token(candidate,release_token)
            if manager or is_token(candidate, view_token):
                record_success()
                session.clear()
                session.permanent = True
                session['board_view'] = True
                session['board_manage'] = manager
                target = request.args.get('next', '/')
                # Only a path on this site: '//x' or any backslash can lead a browser off-site.
                safe = target.startswith('/') and not target.startswith('//') and chr(92) not in target
                return redirect(target if safe else '/')
            record_failure()
            error = True
            locked = locked_out()
        status = 429 if locked else (401 if error else 200)
        return render_template('login.html', error=error, locked=locked), status

    @app.get('/')
    @allowed()
    def home():
        with session_factory() as db:
            locations = list(db.execute(select(Board.location_id, m.Location.name)
                .join(m.Location, m.Location.id == Board.location_id)))
            return render_template('home.html', locations=locations)

    @app.get('/board/<int:location_id>')
    @allowed()
    def board_page(location_id):
        if 'board_csrf' not in session:
            session['board_csrf'] = secrets.token_urlsafe(32)
        with session_factory() as db:
            _, location = configured(db, location_id)
            return render_template('board.html', location=location, csrf=session['board_csrf'])

    @app.get('/bar/<int:location_id>')
    @allowed()
    def bar_page(location_id):
        # Shelbi, 11 Dec: the bar board. Same screen as the kitchen's, drinks only, on a tablet.
        if 'board_csrf' not in session:
            session['board_csrf'] = secrets.token_urlsafe(32)
        with session_factory() as db:
            _, location = configured(db, location_id)
            return render_template('board.html', location=location, csrf=session['board_csrf'], station='bar')

    def station_arg():
        return 'bar' if request.args.get('station') == 'bar' else 'kitchen'

    @app.get('/api/locations/<int:location_id>/orders')
    @allowed()
    def orders(location_id):
        with session_factory() as db:
            board, location = configured(db, location_id)
            last = board.last_sync
            if last and not last.tzinfo:
                last = last.replace(tzinfo=timezone.utc)
            waiting = pending(db, location_id, station_arg())
            categories = categories_by_line(db, location_id, source_ids(waiting))
            timings = timing_by_line(db, location_id, source_ids(waiting))
            tickets = [serialize(t, location, categories, timings) for t in waiting]
            # Pino, 13 Dec 2026: the countdown to the standard release, from the POS rules of service.
            rules = None if station_arg() == 'bar' else due.load_rules(db, location_id)
            for ticket in tickets:
                ticket['due_minutes'] = due.due_minutes(ticket['lines'], categories, rules)
            # A ticket with no food left is hidden, unless it tells the kitchen to stop something.
            tickets = [ticket for ticket in tickets if ticket['lines'] or ticket.get('deleted_in_clover')
                       or (ticket.get('changes') or {}).get('removed')]
            return jsonify(orders=tickets,
                visible_count=board.visible_count, total=len(tickets),
                display_settings=read_settings(db,board),
                last_sync=last.isoformat() if last else None, sync_error=bool(board.sync_error),
                # The worker's own words (English); the Italian screen keeps its general message.
                sync_message=board.sync_error if locale == 'en' else None,
                stale=not last or (now()-last).total_seconds() > 60)

    def from_kitchen_screen():
        # Shelbi, 11 Dec: the kitchen sends out and undoes from the TV; it is always recorded as Kitchen.
        from_pass = bool(session.get('pass_csrf') and is_token(request.headers.get('X-CSRF-Token', ''), session['pass_csrf']))
        return kitchen_screen_csrf() and not from_pass

    @app.post('/api/locations/<int:location_id>/orders/<order_id>/release')
    @allowed(write=True, kitchen_screen=True)
    def release_order(location_id, order_id):
        body = request.get_json(silent=True)
        if isinstance(body, dict) and from_kitchen_screen():
            body = {**body, 'released_by': 'Bar' if order_id.startswith(BAR) else 'Kitchen'}
        if not isinstance(body, dict) or not isinstance(body.get('released_by'), str) or not 1 <= len(body['released_by'].strip()) <= 255:
            abort(400)
        # Optional: release only these dishes (line ids from the orders feed).
        line_ids = body.get('line_ids')
        if line_ids is not None and (not isinstance(line_ids, list) or not 1 <= len(line_ids) <= 200
                                     or not all(isinstance(i, str) and 0 < len(i) <= 128 for i in line_ids)):
            abort(400)
        with session_factory() as db:
            configured(db, location_id)
            try:
                result = release(db, location_id, order_id, body['released_by'].strip(), line_ids)
            except LookupError:
                abort(404)
            except ValueError:
                return jsonify(error='Those dishes are not open on this ticket.'), 409
            done = db.get(Ticket, (location_id, result.get('part_id') or order_id))
            # Drinks for a guest at the bar: the bartender serves them, nobody is called.
            bar_seat = order_id.startswith(BAR) and done is not None and is_bar_seat(done.payload, done.order_id)
            quiet = bar_seat or (order_id.startswith(BAR) and bar_no_call(location_id))
            if not result.get('already_released') and not quiet:
                # What just went out becomes one pickup: the server's phone is called now.
                pickups.start(db, location_id, result.get('part_id') or order_id, link)
            return jsonify(result)

    @app.post('/api/locations/<int:location_id>/orders/<order_id>/undo-release')
    @allowed(write=True, kitchen_screen=True)
    def undo_release_order(location_id, order_id):
        body = request.get_json(silent=True)
        if isinstance(body, dict) and from_kitchen_screen():
            body = {**body, 'undone_by': 'Bar' if order_id.startswith(BAR) else 'Kitchen'}
        if not isinstance(body, dict) or not isinstance(body.get('undone_by'), str) or not 1 <= len(body['undone_by'].strip()) <= 255:
            abort(400)
        with session_factory() as db:
            configured(db, location_id)
            refs = pickups.open_refs(db, location_id, order_id)
            try:
                result = undo_release(db, location_id, order_id, body['undone_by'].strip())
                pickups.mark_undone(db, location_id, order_id, refs, link)
                return jsonify(result)
            except LookupError:
                abort(404)
            except PermissionError:
                return jsonify(error=f'Undo is only possible within {UNDO_MINUTES} minutes of the release, '
                                     'and not once an addition ticket exists.'), 409

    @app.post('/api/locations/<int:location_id>/settings')
    @allowed(write=True)
    def settings(location_id):
        body = request.get_json(silent=True)
        try: changes=validated(body)
        except SettingsError: abort(400)
        with session_factory() as db:
            board, _ = configured(db, location_id)
            try: result=save_settings(db,board,changes)
            except SettingsConflict: abort(409)
        return jsonify(result)

    @app.route('/settings/<int:location_id>',methods=['GET','POST'])
    @allowed(write=True,configuration=True)
    def display_settings_page(location_id):
        if 'settings_csrf' not in session:
            session['settings_csrf']=secrets.token_urlsafe(32)
        error=None; status=200
        with session_factory() as db:
            board,location=configured(db,location_id)
            values=read_settings(db,board)
            if request.method=='POST':
                if not is_token(request.form.get('csrf_token',''),session['settings_csrf']): abort(403)
                submitted=request.form.to_dict()
                try:
                    changes=validated(submitted,form=True)
                    if set(changes)!={'visible_count','font_family','font_size','row_count','layout'}:
                        raise SettingsError('invalid')
                    revision=submitted.get('revision','')
                    if not revision.isascii() or not revision.isdigit(): raise SettingsError('revision')
                    save_settings(db,board,changes,expected_revision=int(revision))
                    return redirect(url_for('display_settings_page',location_id=location_id,saved='1'))
                except SettingsConflict:
                    db.rollback(); status=409
                    error=('Le impostazioni sono state cambiate da un’altra pagina. Ricarica prima di salvare; i tuoi valori sono ancora qui.' if locale=='it'
                           else 'Settings changed in another page. Reload before saving; your draft is still shown.')
                except SettingsError:
                    db.rollback(); status=400
                    error=('Controlla i valori: colonne da 1 a 16, righe da 1 a 3 e carattere da 12 a 36 pixel.' if locale=='it'
                           else 'Check the values: 1–16 columns, 1–3 rows and 12–36 pixel text.')
                values={**values,**{key:submitted[key] for key in values if key in submitted}}
            return render_template('settings.html',location=location,values=values,error=error,
                saved=request.args.get('saved')=='1' and request.method=='GET',csrf=session['settings_csrf']),status

    @app.get('/pass/<int:location_id>')
    @allowed(write=True, configuration=True)
    def pass_page(location_id):
        if 'pass_csrf' not in session:
            session['pass_csrf'] = secrets.token_urlsafe(32)
        with session_factory() as db:
            _, location = configured(db, location_id)
            return render_template('pass.html', location=location, csrf=session['pass_csrf'], undo_minutes=UNDO_MINUTES)

    @app.get('/api/locations/<int:location_id>/released')
    @allowed(write=True, configuration=True)
    def recently_released(location_id):
        # What went out in the last minutes, newest first, so the pass can undo a mistake.
        with session_factory() as db:
            _, location = configured(db, location_id)
            since = now() - timedelta(minutes=UNDO_MINUTES)
            tickets = list(db.scalars(select(Ticket).where(Ticket.location_id == location_id, at_station('kitchen'),
                Ticket.released_at.is_not(None), Ticket.released_at >= since)
                .order_by(Ticket.released_at.desc(), Ticket.order_id).limit(30)))
            categories = categories_by_line(db, location_id, source_ids(tickets))
            return jsonify(released=[serialize(t, location, categories) for t in tickets])

    @app.get('/api/locations/<int:location_id>/pickups')
    @allowed(write=True, configuration=True, kitchen_screen=True)
    def open_pickups(location_id):
        # Asked by the pass tablet and the kitchen screen every two seconds; this is also when the timers run.
        with session_factory() as db:
            configured(db, location_id)
            return jsonify(pickups=pickups.for_station(pickups.tick(db, location_id, link), station_arg()), phones=link.connected,
                           call_all_after=int(pickups.CALL_ALL_AFTER.total_seconds()),
                           manager_after=int(pickups.MANAGER_AFTER.total_seconds()),
                           close_after=int(pickups.CLOSE_AFTER.total_seconds()))

    @app.post('/api/locations/<int:location_id>/pickups/<ticket_id>/picked-up')
    @allowed(write=True, kitchen_screen=True)
    def pickup_done(location_id, ticket_id):
        # Shelbi, 11 Dec: the kitchen may press Picked up on the TV too; it is recorded as Kitchen.
        actor = ('Bar' if station_arg() == 'bar' else 'Kitchen') if from_kitchen_screen() else 'Pass'
        with session_factory() as db:
            configured(db, location_id)
            try:
                return jsonify(pickup=pickups.picked_up(db, location_id, ticket_id, actor, link))
            except LookupError:
                abort(404)

    @app.get('/api/locations/<int:location_id>/staff')
    def staff(location_id):
        # For Kitchen Call's setup page only (machine key): the server names exactly as Clover
        # puts them on orders, so a phone is matched to the right server.
        if not link_token or not is_token(request.headers.get('X-Board-Token', ''), link_token):
            abort(401)
        with session_factory() as db:
            configured(db, location_id)
            rows = db.scalars(select(Ticket.payload).where(Ticket.location_id == location_id,
                                                           Ticket.created_at >= now() - timedelta(days=60)))
            names = sorted({p.get('server') for p in rows if p.get('server')}, key=str.lower)
            return jsonify(names=names)

    @app.get('/archive/<int:location_id>')
    @allowed()
    def archive(location_id):
        try:
            page = max(1, int(request.args.get('page', 1)))
        except ValueError:
            abort(400)
        with session_factory() as db:
            _, location = configured(db, location_id)
            tickets = list(db.scalars(select(Ticket).where(Ticket.location_id == location_id, at_station('kitchen'),
                Ticket.released_at.is_not(None)).order_by(Ticket.released_at.desc(), Ticket.order_id)
                .offset((page-1)*40).limit(41)))
            categories = categories_by_line(db, location_id, source_ids(tickets[:40]))
            return render_template('archive.html', location=location, page=page,
                tickets=[serialize(t, location, categories) for t in tickets[:40]], more=len(tickets)>40)

    @app.get('/exit')
    @allowed()
    def exit_board():
        with session_factory() as db:
            locations = list(db.execute(select(Board.location_id, m.Location.name)
                .join(m.Location, m.Location.id == Board.location_id)))
            return render_template('home.html', locations=locations)

    return app
