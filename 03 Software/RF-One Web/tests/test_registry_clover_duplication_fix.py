"""REGISTRY_CLOVER_DUPLICATION_FIX_001 (Product Owner, 2026-12-18): no involuntary second Registry card and no
second Clover employee for the same person, on every Registry path (Add person, Edit person > Save, the
immediate sync, «Apply to Clover», retries).

Local only. A disposable PostgreSQL cluster (RFONE_TEST_PG_BIN, cluster in RFONE_TEST_PG_DIR) on a loopback port,
a new database per test, synthetic people, and an in-memory Clover mock built on the local JSON simulator that
counts every creation POST and can delay, lose answers, hide new employees (late visibility) and fail reads.
Never AWS, never Clover, never a shared or production database.

Concurrent cases use independent connections and real PostgreSQL transactions: several HTTP requests started
together through a barrier (threads), and for A14 several operating-system processes.
Set RFONE_TEST_EVIDENCE to a file path to write the concurrency evidence as JSON.
"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from sqlalchemy import func, select, update

import test_registry_add_person_postgres as pg
import test_registry_add_person_once as once
import test_registry_immediate_clover as immediate
from rfone_data_store import models as m, access_profiles as profiles, clover_role_sync as sync
from rfone_data_store import employee_directory as directory
from rfone_data_store.technical.connectors.clover import employee_writer as writer_module

fx = immediate.fx
EVIDENCE = []
_local = threading.local()


def tearDownModule():
    if os.getenv('RFONE_TEST_EVIDENCE'):
        Path(os.environ['RFONE_TEST_EVIDENCE']).write_text(json.dumps(EVIDENCE, indent=2), encoding='utf-8')


class MockClover:
    """The two test merchants, shared by every request, thread and retry of one test."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.posts = defaultdict(int)          # merchant -> creation POSTs received
        self.create_delay = 0.0                # Clover slow to answer a creation
        self.hide_new = False                  # created employees are not listed or found yet (late visibility)
        self.hidden = set()
        self.lost_answers = 0                  # the creation is applied, its answer never arrives (UNCERTAIN)
        self.crash_after_create = 0            # the worker dies right after Clover created the employee
        self.list_failures = 0                 # the employee list cannot be read completely (a page failed)
        self.find_failures = 0                 # the RF-One code lookup fails

    def writer(self, merchant_id):
        return MockWriter(self, merchant_id)

    def reveal(self):
        with self.lock:
            self.hidden.clear()
            self.hide_new = False


class MockWriter:
    mode = 'mock'

    def __init__(self, clover, merchant_id):
        self.clover, self.merchant_id = clover, merchant_id
        self.inner = writer_module.SimulatedCloverEmployeeWriter(merchant_id=merchant_id, path=clover.path)

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def create_employee(self, *, name, custom_id, role_id):
        c = self.clover
        with c.lock:
            c.posts[self.merchant_id] += 1
            lost, c.lost_answers = c.lost_answers > 0, max(c.lost_answers - 1, 0)
            crash, c.crash_after_create = c.crash_after_create > 0, max(c.crash_after_create - 1, 0)
        time.sleep(c.create_delay)
        result = self.inner.create_employee(name=name, custom_id=custom_id, role_id=role_id)
        if result.employee_id and c.hide_new:
            with c.lock:
                c.hidden.add(result.employee_id)
        if crash:
            raise RuntimeError('Simulated crash right after Clover created the employee')
        if lost and result.outcome == 'CREATED':
            return writer_module.WriteResult('UNCERTAIN', message='Clover did not answer in time.')
        return result

    def list_employees(self):
        c = self.clover
        with c.lock:
            if c.list_failures:
                c.list_failures -= 1
                return None
            hidden = set(c.hidden)
        return [e for e in self.inner.list_employees() if e['id'] not in hidden]

    def find_by_custom_id(self, custom_id):
        c = self.clover
        with c.lock:
            if c.find_failures:
                c.find_failures -= 1
                return writer_module.FindResult(ok=False, error='HTTP 503')
            hidden = set(c.hidden)
        found = self.inner.find_by_custom_id(custom_id)
        return writer_module.FindResult(ok=True, employee_ids=[i for i in found.employee_ids if i not in hidden])


@unittest.skipUnless(os.getenv('RFONE_TEST_PG_BIN'), 'Requires disposable PostgreSQL binaries')
class RegistryCloverDuplicationFixTest(unittest.TestCase):
    setUpClass = classmethod(pg.SimultaneousAddPersonPostgresTest.setUpClass.__func__)
    tearDown = once.AddPersonOnceTest.tearDown
    prepare = immediate.RegistryImmediateCloverTest.prepare
    data = immediate.RegistryImmediateCloverTest.data
    employees = immediate.RegistryImmediateCloverTest.employees
    links = immediate.RegistryImmediateCloverTest.links
    inject = immediate.RegistryImmediateCloverTest.inject
    roles_on_clover = immediate.RegistryImmediateCloverTest.roles_on_clover
    create = once.AddPersonOnceTest.create
    cards = once.AddPersonOnceTest.cards
    page_data = once.AddPersonOnceTest.page_data

    # The account of each request: a thread may act as another manager (A05) or as a non-administrator (E07).
    @property
    def actor(self):
        return getattr(_local, 'actor', None) or self._actor

    @actor.setter
    def actor(self, value):
        self._actor = value

    def setUp(self):
        pg.SimultaneousAddPersonPostgresTest.setUp(self)
        self.prepare()
        self.clover = MockClover(self.clover_file)
        get_writer = patch.object(writer_module, 'get_writer', self.clover.writer)
        get_writer.start()
        self.addCleanup(get_writer.stop)
        self.addCleanup(lambda: setattr(_local, 'actor', None))

    # -- helpers -----------------------------------------------------------------------------------------------
    def merchant(self, site):
        return self.sites[site]['merchant']

    def posts(self, site):
        return self.clover.posts[self.merchant(site)]

    def save(self, card, jobs, *, name, client=None, **contacts):
        payload = [{'company_id': self.sites[s]['company_id'], 'role_id': self.roles[r]} for s, r in jobs]
        return (client or self.client).post('/admin/roles', data={
            'csrf_token': 'token', 'tab': 'people', 'action': 'person_save', 'person': f'employee:{card}', 'name': name,
            'company_ids': sorted({str(p['company_id']) for p in payload}), 'person_roles': json.dumps(payload), **contacts})

    def apply(self, site, client=None):
        return (client or self.client).post('/admin/roles/clover-sync', data={
            'csrf_token': 'token', 'site': str(self.sites[site]['restaurant_id'])})

    def review_action(self, action, creation_id, client=None, digest=None):
        with self.factory() as db:
            row = db.get(sync.RegistryCloverCreation, creation_id)
            digest = digest if digest is not None else sync.matches_digest(row.matches)
        return (client or self.client).post('/admin/roles', data={
            'csrf_token': 'token', 'tab': 'people', 'action': action, 'creation_id': str(creation_id),
            'matches_digest': digest, 'return_to': 'clover-review'})

    def flashes(self, client=None):
        with (client or self.client).session_transaction() as session:
            return list(session.get('_flashes', []))

    def messages(self, client=None):
        return ' | '.join(message for _, message in self.flashes(client))

    def clear_flashes(self, client=None):
        with (client or self.client).session_transaction() as session:
            session.pop('_flashes', None)

    def card(self, name):
        with self.factory() as db:
            return db.scalar(select(m.Employee.id).where(m.Employee.display_name == name))

    def accounts(self, cards):
        with self.factory() as db:
            return db.scalar(select(func.count()).select_from(m.EmployeeContextLink).where(m.EmployeeContextLink.employee_id.in_(cards)))

    def creation(self, card, site):
        with self.factory() as db:
            return db.scalar(select(sync.RegistryCloverCreation).where(sync.RegistryCloverCreation.employee_id == card,
                sync.RegistryCloverCreation.merchant_id == self.merchant(site)))

    def events(self, action, card=None):
        with self.factory() as db:
            query = select(m.EmployeeDirectoryEvent).where(m.EmployeeDirectoryEvent.action == action)
            if card is not None:
                query = query.where(m.EmployeeDirectoryEvent.employee_id == card)
            return list(db.scalars(query.order_by(m.EmployeeDirectoryEvent.id)))

    def all_links(self, site):
        with self.factory() as db:
            return {l.external_employee_id: l.employee_id for l in db.scalars(select(m.EmployeeCloverLink).where(
                m.EmployeeCloverLink.merchant_id == self.merchant(site)))}

    def seed_card(self, name, jobs=(), *, email=None, phone=None, active=None):
        """A Registry card written directly (no Clover sync), as cards made before this fix may be."""
        with self.factory() as db:
            card = directory.create_person(db, display_name=name, account_id=self.admin)
            profiles.save_person_profile(db, f'employee:{card.id}', name=name, actor=self.admin, email=email, phone=phone,
                company_ids=sorted({self.sites[s]['company_id'] for s, _ in jobs}),
                assignments=[{'company_id': self.sites[s]['company_id'], 'role_id': self.roles[r]} for s, r in jobs])
            if active is False:
                card.active = False
            db.commit()
            return card.id

    def seed_clover(self, site, employee_id, name, *, email=None, custom_id=None, role='Server', card=None, link_state='PRESENT'):
        data = self.data()
        merchant = data['merchants'][self.merchant(site)]
        ids = {r['name']: r['id'] for r in merchant['roles']}
        merchant['employees'][employee_id] = {'name': name, 'email': email, 'customId': custom_id, 'roles': [ids[role]]}
        Path(self.clover_file).write_text(json.dumps(data))
        if card is not None:
            with self.factory() as db:
                db.add(m.EmployeeCloverLink(employee_id=card, location_id=self.sites[site]['location_id'], merchant_id=self.merchant(site),
                                            external_employee_id=employee_id, snapshot={'id': employee_id, 'name': name}, state=link_state))
                db.commit()

    def together(self, *calls):
        """Start every call at the same instant on its own thread (own connection); deadlock-free or it times out."""
        barrier = threading.Barrier(len(calls))

        def run(call):
            barrier.wait(timeout=30)
            started = time.monotonic()
            result = call()
            return result, round(time.monotonic() - started, 3)

        with ThreadPoolExecutor(len(calls)) as pool:
            futures = [pool.submit(run, call) for call in calls]
            return [future.result(timeout=180) for future in futures]

    @contextmanager
    def slow_card_creation(self, seconds=1.0):
        """Registry takes a while to write the card: overlapping requests reach the checks during that time."""
        original = directory.create_person

        def slow(db, **kw):
            time.sleep(seconds)
            return original(db, **kw)

        with patch.object(directory, 'create_person', slow):
            yield

    def evidence(self, test, **facts):
        EVIDENCE.append(dict(test=test, **facts))

    def concurrent_add(self, test, names_tokens, *, jobs=(('WP', 'Server'),), contacts=None, hold=1.0, actors=None):
        clients = [self.app.test_client() for _ in names_tokens]

        def call(i):
            name, token = names_tokens[i]

            def run():
                if actors:
                    _local.actor = actors[i]
                try:
                    extra = dict((contacts or [{}] * len(names_tokens))[i])
                    if token is not None:
                        extra['token'] = token
                        return self.create(list(jobs), name=name, client=clients[i], **extra)
                    payload = [{'company_id': self.sites[s]['company_id'], 'role_id': self.roles[r]} for s, r in jobs]
                    return clients[i].post('/admin/roles', data={
                        'csrf_token': 'token', 'tab': 'people', 'action': 'person_create', 'person': '', 'name': name,
                        'company_ids': sorted({str(p['company_id']) for p in payload}), 'person_roles': json.dumps(payload), **extra})
                finally:
                    _local.actor = None
            return run

        with self.slow_card_creation(hold):
            results = self.together(*(call(i) for i in range(len(names_tokens))))
        statuses = [response.status_code for response, _ in results]
        return results, statuses, clients

    def record_concurrency(self, test, requests, tokens, cards, sites=('WP',), **extra):
        self.evidence(test, requests=requests, distinct_tokens=len({t for t in tokens if t}), tokens_missing=sum(1 for t in tokens if not t),
                      registry_cards=len(cards), accounts=self.accounts(cards),
                      clover_employees={s: len(self.employees(s)) for s in sites}, create_posts={s: self.posts(s) for s in sites},
                      links={s: len(self.all_links(s)) for s in sites}, **extra)

    # =========================================================================================================
    # A - Registry Add person
    # =========================================================================================================
    # A01 double click (real browser): test_registry_add_person_browser.test_double_click_and_enter_send_one_request_while_saving
    # A02 same token again: test_registry_add_person_once/_postgres.test_same_submission_twice_creates_once,
    #     test_registry_add_person_postgres.test_simultaneous_submissions_at_the_same_instant (4 at once, same token)
    def test_duplicate_contact_cannot_be_overridden(self):
        jobs = [('MD', 'Server')]
        contact = dict(email='sample@example.invalid', phone='4075550123')
        self.assertEqual(self.create(jobs, name='Sample Person', token='first', **contact).status_code, 302)
        for key, data in [('email', {'email':'SAMPLE@example.invalid'}), ('phone', {'phone':'+1 (407) 555-0123'})]:
            resp = self.create(jobs, name=' PERSON sample ', token=key, duplicate_decision='different', **data)
            self.assertEqual(resp.status_code, 422)
            self.assertTrue(json.loads(self.page_data(resp)['reopen']['duplicate_matches'][0])[0]['blocked'])
        self.assertEqual(self.posts('MD'), 1)
        self.assertEqual(len(self.cards('Sample Person')), 1)

    def test_concurrent_edit_receipt(self):
        card = self.seed_card('Test Editor', [('MD', 'Server')])
        clients = [self.app.test_client(), self.app.test_client()]
        results = self.together(*(lambda c=c: self.save(card, [('WP','Server')], name='Test Editor',
                                                       client=c, edit_token='same-edit') for c in clients))
        self.assertEqual([r.status_code for r, _ in results], [302,302])
        self.assertEqual(self.posts('WP'), 1)
        with self.factory() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(profiles.ProfileEvent).where(
                profiles.ProfileEvent.action=='PERSON_PROFILE_SAVE')), 2)  # seed + one edit

    def test_existing_clover_hidden_same_email(self):
        jobs = [('WP', 'Server')]
        old = self.seed_card('Test One', jobs, email='one@example.invalid', active=False)
        self.seed_clover('WP', 'CLOVER-OLD', 'Legacy', card=old)
        self.clover.hidden.add('CLOVER-OLD')
        card = self.seed_card('Test One', jobs, email='one@example.invalid')
        self.assertEqual(self.save(card, jobs, name='Test One', email='one@example.invalid').status_code, 302)
        row = self.creation(card, 'WP')
        self.assertEqual(row.state, sync.C_REVIEW)
        self.assertEqual(self.review_action('clover_namesake', row.id).status_code, 422)
        self.assertEqual(self.posts('WP'), 0)

    def test_A02_same_token_while_the_first_waits_on_the_identity_lock(self):
        results, statuses, clients = self.concurrent_add('A02', [('Elena Neri', 'same-token'), ('Elena Neri', 'same-token')])
        self.assertEqual(statuses, [302, 302])
        cards = self.cards('Elena Neri')
        self.assertEqual(len(cards), 1)
        self.assertEqual(self.posts('WP'), 1)
        self.assertTrue(any('already saved by this submission' in self.messages(c) for c in clients))
        self.record_concurrency('A02', 2, ['same-token', 'same-token'], cards, statuses=statuses)

    def test_A03_two_simultaneous_requests_different_tokens(self):
        results, statuses, clients = self.concurrent_add('A03', [('Laura Bianchi', 't-1'), ('Laura Bianchi', 't-2')])
        cards = self.cards('Laura Bianchi')
        self.record_concurrency('A03', 2, ['t-1', 't-2'], cards, statuses=statuses)
        self.assertEqual(sorted(statuses), [302, 422])
        self.assertEqual(len(cards), 1)
        self.assertEqual(self.accounts(cards), 1)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)
        asked = [r for r, _ in results if r.status_code == 422][0]
        data = self.page_data(asked)
        self.assertIn('Possible duplicate', data['error'])
        self.assertEqual([m_['id'] for m_ in json.loads(data['reopen']['duplicate_matches'][0])], cards)

    def test_A04_four_simultaneous_requests_different_tokens(self):
        tokens = ['t-1', 't-2', 't-3', 't-4']
        results, statuses, _ = self.concurrent_add('A04', [('Giorgio Rossi', t) for t in tokens])
        cards = self.cards('Giorgio Rossi')
        self.record_concurrency('A04', 4, tokens, cards, statuses=statuses)
        self.assertEqual(sorted(statuses), [302, 422, 422, 422])
        self.assertEqual(len(cards), 1)
        self.assertEqual(self.accounts(cards), 1)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)

    def test_A05_two_managers_at_the_same_time(self):
        with self.factory() as db:
            second = m.RFOneAccount(username='manager2', display_name='Manager Two', password_hash='!', status='ACTIVE',
                                    is_owner=False, is_admin=True, session_version=1)
            db.add(second); db.commit(); second = second.id
        results, statuses, _ = self.concurrent_add('A05', [('Dana White', 'pc-1'), ('Dana White', 'pc-2')], actors=[self.admin, second])
        cards = self.cards('Dana White')
        self.record_concurrency('A05', 2, ['pc-1', 'pc-2'], cards, statuses=statuses, managers=[self.admin, second])
        self.assertEqual(sorted(statuses), [302, 422])
        self.assertEqual(len(cards), 1)
        self.assertEqual(self.posts('WP'), 1)
        [created] = self.events('RF1_CREATE', cards[0])
        self.assertIn(created.account_id, (self.admin, second))

    def test_A06_name_and_surname_inverted(self):
        results, statuses, _ = self.concurrent_add('A06', [('Laura Bianchi', 'a'), ('Bianchi Laura', 'b')])
        cards = self.cards('Laura Bianchi') + self.cards('Bianchi Laura')
        self.record_concurrency('A06', 2, ['a', 'b'], cards, statuses=statuses)
        self.assertEqual(sorted(statuses), [302, 422])
        self.assertEqual(len(cards), 1)
        self.assertEqual(self.posts('WP'), 1)

    def test_A07_case_and_spaces(self):
        results, statuses, _ = self.concurrent_add('A07', [('Laura Bianchi', 'a'), ('  laura   BIANCHI ', 'b')])
        with self.factory() as db:
            cards = [c.id for c in db.scalars(select(m.Employee).where(func.lower(m.Employee.display_name) == 'laura bianchi'))]
        self.record_concurrency('A07', 2, ['a', 'b'], cards, statuses=statuses)
        self.assertEqual(sorted(statuses), [302, 422])
        self.assertEqual(len(cards), 1)
        self.assertEqual(self.posts('WP'), 1)

    def test_A08_same_email_different_name(self):
        results, statuses, _ = self.concurrent_add('A08', [('Laura Bianchi', 'a'), ('L. Bianchi-Verdi', 'b')],
                                                   contacts=[{'email': 'laura@example.invalid'}, {'email': ' LAURA@example.invalid'}])
        cards = self.cards('Laura Bianchi') + self.cards('L. Bianchi-Verdi')
        self.record_concurrency('A08', 2, ['a', 'b'], cards, statuses=statuses)
        self.assertEqual(sorted(statuses), [302, 422])
        self.assertEqual(len(cards), 1)
        self.assertEqual(self.posts('WP'), 1)
        asked = [r for r, _ in results if r.status_code == 422][0]
        [match] = json.loads(self.page_data(asked)['reopen']['duplicate_matches'][0])
        self.assertIn('email', match['matched'])

    def test_A09_same_phone_different_formats(self):
        results, statuses, _ = self.concurrent_add('A09', [('Laura Bianchi', 'a'), ('Laura B.', 'b')],
                                                   contacts=[{'phone': '(407) 555-0199'}, {'phone': '+1 407.555.0199'}])
        cards = self.cards('Laura Bianchi') + self.cards('Laura B.')
        self.record_concurrency('A09', 2, ['a', 'b'], cards, statuses=statuses)
        self.assertEqual(sorted(statuses), [302, 422])
        self.assertEqual(len(cards), 1)
        asked = [r for r, _ in results if r.status_code == 422][0]
        [match] = json.loads(self.page_data(asked)['reopen']['duplicate_matches'][0])
        self.assertIn('phone', match['matched'])

    def test_A10_real_namesake_confirmed_explicitly(self):
        self.assertEqual(self.create([('WP', 'Server')], name='Sam Lee', token='first').status_code, 302)
        [first] = self.cards('Sam Lee')
        self.assertEqual(self.create([('WP', 'Server')], name='Sam Lee', token='second').status_code, 422)
        self.assertEqual(self.create([('WP', 'Server')], name='Sam Lee', token='second', duplicate_decision='different').status_code, 302)
        cards = self.cards('Sam Lee')
        second = [c for c in cards if c != first][0]
        self.assertEqual(len(cards), 2)
        # Clover: the existing «Sam Lee» belongs to the card the manager examined, so the new one is created.
        self.assertEqual(self.posts('WP'), 2)
        self.assertEqual(set(self.links(second)), {self.merchant('WP')})
        [answer] = self.events('REGISTRY_DUPLICATE_IDENTITY', second)
        self.assertEqual(answer.details['registry_ids'], [first])
        self.assertEqual(len(self.events('REGISTRY_DUPLICATE_CONFIRMED', second)), 1)
        self.assertEqual(len(self.events('REGISTRY_CLOVER_NAMESAKE_USED', second)), 1)

    def test_A11_two_different_people_at_the_same_time(self):
        results, statuses, _ = self.concurrent_add('A11', [('Anna Verdi', 'a'), ('Marco Neri', 'b')])
        cards = self.cards('Anna Verdi') + self.cards('Marco Neri')
        self.record_concurrency('A11', 2, ['a', 'b'], cards, statuses=statuses)
        self.assertEqual(statuses, [302, 302])
        self.assertEqual(len(cards), 2)
        self.assertEqual(self.posts('WP'), 2)
        self.assertEqual(len(self.employees('WP')), 2)

    def test_A12_requests_without_create_token(self):
        results, statuses, _ = self.concurrent_add('A12', [('Paola Gallo', None), ('Paola Gallo', None)])
        cards = self.cards('Paola Gallo')
        self.record_concurrency('A12', 2, [None, None], cards, statuses=statuses)
        self.assertEqual(sorted(statuses), [302, 422])
        self.assertEqual(len(cards), 1)
        self.assertEqual(self.posts('WP'), 1)

    def test_A13_invalid_create_token(self):
        for token in ('x' * 65, 'bad\x01token'):
            response = self.create([('WP', 'Server')], name='Rosa Blu', token=token)
            self.assertEqual(response.status_code, 422, token)
            data = self.page_data(response)
            self.assertIn('Invalid form', data['error'])
            self.assertEqual(data['reopen']['action'], ['person_create'])      # the modal stays open with its data
        self.assertEqual(self.cards('Rosa Blu'), [])
        self.assertEqual(self.posts('WP'), 0)

    def test_A14_independent_processes(self):
        worker = Path(__file__).with_name('registry_identity_worker.py')
        software = Path(__file__).resolve().parents[2]
        env = dict(os.environ, RFONE_TEST_WORKER_URL=self.engine.url.render_as_string(hide_password=False),
                   PYTHONPATH=os.pathsep.join([str(software / 'RF-One Data Store'), str(software / 'RF-One Web'), str(Path(__file__).resolve().parent)]))
        start_at = time.time() + 12
        tokens = ['proc-1', 'proc-2', 'proc-3']
        procs = [subprocess.Popen([sys.executable, str(worker), 'Tina Moro', str(self.sites['WP']['company_id']),
                                   str(self.roles['Server']), str(self.admin), token, str(start_at), '1.0'],
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for token in tokens]
        outs = []
        for proc in procs:
            stdout, stderr = proc.communicate(timeout=180)
            self.assertEqual(proc.returncode, 0, stderr[-2000:])
            outs.append(json.loads(stdout.strip().splitlines()[-1]))
        cards = self.cards('Tina Moro')
        self.record_concurrency('A14', 3, tokens, cards, outcomes=[o['outcome'] for o in outs], pids=sorted({o['pid'] for o in outs}),
                                seconds=[o['seconds'] for o in outs])
        self.assertEqual(len({o['pid'] for o in outs}), 3)
        self.assertEqual(sorted(o['outcome'] for o in outs), ['asked', 'asked', 'created'], outs)
        self.assertEqual(len(cards), 1)
        self.assertEqual(self.accounts(cards), 1)

    def test_A15_first_transaction_fails_while_the_second_waits(self):
        entered, calls = threading.Event(), []
        original = directory.create_person

        def flaky(db, **kw):
            calls.append(1)
            if len(calls) == 1:
                entered.set()
                time.sleep(1.0)
                raise ValueError('Simulated failure while saving the first card.')
            return original(db, **kw)

        clients = [self.app.test_client(), self.app.test_client()]
        with patch.object(directory, 'create_person', flaky), ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.create, [('WP', 'Server')], name='Ugo Rame', token='a', client=clients[0])
            self.assertTrue(entered.wait(30))
            started = time.monotonic()
            second = pool.submit(self.create, [('WP', 'Server')], name='Ugo Rame', token='b', client=clients[1])
            a, b = first.result(60), second.result(60)
            waited = round(time.monotonic() - started, 3)
        cards = self.cards('Ugo Rame')
        self.record_concurrency('A15', 2, ['a', 'b'], cards, statuses=[a.status_code, b.status_code], second_request_seconds=waited)
        self.assertEqual(a.status_code, 422)
        self.assertIn('Simulated failure', self.page_data(a)['error'])
        self.assertEqual(b.status_code, 302)
        self.assertEqual(len(cards), 1)
        self.assertEqual(self.posts('WP'), 1)

    # =========================================================================================================
    # B - Registry and Clover
    # =========================================================================================================
    def wait_for(self, condition, timeout=30):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            if condition():
                return True
            time.sleep(0.05)
        return False

    def test_B01_add_person_and_apply_to_clover_at_the_same_time(self):
        self.clover.create_delay = 1.5
        clients = [self.app.test_client(), self.app.test_client()]
        with ThreadPoolExecutor(2) as pool:
            add = pool.submit(self.create, [('WP', 'Server')], name='Bea Costa', token='b01', client=clients[0])
            self.assertTrue(self.wait_for(lambda: self.cards('Bea Costa') and self.creation(self.cards('Bea Costa')[0], 'WP') is not None
                                          and self.creation(self.cards('Bea Costa')[0], 'WP').state == sync.C_WORKING))
            apply = pool.submit(self.apply, 'WP', clients[1])
            self.assertEqual(add.result(60).status_code, 302)
            self.assertEqual(apply.result(60).status_code, 200)
        cards = self.cards('Bea Costa')
        self.record_concurrency('B01', 2, ['b01'], cards)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)
        self.assertEqual(len(self.links(cards[0])), 1)

    def test_B02_edit_save_and_apply_at_the_same_time(self):
        card = self.seed_card('Ciro Esposito', [('MD', 'Server')])
        self.clover.create_delay = 1.5
        clients = [self.app.test_client(), self.app.test_client()]
        results = self.together(lambda: self.save(card, [('MD', 'Server'), ('WP', 'Host')], name='Ciro Esposito', client=clients[0]),
                                lambda: (time.sleep(0.5), self.apply('WP', clients[1]))[1])
        self.assertEqual([r.status_code for r, _ in results], [302, 200])
        self.record_concurrency('B02', 2, [], [card], sites=('WP', 'MD'))
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)
        self.assertEqual(self.links(card)[self.merchant('WP')], next(iter(self.employees('WP'))))

    def test_B03_two_apply_to_clover_at_the_same_time(self):
        card = self.seed_card('Dino Ferri', [('WP', 'Server')])
        self.clover.create_delay = 1.5
        clients = [self.app.test_client(), self.app.test_client()]
        results = self.together(lambda: self.apply('WP', clients[0]), lambda: self.apply('WP', clients[1]))
        self.assertEqual([r.status_code for r, _ in results], [200, 200])
        self.record_concurrency('B03', 2, [], [card])
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)
        self.assertEqual(len(self.links(card)), 1)

    def test_B04_two_saves_of_the_same_card_at_the_same_time(self):
        card = self.seed_card('Eva Galli', [('MD', 'Server')])
        self.clover.create_delay = 1.0
        clients = [self.app.test_client(), self.app.test_client()]
        results = self.together(*(lambda c=c: self.save(card, [('WP', 'Server')], name='Eva Galli', client=c) for c in clients))
        self.assertEqual([r.status_code for r, _ in results], [302, 302])
        self.record_concurrency('B04', 2, [], [card], sites=('WP', 'MD'))
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)
        self.assertEqual(self.posts('MD'), 0)

    def test_B05_simultaneous_retries_of_the_same_employee(self):
        self.clover.lost_answers, self.clover.hide_new = 1, True
        self.assertEqual(self.create([('WP', 'Server')], name='Fabio Gatti', token='b05').status_code, 302)
        [card] = self.cards('Fabio Gatti')
        self.assertEqual(self.creation(card, 'WP').state, sync.C_UNCERTAIN)
        clients = [self.app.test_client() for _ in range(3)]
        results = self.together(*(lambda c=c: self.save(card, [('WP', 'Server')], name='Fabio Gatti', client=c) for c in clients))
        self.assertEqual([r.status_code for r, _ in results], [302] * 3)
        self.record_concurrency('B05', 3, [], [card])
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)
        self.assertTrue(all('to verify' in self.messages(c) for c in clients))
        self.assertNotIn('Clover up to date', ' '.join(self.messages(c) for c in clients))

    def test_B06_employee_already_on_clover_with_its_rf1_code(self):
        card = self.seed_card('Gaia Lodi', [('MD', 'Server')])
        self.seed_clover('WP', 'EXISTING-RF1', 'Gaia Lodi', custom_id=f'RF1-{card}', role='Host')
        self.assertEqual(self.save(card, [('MD', 'Server'), ('WP', 'Server')], name='Gaia Lodi').status_code, 302)
        self.assertEqual(self.posts('WP'), 0)
        self.assertEqual(self.links(card)[self.merchant('WP')], 'EXISTING-RF1')
        self.assertEqual(self.roles_on_clover('WP', 'EXISTING-RF1'), ['Server'])

    def test_B07_local_link_missing_for_an_existing_clover_employee(self):
        self.assertEqual(self.create([('WP', 'Server')], name='Ivo Mele', token='b07').status_code, 302)
        [card] = self.cards('Ivo Mele')
        clover_id = self.links(card)[self.merchant('WP')]
        with self.factory() as db:                                  # the local link is lost
            db.delete(db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.external_employee_id == clover_id)))
            db.commit()
        self.clover.hide_new = True
        self.clover.hidden.add(clover_id)                           # and Clover does not list it right now
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Ivo Mele').status_code, 302)
        self.assertEqual(self.posts('WP'), 1)                       # never a second one
        self.assertEqual(self.links(card)[self.merchant('WP')], clover_id)

    def test_B08_same_person_in_both_sites(self):
        self.assertEqual(self.create([('WP', 'Server'), ('MD', 'Host')], name='Lia Noce', token='b08').status_code, 302)
        [card] = self.cards('Lia Noce')
        self.assertEqual((self.posts('WP'), self.posts('MD')), (1, 1))
        self.assertEqual(set(self.links(card)), {self.merchant('WP'), self.merchant('MD')})
        self.assertEqual(self.save(card, [('WP', 'Server'), ('MD', 'Host')], name='Lia Noce').status_code, 302)
        self.assertEqual((self.posts('WP'), self.posts('MD')), (1, 1))

    def test_B09_rename_a_person_already_on_clover(self):
        self.assertEqual(self.create([('WP', 'Server')], name='Mia Orlo', token='b09').status_code, 302)
        [card] = self.cards('Mia Orlo')
        clover_id = self.links(card)[self.merchant('WP')]
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Mia Orlando').status_code, 302)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(self.links(card)[self.merchant('WP')], clover_id)
        self.assertEqual(self.employees('WP')[clover_id]['name'], 'Mia Orlando')

    def test_B10_person_already_in_the_other_site(self):
        self.assertEqual(self.create([('WP', 'Server')], name='Nora Pace', token='b10-a').status_code, 302)
        [card] = self.cards('Nora Pace')
        response = self.create([('MD', 'Server')], name='Nora Pace', token='b10-b')
        self.assertEqual(response.status_code, 422)
        [match] = json.loads(self.page_data(response)['reopen']['duplicate_matches'][0])
        self.assertEqual(match['key'], f'employee:{card}')
        # Open existing person, then add the site there: still one card, one Clover employee per site.
        self.assertEqual(self.save(card, [('WP', 'Server'), ('MD', 'Server')], name='Nora Pace').status_code, 302)
        self.assertEqual(self.cards('Nora Pace'), [card])
        self.assertEqual((self.posts('WP'), self.posts('MD')), (1, 1))

    # =========================================================================================================
    # C - Errors and recovery
    # =========================================================================================================
    def test_C01_timeout_before_the_creation(self):
        self.inject('WP', 'create', 'timeout_before')
        self.assertEqual(self.create([('WP', 'Server')], name='Olga Riva', token='c01').status_code, 302)
        [card] = self.cards('Olga Riva')
        self.assertIn('did not answer in time', self.messages())
        self.assertEqual(self.creation(card, 'WP').state, sync.C_UNCERTAIN)
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Olga Riva').status_code, 302)
        self.assertEqual(self.posts('WP'), 1)                       # no automatic creation while uncertain
        self.assertEqual(self.employees('WP'), {})
        row = self.creation(card, 'WP')
        self.assertEqual(self.review_action('clover_release', row.id).status_code, 302)   # checked on Clover: not there
        self.assertEqual(self.posts('WP'), 2)
        self.assertEqual(len(self.employees('WP')), 1)
        self.assertEqual(len(self.events('REGISTRY_CLOVER_RELEASED', card)), 1)
        self.assertEqual(self.creation(card, 'WP').state, sync.C_CREATED)

    def test_C02_timeout_after_a_successful_creation(self):
        self.inject('WP', 'create', 'timeout_after')
        self.assertEqual(self.create([('WP', 'Server')], name='Pia Sala', token='c02').status_code, 302)
        [card] = self.cards('Pia Sala')
        self.assertIn('did not answer in time', self.messages())
        self.assertEqual(self.links(card), {})
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Pia Sala').status_code, 302)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)
        self.assertEqual(set(self.links(card)), {self.merchant('WP')})

    def test_C03_created_with_the_answer_lost_and_not_visible_yet(self):
        self.clover.lost_answers, self.clover.hide_new = 1, True
        self.assertEqual(self.create([('WP', 'Server')], name='Rino Tosi', token='c03').status_code, 302)
        [card] = self.cards('Rino Tosi')
        for _ in range(2):
            self.assertEqual(self.save(card, [('WP', 'Server')], name='Rino Tosi').status_code, 302)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(self.creation(card, 'WP').state, sync.C_UNCERTAIN)
        self.clover.reveal()                                        # C12: Clover now shows it, reconcile
        row = self.creation(card, 'WP')
        self.assertEqual(self.review_action('clover_check', row.id).status_code, 302)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)
        self.assertEqual(set(self.links(card)), {self.merchant('WP')})
        self.assertEqual(self.creation(card, 'WP').state, sync.C_CREATED)
        self.assertEqual(self.client.get('/admin/roles?tab=people').get_data(as_text=True).count('data-clover-review='), 0)

    def test_C04_late_visibility_of_a_new_employee(self):
        self.clover.hide_new = True
        self.assertEqual(self.create([('WP', 'Server')], name='Sara Ulivi', token='c04').status_code, 302)
        [card] = self.cards('Sara Ulivi')
        self.assertIn('Clover up to date', self.messages())
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Sara Ulivi').status_code, 302)
        self.assertEqual(self.apply('WP').status_code, 200)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)

    def test_C05_crash_after_the_remote_creation(self):
        self.clover.crash_after_create, self.clover.hide_new = 1, True
        self.assertEqual(self.create([('WP', 'Server')], name='Teo Vanni', token='c05').status_code, 302)
        [card] = self.cards('Teo Vanni')
        self.assertIn('Clover synchronization incomplete', self.messages())
        self.assertEqual(self.creation(card, 'WP').state, sync.C_WORKING)
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Teo Vanni').status_code, 302)       # C10: in progress
        self.assertIn('already in progress', self.messages())
        with self.factory() as db:                                  # C11: the interrupted process never comes back
            db.execute(update(sync.RegistryCloverCreation).values(started_at=datetime.now(timezone.utc) - timedelta(minutes=10)))
            db.commit()
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Teo Vanni').status_code, 302)
        self.assertEqual(self.creation(card, 'WP').state, sync.C_UNCERTAIN)
        self.assertEqual(self.posts('WP'), 1)
        self.clover.reveal()
        self.assertEqual(self.apply('WP').status_code, 200)        # cards_without_clover -> reconcile, never create
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(len(self.employees('WP')), 1)
        self.assertEqual(set(self.links(card)), {self.merchant('WP')})

    def test_C06_local_commit_fails_after_the_creation(self):
        self.clover.hide_new = True
        original = sync.sync_saved_person

        def then_fail(*a, **kw):
            original(*a, **kw)
            raise RuntimeError('Simulated failure of the local commit')

        with patch.object(sync, 'sync_saved_person', then_fail):
            self.assertEqual(self.create([('WP', 'Server')], name='Ugo Zeni', token='c06').status_code, 302)
        [card] = self.cards('Ugo Zeni')
        self.assertEqual(self.links(card), {})                      # the link was rolled back
        row = self.creation(card, 'WP')
        self.assertEqual((row.state, bool(row.clover_employee_id)), (sync.C_CREATED, True))
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Ugo Zeni').status_code, 302)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(self.links(card)[self.merchant('WP')], row.clover_employee_id)

    def test_C07_clover_temporarily_unavailable(self):
        self.clover.list_failures = 1
        self.assertEqual(self.create([('WP', 'Server')], name='Vera Abate', token='c07').status_code, 302)
        [card] = self.cards('Vera Abate')
        self.assertIn('could not be read', self.messages())
        self.assertEqual(self.posts('WP'), 0)
        self.assertEqual(self.creation(card, 'WP').state, sync.C_CLEAR)
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Vera Abate').status_code, 302)
        self.assertEqual(self.posts('WP'), 1)

    def test_C08_several_employees_with_the_same_rf1_code(self):
        card = self.seed_card('Zeno Bassi', [('MD', 'Server')])
        for clover_id in ('DUP-1', 'DUP-2'):
            self.seed_clover('WP', clover_id, 'Zeno Bassi', custom_id=f'RF1-{card}')
        self.assertEqual(self.save(card, [('MD', 'Server'), ('WP', 'Server')], name='Zeno Bassi').status_code, 302)
        self.assertIn('more than one employee with the RF-One code', self.messages())
        self.assertEqual(self.posts('WP'), 0)
        self.assertNotIn(self.merchant('WP'), self.links(card))
        self.assertEqual(self.save(card, [('MD', 'Server'), ('WP', 'Server')], name='Zeno Bassi').status_code, 302)
        self.assertEqual(self.posts('WP'), 0)

    def test_C09_incomplete_read_or_interrupted_pages(self):
        self.clover.find_failures = 1
        self.assertEqual(self.create([('WP', 'Server')], name='Ada Conti', token='c09').status_code, 302)
        [card] = self.cards('Ada Conti')
        self.clover.list_failures = 1
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Ada Conti').status_code, 302)
        self.assertEqual(self.posts('WP'), 0)
        self.assertIn('a duplicate could not be excluded', self.messages())
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Ada Conti').status_code, 302)
        self.assertEqual(self.posts('WP'), 1)

    def test_C10_retry_while_working_or_uncertain(self):
        card = self.seed_card('Bruno Dalla', [('WP', 'Server')])
        with self.factory() as db:
            db.add(sync.RegistryCloverCreation(employee_id=card, merchant_id=self.merchant('WP'), state=sync.C_WORKING,
                                               custom_id=f'RF1-{card}', started_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc)))
            db.commit()
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Bruno Dalla').status_code, 302)
        self.assertIn('already in progress', self.messages())
        with self.factory() as db:
            db.execute(update(sync.RegistryCloverCreation).values(state=sync.C_UNCERTAIN))
            db.commit()
        self.clear_flashes()
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Bruno Dalla').status_code, 302)
        self.assertIn('to verify', self.messages())
        self.assertEqual(self.apply('WP').status_code, 200)
        self.assertEqual(self.posts('WP'), 0)

    def test_C11_recovery_after_an_interrupted_process(self):
        card = self.seed_card('Carla Elmi', [('WP', 'Server')])
        self.seed_clover('WP', 'MADE-BY-CRASHED', 'Carla Elmi', custom_id=f'RF1-{card}')
        with self.factory() as db:
            db.add(sync.RegistryCloverCreation(employee_id=card, merchant_id=self.merchant('WP'), state=sync.C_WORKING, custom_id=f'RF1-{card}',
                                               started_at=datetime.now(timezone.utc) - timedelta(hours=1), updated_at=datetime.now(timezone.utc)))
            db.commit()
        self.assertEqual(self.apply('WP').status_code, 200)
        self.assertEqual(self.posts('WP'), 0)
        self.assertEqual(self.links(card)[self.merchant('WP')], 'MADE-BY-CRASHED')
        self.assertEqual(self.creation(card, 'WP').state, sync.C_CREATED)

    def test_C12_reconcile_an_uncertain_creation_from_registry(self):
        self.clover.lost_answers, self.clover.hide_new = 1, True
        self.assertEqual(self.create([('WP', 'Server')], name='Dora Fanti', token='c12').status_code, 302)
        [card] = self.cards('Dora Fanti')
        page = self.client.get('/admin/roles?tab=people').get_data(as_text=True)
        self.assertIn('Clover to verify', page)
        self.assertIn(f'RF1-{card}', page)
        row = self.creation(card, 'WP')
        # «Not on Clover» is refused while Clover shows the code: the employee is linked instead.
        self.clover.reveal()
        self.assertEqual(self.review_action('clover_release', row.id).status_code, 302)
        self.assertIn('already shows', self.messages())
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(set(self.links(card)), {self.merchant('WP')})
        self.assertEqual(self.events('REGISTRY_CLOVER_RELEASED', card), [])

    # =========================================================================================================
    # D - Identities already linked
    # =========================================================================================================
    def test_D01_same_name_already_linked_to_another_card(self):
        other = self.seed_card('A. Beyer', [('WP', 'Server')])
        self.seed_clover('WP', 'CLOVER-ALEXUS', 'Alexus Beyer', card=other)
        self.assertEqual(self.create([('WP', 'Server')], name='Alexus Beyer', token='d01').status_code, 302)
        [card] = self.cards('Alexus Beyer')
        text = self.messages()
        self.assertIn('Possible duplicate on Clover', text)
        self.assertIn('CLOVER-ALEXUS', text)
        self.assertIn(f'Registry card {other}', text)
        self.assertEqual(self.posts('WP'), 0)
        self.assertEqual(self.links(card), {})
        page = self.client.get('/admin/roles?tab=people').get_data(as_text=True)
        self.assertIn(f'?tab=people&amp;person=employee:{other}', page)            # open the existing card
        self.assertIn('Different person: create on Clover', page)
        self.assertEqual(self.creation(card, 'WP').state, sync.C_REVIEW)

    def test_D02_same_email_already_linked_to_another_card(self):
        other = self.seed_card('Kim Park', [('WP', 'Server')])
        self.seed_clover('WP', 'CLOVER-KIM', 'K. Park', email='kim@example.invalid', card=other)
        self.assertEqual(self.create([('WP', 'Server')], name='Kimberly Park', token='d02', email='KIM@example.invalid').status_code, 302)
        [card] = self.cards('Kimberly Park')
        self.assertIn('same email', self.messages())
        self.assertEqual(self.posts('WP'), 0)
        self.assertEqual(self.links(card), {})

    def test_D03_clover_employee_without_registry_card(self):
        self.seed_clover('WP', 'CLOVER-FREE', 'Rita Moreno')
        self.assertEqual(self.create([('WP', 'Server')], name='Rita Moreno', token='d03').status_code, 302)
        [card] = self.cards('Rita Moreno')
        self.assertIn('with no Registry card', self.messages())
        self.assertEqual(self.posts('WP'), 0)
        row = self.creation(card, 'WP')
        self.assertEqual([x['case'] for x in row.matches], ['NO_CARD'])
        # Confirmed as a different person: created, the existing employee untouched.
        self.assertEqual(self.review_action('clover_namesake', row.id).status_code, 302)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(self.employees('WP')['CLOVER-FREE']['name'], 'Rita Moreno')
        self.assertNotIn('CLOVER-FREE', self.links(card).values())

    def test_D04_several_clover_employees_with_the_same_name(self):
        self.seed_clover('WP', 'JOE-1', 'Joe Smith')
        other = self.seed_card('J. Smith', [('WP', 'Host')])
        self.seed_clover('WP', 'JOE-2', 'Joe Smith', card=other)
        self.assertEqual(self.create([('WP', 'Server')], name='Joe Smith', token='d04').status_code, 302)
        self.assertIn('More than one possible match', self.messages())
        self.assertEqual(self.posts('WP'), 0)

    def test_D05_real_namesake_explicitly_authorized(self):
        other = self.seed_card('A. Beyer', [('WP', 'Server')])
        self.seed_clover('WP', 'CLOVER-ALEXUS', 'Alexus Beyer', card=other)
        self.assertEqual(self.create([('WP', 'Server')], name='Alexus Beyer', token='d05').status_code, 302)
        [card] = self.cards('Alexus Beyer')
        row = self.creation(card, 'WP')
        self.assertEqual(self.review_action('clover_namesake', row.id, digest='stale').status_code, 422)   # what was shown changed
        self.assertEqual(self.posts('WP'), 0)
        self.clear_flashes()
        self.assertEqual(self.review_action('clover_namesake', row.id).status_code, 302)
        self.assertEqual(self.posts('WP'), 1)
        self.assertIn('Clover up to date', self.messages())
        new_id = self.links(card)[self.merchant('WP')]
        self.assertNotEqual(new_id, 'CLOVER-ALEXUS')
        self.assertEqual(self.all_links('WP')['CLOVER-ALEXUS'], other)                 # nothing moved
        [answer] = self.events('REGISTRY_CLOVER_NAMESAKE_OK', card)
        self.assertEqual(answer.account_id, self.admin)
        self.assertEqual([(x['clover_id'], x['registry_id']) for x in answer.details['examined']], [('CLOVER-ALEXUS', other)])

    def test_D06_employee_already_linked_to_the_right_card(self):
        card = self.seed_card('Ezio Fumo', [('WP', 'Server')])
        self.seed_clover('WP', 'CLOVER-EZIO', 'Ezio Fumo', card=card, role='Host')
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Ezio Fumo').status_code, 302)
        self.assertEqual(self.posts('WP'), 0)
        self.assertEqual(self.roles_on_clover('WP', 'CLOVER-EZIO'), ['Server'])
        self.assertIsNone(self.creation(card, 'WP'))

    def test_D07_dismissed_registry_card(self):
        other = self.seed_card('A. Beyer', [('WP', 'Server')], active=False)
        self.seed_clover('WP', 'CLOVER-ALEXUS', 'Alexus Beyer', card=other)
        self.assertEqual(self.create([('WP', 'Server')], name='Alexus Beyer', token='d07').status_code, 302)
        self.assertIn('(dismissed)', self.messages())
        self.assertEqual(self.posts('WP'), 0)

    def test_D08_previously_merged_registry_card(self):
        kept = self.seed_card('Gino Hale', [('WP', 'Server')])
        merged = self.seed_card('Gino Hale (old)')
        self.seed_clover('WP', 'CLOVER-GINO', 'Gino Hale', card=merged)
        with self.factory() as db:
            db.add(m.EmployeeIdentityAlias(employee_id=merged, canonical_employee_id=kept))
            db.commit()
        self.assertEqual(self.save(kept, [('WP', 'Server')], name='Gino Hale').status_code, 302)
        self.assertEqual(self.posts('WP'), 0)                          # the employee of the merged card is reused
        self.assertEqual(self.all_links('WP')['CLOVER-GINO'], merged)  # its link is not moved
        self.assertIn('Clover up to date', self.messages())

    def test_D09_an_earlier_answer_does_not_cover_a_new_match(self):
        other = self.seed_card('A. Beyer', [('WP', 'Server')])
        self.seed_clover('WP', 'CLOVER-ALEXUS', 'Alexus Beyer', card=other)
        self.assertEqual(self.create([('WP', 'Server')], name='Alexus Beyer', token='d09').status_code, 302)
        [card] = self.cards('Alexus Beyer')
        self.inject('WP', 'create', 'refuse')                         # the confirmed creation is refused by Clover
        self.assertEqual(self.review_action('clover_namesake', self.creation(card, 'WP').id).status_code, 302)
        self.assertEqual(self.posts('WP'), 1)
        self.seed_clover('WP', 'CLOVER-ALEXUS-2', 'alexus  beyer')    # a new possible match appears
        self.clear_flashes()
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Alexus Beyer').status_code, 302)
        self.assertEqual(self.posts('WP'), 1)
        row = self.creation(card, 'WP')
        self.assertEqual([x['clover_id'] for x in row.matches], ['CLOVER-ALEXUS-2'])

    def test_D10_identity_changed_after_the_answer(self):
        other = self.seed_card('A. Beyer', [('WP', 'Server')])
        self.seed_clover('WP', 'CLOVER-ALEXUS', 'Alexus Beyer', card=other)
        self.assertEqual(self.create([('WP', 'Server')], name='Alexus Beyer', token='d10').status_code, 302)
        [card] = self.cards('Alexus Beyer')
        self.inject('WP', 'create', 'refuse')
        self.assertEqual(self.review_action('clover_namesake', self.creation(card, 'WP').id).status_code, 302)
        self.assertEqual(self.posts('WP'), 1)
        self.assertEqual(self.save(card, [('WP', 'Server')], name='Alexus Beyer', email='alexus@example.invalid').status_code, 302)
        self.assertEqual(self.posts('WP'), 1)                         # the answer was for the old email: asked again
        self.assertEqual(self.creation(card, 'WP').state, sync.C_REVIEW)

    # =========================================================================================================
    # F - REGISTRY_DUPLICATE_CLOVER_ONLY_001: a card the nightly Clover auto-filing made (Clover link, no company
    #     membership), then Add person with "create in Clover" for the same person (18 Dec 2026)
    # =========================================================================================================
    def test_F01_clover_only_card_same_name_and_email_other_case(self):
        alexus = self.seed_card('Alexus Beyer', email='AlexusBeyer@icloud.com')
        self.seed_clover('WP', 'CLOVER-ALEXUS', 'Alexus Beyer', email='AlexusBeyer@icloud.com', card=alexus)
        resp = self.create([('WP', 'Server')], name='Alexus Beyer', token='f01', email='alexusbeyer@icloud.com')
        self.assertEqual(resp.status_code, 422)
        self.assertIn('is already in Clover, with no Registry card', resp.get_data(as_text=True))
        resp = self.create([('WP', 'Server')], name='Alexus Beyer', token='f01', email='alexusbeyer@icloud.com',
                           same_clover_record='no', duplicate_decision='different')
        self.assertEqual(resp.status_code, 422)                                     # name and email: never a second card
        [match] = json.loads(self.page_data(resp)['reopen']['duplicate_matches'][0])
        self.assertEqual((match['id'], match['blocked']), (alexus, True))
        self.assertIn('(Clover)', match['sites'][0]['site'])
        self.assertEqual(self.cards('Alexus Beyer'), [alexus])
        self.assertEqual(self.posts('WP'), 0)

    def test_F02_clover_only_card_same_email_is_listed(self):
        isabelle = self.seed_card('Isabelle Kopp', email='Isabelle.Kopp@example.invalid')
        self.seed_clover('WP', 'CLOVER-ISABELLE', 'Isabelle Kopp', card=isabelle)
        resp = self.create([('WP', 'Server')], name='Isa Kopp', token='f02', email='isabelle.kopp@EXAMPLE.invalid')
        self.assertEqual(resp.status_code, 422)
        [match] = json.loads(self.page_data(resp)['reopen']['duplicate_matches'][0])
        self.assertEqual((match['id'], match['matched']), (isabelle, ['email']))
        self.assertEqual(self.posts('WP'), 0)

    def test_F03_second_card_already_made_gets_no_second_clover_employee(self):
        giulia = self.seed_card('Giulia Pagliaro')
        self.seed_clover('WP', 'CLOVER-GIULIA', 'Giulia Pagliaro', card=giulia)
        second = self.seed_card('Giulia Pagliaro', [('WP', 'Server')])            # made before this fix, no warning
        self.assertEqual(self.save(second, [('WP', 'Server')], name='Giulia Pagliaro').status_code, 302)
        self.assertEqual(self.posts('WP'), 0)
        self.assertIn('already has a Clover profile', self.messages())
        row = self.creation(second, 'WP')
        self.assertEqual((row.state, [x['case'] for x in row.matches]), (sync.C_REVIEW, [sync.CLOVER_PROFILE_EXISTS]))
        self.assertEqual(self.review_action('clover_namesake', row.id).status_code, 422)   # open the existing card
        self.assertEqual(self.posts('WP'), 0)
        self.assertEqual(self.all_links('WP')['CLOVER-GIULIA'], giulia)              # nothing moved on Clover

    # =========================================================================================================
    # E - Registry regression (the existing suites run separately; these cover what they do not)
    # =========================================================================================================
    def test_E04_clover_id_column_per_site(self):
        self.assertEqual(self.create([('WP', 'Server'), ('MD', 'Host')], name='Ines Lupo', token='e04').status_code, 302)
        [card] = self.cards('Ines Lupo')
        links = self.links(card)
        page = self.client.get('/admin/roles?tab=people').get_data(as_text=True)
        self.assertIn(f'<div>WP: {links[self.merchant("WP")]}</div><div>MD: {links[self.merchant("MD")]}</div>', page)

    def test_E05_mount_dora_and_winter_park_stay_separate(self):
        other = self.seed_card('A. Beyer', [('MD', 'Server')])
        self.seed_clover('MD', 'MD-ALEXUS', 'Alexus Beyer', card=other)      # a namesake at the OTHER merchant only
        self.assertEqual(self.create([('WP', 'Server')], name='Alexus Beyer', token='e05').status_code, 302)
        [card] = self.cards('Alexus Beyer')
        self.assertEqual((self.posts('WP'), self.posts('MD')), (1, 0))
        self.assertEqual(set(self.links(card)), {self.merchant('WP')})
        self.assertEqual(list(self.employees('MD')), ['MD-ALEXUS'])

    def test_E06_role_rules_unchanged_for_a_new_employee(self):
        self.assertEqual(self.create([('WP', 'Server'), ('WP', 'Host')], name='Luca Moro', token='e06').status_code, 302)
        [card] = self.cards('Luca Moro')
        self.assertIn('choose in Registry which one goes to Clover', self.messages())   # rule 2: never picked by RF-One
        self.assertEqual(self.posts('WP'), 0)
        self.assertIsNone(self.creation(card, 'WP'))

    def test_E07_only_registry_administrators_decide(self):
        other = self.seed_card('A. Beyer', [('WP', 'Server')])
        self.seed_clover('WP', 'CLOVER-ALEXUS', 'Alexus Beyer', card=other)
        self.assertEqual(self.create([('WP', 'Server')], name='Alexus Beyer', token='e07').status_code, 302)
        [card] = self.cards('Alexus Beyer')
        with self.factory() as db:
            plain = m.RFOneAccount(username='plain', display_name='Plain', password_hash='!', status='ACTIVE',
                                   is_owner=False, is_admin=False, session_version=1)
            db.add(plain); db.commit(); plain = plain.id
        _local.actor = plain
        try:
            for action in ('clover_namesake', 'clover_release', 'clover_check'):
                self.assertEqual(self.review_action(action, self.creation(card, 'WP').id).status_code, 403)
        finally:
            _local.actor = None
        self.assertEqual(self.posts('WP'), 0)
        self.assertEqual(self.events('REGISTRY_CLOVER_NAMESAKE_OK'), [])

    def test_E08_audit_trail(self):
        self.assertEqual(self.create([('WP', 'Server')], name='Sam Lee', token='e08-a').status_code, 302)
        self.assertEqual(self.create([('WP', 'Server')], name='Sam Lee', token='e08-b', duplicate_decision='different').status_code, 302)
        second = max(self.cards('Sam Lee'))
        actions = {e.action for e in self.events_for(second)}
        self.assertTrue({'RF1_CREATE', 'REGISTRY_DUPLICATE_CONFIRMED', 'REGISTRY_DUPLICATE_IDENTITY', 'REGISTRY_CLOVER_NAMESAKE_USED',
                         'CLOVER_EMPLOYEE_FROM_REGISTRY', 'CLOVER_REGISTRY_SAVE'} <= actions, actions)

    def events_for(self, card):
        with self.factory() as db:
            return list(db.scalars(select(m.EmployeeDirectoryEvent).where(m.EmployeeDirectoryEvent.employee_id == card)))

    def test_E09_message_after_a_clover_problem_with_registry_saved(self):
        other = self.seed_card('A. Beyer', [('WP', 'Server')])
        self.seed_clover('WP', 'CLOVER-ALEXUS', 'Alexus Beyer', card=other)
        response = self.create([('WP', 'Server')], name='Alexus Beyer', token='e09')
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('person=', response.headers['Location'])               # the modal closes
        errors = [message for category, message in self.flashes() if category == 'error']
        self.assertTrue(any(e.startswith('Registry saved') and 'Clover not synchronized' in e and 'nothing was created' in e
                            for e in errors), errors)
        self.assertNotIn('Clover up to date', self.messages())

    def test_E10_open_the_existing_card_from_the_warning(self):
        other = self.seed_card('A. Beyer', [('WP', 'Server')])
        self.seed_clover('WP', 'CLOVER-ALEXUS', 'Alexus Beyer', card=other)
        self.assertEqual(self.create([('WP', 'Server')], name='Alexus Beyer', token='e10').status_code, 302)
        response = self.client.get(f'/admin/roles?tab=people&person=employee:{other}')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.page_data(response)['returnPerson'], f'employee:{other}')


if __name__ == '__main__':
    unittest.main()
