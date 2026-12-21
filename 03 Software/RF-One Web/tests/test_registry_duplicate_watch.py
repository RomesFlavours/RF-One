"""REGISTRY_DUPLICATE_WATCH_001 (21 Dec 2026): the daily duplicate check. Read only: it lists Registry cards with
the same name or email and Clover employees with the same name at one merchant, marks the pairs a manager
recorded as different people, runs once a day for all workers after 07:00 New York, emails the owner and
administrators once a day only when something is unresolved, and shows admins a banner and a list page.
Disposable SQLite only, no Clover, no SMTP."""
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
import os, sys, tempfile, unittest
from unittest import mock
from zoneinfo import ZoneInfo

from flask import Flask, abort, request
from jinja2 import ChoiceLoader, DictLoader
from sqlalchemy import select, func

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'RF-One Data Store'), str(ROOT / 'RF-One Web')]
from rfone_data_store import models as m, access_profiles as profiles, clover_role_sync as sync
from rfone_data_store import registry_duplicate_watch as watch
from rfone_data_store import kitchen  # noqa: F401  (tables)
from rfone_data_store.training import workspace as training_ws  # noqa: F401  (tables)
from rfone_data_store.database import create_configured_engine, create_session_factory
from role_profile_routes import register_role_profile_routes

NY = ZoneInfo('America/New_York')


def ts(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=NY).timestamp()


class Sender:
    def __init__(self, fail=()):
        self.sent, self.fail = [], set(fail)

    def __call__(self, *, to_address, subject, text_body):
        if to_address in self.fail:
            raise RuntimeError('smtp down')
        self.sent.append((to_address, subject, text_body))


class DuplicateWatchTest(unittest.TestCase):
    def setUp(self):
        os.environ.pop(watch.ENV, None)
        os.environ.pop('RFONE_UI_LANGUAGE', None)
        watch.reset_for_tests()
        self.addCleanup(watch.reset_for_tests)
        self.tmp = tempfile.TemporaryDirectory(prefix='registry-dup-watch-')
        self.engine = create_configured_engine('sqlite:///' + str(Path(self.tmp.name) / 'test.db'))
        m.Base.metadata.create_all(self.engine)
        self.factory = create_session_factory(self.engine)
        self.addCleanup(self.tmp.cleanup); self.addCleanup(self.engine.dispose)
        with self.factory() as db:
            source = m.SourceSystem(code='CLOVER', name='Clover'); db.add(source); db.flush()
            wp = m.Merchant(name='WP', source_system_id=source.id, source_merchant_id='WP'); db.add(wp); db.flush()
            md = m.Merchant(name='MD', source_system_id=source.id, source_merchant_id='MD'); db.add(md); db.flush()
            self.wp = m.Location(name='Winter Park', merchant_id=wp.id, source_system_id=source.id, source_location_id='WP', timezone='America/New_York')
            self.md = m.Location(name='Mount Dora', merchant_id=md.id, source_system_id=source.id, source_location_id='MD', timezone='America/New_York')
            db.add_all([self.wp, self.md]); db.flush()
            self.wp, self.md, self.source = self.wp.id, self.md.id, source.id
            owner = m.RFOneAccount(username='owner', display_name='Owner', password_hash='!', status='ACTIVE', is_owner=True, is_admin=True, session_version=1, email='owner@example.invalid')
            admin = m.RFOneAccount(username='admin', display_name='Admin', password_hash='!', status='ACTIVE', is_admin=True, session_version=1, contact_email='admin@example.invalid')
            off = m.RFOneAccount(username='off', display_name='Off', password_hash='!', status='INACTIVE', is_admin=True, session_version=1, email='off@example.invalid')
            staff = m.RFOneAccount(username='staff', display_name='Staff', password_hash='!', status='ACTIVE', session_version=1, email='staff@example.invalid')
            noemail = m.RFOneAccount(username='noemail', display_name='No email', password_hash='!', status='ACTIVE', is_admin=True, session_version=1)
            db.add_all([owner, admin, off, staff, noemail]); db.commit()
            self.owner, self.admin_id, self.staff = owner.id, admin.id, staff.id

    # -- helpers ----------------------------------------------------------------------------------------------------
    def card(self, name, email=None, active=None):
        with self.factory() as db:
            e = m.Employee(display_name=name, email=email, active=active)
            db.add(e); db.commit(); return e.id

    def link(self, card, ext, loc=None, name=None, state='PRESENT'):
        loc = loc or self.wp
        with self.factory() as db:
            merchant = 'WP' if loc == self.wp else 'MD'
            snapshot = {'name': name} if name is not None else {}
            db.add(m.EmployeeCloverLink(employee_id=card, location_id=loc, merchant_id=merchant, external_employee_id=ext, state=state, snapshot=snapshot))
            db.commit()

    def groups(self):
        with self.factory() as db:
            return watch.find_duplicates(db)

    def keys(self, groups, marked=None):
        return sorted(g['key'] for g in groups if marked is None or g['marked_different'] is marked)

    def incident(self):
        """18 Dec: Alexus Beyer added on the Clover device (auto-filed card) and again in Registry with a second
        Clover employee; Isabelle Kopp the same; Giulia Pagliaro with an email in different case."""
        a1 = self.card('Alexus Beyer', 'AlexusBeyer@icloud.com'); self.link(a1, 'CLV-A1', name='Alexus Beyer')
        a2 = self.card('beyer  ALEXUS', 'alexusbeyer@icloud.com'); self.link(a2, 'CLV-A2', name='Alexus Beyer')
        i1 = self.card('Isabelle Kopp'); self.link(i1, 'CLV-I1', name='Isabelle Kopp')
        i2 = self.card('Isabelle Kopp'); self.link(i2, 'CLV-I2', name='ISABELLE KOPP')
        g1 = self.card('Giulia Pagliaro', 'Giulia.P@Example.invalid'); self.link(g1, 'CLV-G1', loc=self.md, name='Giulia Pagliaro')
        g2 = self.card('G. Pagliaro', 'giulia.p@example.INVALID')
        return a1, a2, i1, i2, g1, g2

    # -- detection --------------------------------------------------------------------------------------------------
    def test_incident_shapes_are_found(self):
        a1, a2, i1, i2, g1, g2 = self.incident()
        groups = self.groups()
        by_key = {g['key']: g for g in groups}
        self.assertEqual(self.keys(groups), sorted([f'cards:{a1},{a2}', f'cards:{i1},{i2}', f'cards:{g1},{g2}',
                                                    'clover:WP:CLV-A1,CLV-A2', 'clover:WP:CLV-I1,CLV-I2']))
        self.assertEqual(by_key[f'cards:{a1},{a2}']['matched'], ['name', 'email'])
        self.assertEqual(by_key[f'cards:{g1},{g2}']['matched'], ['email'])
        clover = by_key['clover:WP:CLV-A1,CLV-A2']
        self.assertEqual([(x['clover_id'], x['card_id'], x['site'], x['dismissed']) for x in clover['members']],
                         [('CLV-A1', a1, 'Winter Park', False), ('CLV-A2', a2, 'Winter Park', False)])
        self.assertFalse(any(g['marked_different'] for g in groups))
        # Alexus and Isabelle each have a cards group and a Clover group: still one person each.
        self.assertEqual(watch.count_people(groups), 3)

    def test_namesake_marked_different_is_listed_but_not_counted(self):
        first = self.card('Maria Rossi', 'maria1@example.invalid')
        with self.factory() as db:
            person = profiles.create_profile_person(db, name='Maria Rossi', company_ids=[], assignments=[], actor=self.owner,
                                                    email='maria2@example.invalid', duplicate_decision='different')
            db.commit(); second = person.id
        [group] = self.groups()
        self.assertEqual((group['key'], group['marked_different']), (f'cards:{first},{second}', True))
        with self.factory() as db:
            result = watch.run_check(db, ts(21, 8))
        self.assertEqual((result['unresolved'], result['people'], result['total']), (0, 0, 1))
        # The answer no longer holds once the new card's email is changed to the first one's.
        with self.factory() as db:
            db.get(m.Employee, second).email = 'MARIA1@example.invalid'; db.commit()
        [group] = self.groups()
        self.assertFalse(group['marked_different'])

    def test_clover_creation_different_person_answer_marks_the_clover_pair(self):
        a = self.card('Sam Lee'); self.link(a, 'CLV-S1', name='Sam Lee')
        b = self.card('Sam Lee', 'sam.b@example.invalid'); self.link(b, 'CLV-S2', name='Sam Lee')
        with self.factory() as db:
            card = db.get(m.Employee, b)
            db.add(sync.RegistryCloverCreation(employee_id=b, merchant_id='WP', state='CLEAR',
                                               confirmed={'identity': profiles.identity_fingerprint(card), 'clover_ids': ['CLV-S1'], 'registry_ids': [a]}))
            db.commit()
        groups = self.groups()
        self.assertEqual(self.keys(groups, marked=True), sorted([f'cards:{a},{b}', 'clover:WP:CLV-S1,CLV-S2']))

    def test_dismissed_card_with_present_clover_link_is_found(self):
        old = self.card('Tom Hart', active=False); self.link(old, 'CLV-T1', name='Tom Hart')
        new = self.card('Tom Hart', active=False)
        [group] = self.groups()
        self.assertEqual(group['key'], f'cards:{old},{new}')
        self.assertEqual([x['dismissed'] for x in group['members']], [True, True])
        self.assertEqual(group['members'][0]['clover'], [{'site': 'Winter Park', 'clover_id': 'CLV-T1'}])

    def test_all_dismissed_and_gone_from_clover_is_not_listed(self):
        a = self.card('Gone Person', active=False); self.link(a, 'CLV-X', state='MISSING_REVIEW')
        self.card('Gone Person', active=False)
        self.assertEqual(self.groups(), [])

    def test_merged_cards_and_other_merchants_are_not_duplicates(self):
        a = self.card('Ana Diaz'); b = self.card('Ana Diaz')
        with self.factory() as db:
            db.add(m.EmployeeIdentityAlias(employee_id=b, canonical_employee_id=a)); db.commit()
        self.link(a, 'CLV-AD-WP', name='Ana Diaz'); self.link(a, 'CLV-AD-MD', loc=self.md, name='Ana Diaz')
        self.assertEqual(self.groups(), [])

    def test_one_card_with_two_clover_employees_and_card_name_fallback(self):
        a = self.card('Leo Park'); self.link(a, 'CLV-L1', name='Leo Park'); self.link(a, 'CLV-L2')
        [group] = self.groups()
        self.assertEqual((group['kind'], group['key'], group['marked_different']), ('clover', 'clover:WP:CLV-L1,CLV-L2', False))
        self.assertEqual(watch.count_people([group]), 1)

    def test_shift_evidence_is_read_from_the_database(self):
        a = self.card('Kim Ng'); b = self.card('Kim Ng')
        with self.factory() as db:
            db.add_all([m.Shift(employee_id=a, clock_in=datetime(2026, 12, 19, 21, tzinfo=timezone.utc)),
                        m.Shift(employee_id=a, clock_in=datetime(2026, 12, 20, 21, tzinfo=timezone.utc))]); db.commit()
        [group] = self.groups()
        self.assertEqual([(x['shifts'], x['last_shift']) for x in group['members']], [(2, '2026-12-20'), (0, '')])

    def test_check_never_changes_cards_or_links(self):
        self.incident()
        def snapshot():
            with self.factory() as db:
                return (db.scalar(select(func.count(m.Employee.id))), db.scalar(select(func.count(m.EmployeeCloverLink.id))),
                        db.scalar(select(func.count(m.EmployeeIdentityAlias.employee_id))), db.scalar(select(func.count(m.EmployeeDirectoryEvent.id))))
        before = snapshot()
        with self.factory() as db:
            watch.run_check(db, ts(21, 8))
        self.assertEqual(snapshot(), before)

    # -- once a day, shared by every worker -------------------------------------------------------------------------
    def test_daily_turn_once_per_day_after_seven(self):
        self.incident(); sender = Sender()
        self.assertEqual(watch.look(self.factory, now_ts=ts(21, 6, 59), sender=sender), 'early')
        self.assertEqual(watch.look(self.factory, now_ts=ts(21, 7, 1), sender=sender), 'ran')
        self.assertEqual(watch.look(self.factory, now_ts=ts(21, 7, 2), sender=sender), 'taken')
        self.assertEqual(watch.look(self.factory, now_ts=ts(21, 23), sender=sender), 'taken')
        self.assertEqual(watch.look(self.factory, now_ts=ts(22, 7, 5), sender=sender), 'ran')

    def test_two_workers_claim_the_same_day_one_wins(self):
        engine = create_configured_engine(self.engine.url.render_as_string(hide_password=False)); self.addCleanup(engine.dispose)
        other = create_session_factory(engine)
        with self.factory() as a, other() as b:
            self.assertEqual([watch.claim_day(a, '2026-12-21', 1.0), watch.claim_day(b, '2026-12-21', 2.0)], [True, False])
            self.assertTrue(watch.claim_day(b, '2026-12-22', 3.0))

    def test_maybe_start_runs_in_a_thread_and_paces_itself(self):
        self.incident(); sender = Sender()
        started = []
        class Now:
            def __init__(self, target, name, daemon): self.target = target
            def start(self): started.append(1); self.target()
        with mock.patch.object(watch.threading, 'Thread', Now):
            self.assertFalse(watch.maybe_start(self.factory, now_ts=ts(21, 6), sender=sender))
            self.assertTrue(watch.maybe_start(self.factory, now_ts=ts(21, 7, 30), sender=sender))
            self.assertFalse(watch.maybe_start(self.factory, now_ts=ts(21, 9), sender=sender))   # done today, this worker
            self.assertTrue(watch.maybe_start(self.factory, now_ts=ts(22, 8), sender=sender))
        self.assertEqual(len(started), 2)
        with self.factory() as db:
            self.assertEqual(watch.latest(db)['unresolved'], 5)

    def test_missing_table_does_nothing(self):
        with self.engine.begin() as conn:
            watch.RegistryDuplicateWatch.__table__.drop(conn)
        watch.reset_for_tests()
        self.assertEqual(watch.look(self.factory, now_ts=ts(21, 8), sender=Sender()), 'missing')
        with self.factory() as db:
            self.assertIsNone(watch.latest(db))

    # -- the email --------------------------------------------------------------------------------------------------
    def test_email_once_a_day_to_active_owner_and_admins(self):
        a1, a2, *_ = self.incident(); sender = Sender()
        watch.look(self.factory, base='https://rfone.example.invalid', now_ts=ts(21, 7, 10), sender=sender)
        self.assertEqual(sorted(x[0] for x in sender.sent), ['admin@example.invalid', 'owner@example.invalid'])
        to, subject, body = sender.sent[0]
        self.assertEqual(subject, 'RF-One: 3 possible duplicate people')
        self.assertIn(f'https://rfone.example.invalid/admin/roles?tab=people&person=employee:{a1}', body)
        self.assertIn(f'https://rfone.example.invalid/admin/roles?tab=people&person=employee:{a2}', body)
        self.assertIn('Alexus Beyer: 2 Registry cards with the same name and email', body)
        self.assertIn('Clover ID CLV-A2', body)
        self.assertIn('https://rfone.example.invalid/admin/registry/duplicates', body)
        self.assertNotIn('\u2014', body)
        with self.factory() as db:
            self.assertEqual(watch.send_daily_email(db, watch.run_check(db, ts(21, 9)), '2026-12-21', sender=sender), None)
        watch.look(self.factory, now_ts=ts(21, 12), sender=sender)
        self.assertEqual(len(sender.sent), 2)
        with self.factory() as db:
            self.assertEqual(watch.latest(db)['email_result'], {'recipients': 2, 'sent': 2, 'failed': 0})

    def test_no_email_when_nothing_is_unresolved(self):
        self.card('Only One'); sender = Sender()
        self.assertEqual(watch.look(self.factory, now_ts=ts(21, 8), sender=sender), 'ran')
        self.assertEqual(sender.sent, [])
        with self.factory() as db:
            self.assertEqual((watch.latest(db)['unresolved'], watch.latest(db)['emailed_day']), (0, None))

    def test_failed_address_is_counted_and_the_others_still_get_it(self):
        self.incident(); sender = Sender(fail={'owner@example.invalid'})
        watch.look(self.factory, now_ts=ts(21, 8), sender=sender)
        self.assertEqual([x[0] for x in sender.sent], ['admin@example.invalid'])
        with self.factory() as db:
            self.assertEqual(watch.latest(db)['email_result'], {'recipients': 2, 'sent': 1, 'failed': 1})

    def test_italian_subject(self):
        with mock.patch.dict(os.environ, {'RFONE_UI_LANGUAGE': 'it'}):
            self.assertEqual(watch.subject(2), 'RF-One: 2 possibili persone doppie')
            self.assertEqual(watch.subject(1), 'RF-One: 1 possibile persona doppia')
        self.assertEqual(watch.subject(1), 'RF-One: 1 possible duplicate person')

    # -- flag -------------------------------------------------------------------------------------------------------
    def test_flag_off(self):
        self.incident(); sender = Sender()
        with mock.patch.dict(os.environ, {watch.ENV: '0'}):
            self.assertEqual(watch.look(self.factory, now_ts=ts(21, 8), sender=sender), 'off')
            self.assertFalse(watch.maybe_start(self.factory, now_ts=ts(21, 8), sender=sender))
        self.assertEqual(sender.sent, [])
        with mock.patch.dict(os.environ, {watch.ENV: '1'}):
            self.assertTrue(watch.enabled())


class DuplicateWatchHttpTest(unittest.TestCase):
    setUp = DuplicateWatchTest.setUp
    card, link, incident = DuplicateWatchTest.card, DuplicateWatchTest.link, DuplicateWatchTest.incident

    def app_as(self, account_id):
        self.actor = account_id
        app = Flask(__name__, template_folder=str(ROOT / 'RF-One Web/templates')); app.secret_key = 'test'; app.testing = True
        app.jinja_loader = ChoiceLoader([DictLoader({'base.html': '{% block content %}{% endblock %}',
                                                     '_nav_macros.html': '{% macro breadcrumb(items) %}{% endmacro %}'}), app.jinja_loader])
        app.jinja_env.globals['csrf_token'] = lambda: 'token'
        def load(db): return db.get(m.RFOneAccount, self.actor) if self.actor else None
        def admin_required(fn):
            @wraps(fn)
            def wrapper(*a, **kw):
                with self.factory() as db:
                    actor = load(db)
                    if not actor or not actor.is_admin: abort(403)
                return fn(*a, **kw)
            return wrapper
        def csrf():
            if request.form.get('csrf_token') != 'token': abort(400)
        app.add_url_rule('/', 'home', lambda: 'home')
        app.add_url_rule('/account/<int:account_id>', 'admin_account_access', lambda account_id: 'access')
        app.add_url_rule('/account/<int:account_id>/edit', 'admin_account_edit', lambda account_id: 'edit')
        register_role_profile_routes(app, SessionFactory=self.factory, require_admin=admin_required, load_current_account=load, require_csrf=csrf, domains=[])
        return app.test_client()

    def checked(self):
        with self.factory() as db:
            watch.run_check(db, ts(21, 8))

    def test_banner_and_list_for_admin(self):
        self.incident(); self.checked()
        client = self.app_as(self.admin_id)
        page = client.get('/admin/roles?tab=people').get_data(as_text=True)
        self.assertIn('id="duplicate-watch-banner"', page)
        self.assertIn('3 possible duplicate people found on 21 Dec 2026.', page)
        self.assertIn('href="/admin/registry/duplicates"', page)
        listing = client.get('/admin/registry/duplicates')
        self.assertEqual(listing.status_code, 200)
        text = listing.get_data(as_text=True)
        self.assertIn('Alexus Beyer', text); self.assertIn('CLV-I2', text); self.assertIn('Run check now', text)
        self.assertIn('/admin/roles?tab=people&amp;person=employee', text)

    def test_no_banner_when_nothing_unresolved_or_never_checked(self):
        client = self.app_as(self.admin_id)
        self.assertNotIn('duplicate-watch-banner', client.get('/admin/roles?tab=people').get_data(as_text=True))
        self.card('Solo'); self.checked()
        self.assertNotIn('duplicate-watch-banner', client.get('/admin/roles?tab=people').get_data(as_text=True))

    def test_non_admin_cannot_see_list_or_run(self):
        self.incident(); self.checked()
        client = self.app_as(self.staff)
        self.assertEqual(client.get('/admin/registry/duplicates').status_code, 403)
        self.assertEqual(client.post('/admin/registry/duplicates/run', data={'csrf_token': 'token'}).status_code, 403)
        self.assertEqual(client.get('/admin/roles?tab=people').status_code, 403)
        with self.factory() as db:
            from registry_duplicate_watch_routes import banner
            self.assertIsNone(banner(db, db.get(m.RFOneAccount, self.staff)))
            self.assertIsNotNone(banner(db, db.get(m.RFOneAccount, self.admin_id)))

    def test_run_now_needs_csrf_and_is_paced(self):
        self.incident()
        client = self.app_as(self.admin_id)
        self.assertEqual(client.post('/admin/registry/duplicates/run', data={}).status_code, 400)
        resp = client.post('/admin/registry/duplicates/run', data={'csrf_token': 'token'})
        self.assertEqual(resp.status_code, 302)
        with self.factory() as db:
            first = watch.latest(db)
        self.assertEqual(first['unresolved'], 5)
        with client.session_transaction() as s:
            s.pop('_flashes', None)
        self.card('Late Duplicate'); self.card('Late Duplicate')
        client.post('/admin/registry/duplicates/run', data={'csrf_token': 'token'})
        with client.session_transaction() as s:
            self.assertIn('less than a minute ago', str(s.get('_flashes')))
        with self.factory() as db:
            self.assertEqual(watch.latest(db)['unresolved'], 5)          # not run again within the minute
            db.execute(watch.update(watch.RegistryDuplicateWatch).values(run_now_at=0.0)); db.commit()
        client.post('/admin/registry/duplicates/run', data={'csrf_token': 'token'})
        with self.factory() as db:
            self.assertEqual(watch.latest(db)['unresolved'], 6)

    def test_flag_off_hides_banner_and_pages(self):
        self.incident(); self.checked()
        client = self.app_as(self.admin_id)
        with mock.patch.dict(os.environ, {watch.ENV: '0'}):
            self.assertNotIn('duplicate-watch-banner', client.get('/admin/roles?tab=people').get_data(as_text=True))
            self.assertEqual(client.get('/admin/registry/duplicates').status_code, 404)
            self.assertEqual(client.post('/admin/registry/duplicates/run', data={'csrf_token': 'token'}).status_code, 404)

    def test_web_request_starts_the_daily_check(self):
        self.incident()
        client = self.app_as(self.admin_id)
        client.application.config['RFONE_DUPLICATE_WATCH_IN_TESTS'] = True
        calls = []
        with mock.patch.object(watch, 'maybe_start', lambda factory, **kw: calls.append(kw['base'])):
            client.get('/admin/roles?tab=people')
        self.assertEqual(calls, ['http://localhost'])


@unittest.skipUnless(os.getenv('RFONE_TEST_PG_BIN'), 'Requires disposable PostgreSQL binaries')
class DuplicateWatchPostgresTest(DuplicateWatchTest):
    """The same cases on PostgreSQL, as in production, plus many workers taking the day at the same moment."""
    @classmethod
    def setUpClass(cls):
        import test_registry_add_person_postgres as pg
        pg.SimultaneousAddPersonPostgresTest.setUpClass.__func__(cls)
        cls.schema = pg._postgres_schema

    def setUp(self):
        from sqlalchemy import create_engine, text
        type(self).counter += 1
        name = f'dup_watch_{self.counter}'
        admin = create_engine(self.server + '/postgres', isolation_level='AUTOCOMMIT')
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE {name}'))
        admin.dispose()
        url = self.server + '/' + name
        real = create_configured_engine
        schema_engine = real(url); type(self).schema().create_all(schema_engine); schema_engine.dispose()
        with mock.patch(__name__ + '.create_configured_engine', lambda _url: real(url)), \
                mock.patch.object(m.Base.metadata, 'create_all', lambda *a, **k: None):
            DuplicateWatchTest.setUp(self)
        self.assertEqual(self.engine.dialect.name, 'postgresql')

    def test_many_workers_same_moment_one_run_one_email(self):
        from concurrent.futures import ThreadPoolExecutor
        self.incident(); sender = Sender()
        with ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(lambda _: watch.look(self.factory, now_ts=ts(21, 7, 30), sender=sender), range(8)))
        self.assertEqual(sorted(outcomes), ['ran'] + ['taken'] * 7)
        self.assertEqual(len(sender.sent), 2)


if __name__ == '__main__':
    unittest.main()
