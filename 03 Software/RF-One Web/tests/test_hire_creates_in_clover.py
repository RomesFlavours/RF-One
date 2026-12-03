"""REGISTRY_CLOVER_CREATE_001 on main: the hire creates the person in Clover. Simulated Clover, disposable SQLite."""
import os, tempfile, unittest
from functools import wraps
from pathlib import Path
from unittest.mock import patch
from clover_create_fixture import build, m, people, profiles, ws
from flask import Flask, get_flashed_messages
from sqlalchemy import select, func
from rfone_data_store import clover_employee_create as cc, employee_directory as directory
from rfone_data_store.technical.connectors.clover import employee_writer as ew
import training_hire_confirm as hire


class Fake:
    def __init__(self):
        self.staff_list, self.creates, self.mode_, self.roles, self.staff_ok = [], [], 'ok', {'Server': ['R1']}, True
    def __call__(self, merchant_id):
        fake = self
        class W:
            mode = 'simulated'
            def find_roles_by_name(self, name): return ew.RoleLookup(True, fake.roles.get(name, []))
            def staff(self): return ew.StaffResult(fake.staff_ok, [dict(id=p['id'], name=p['name'], email=p.get('email')) for p in fake.staff_list], None if fake.staff_ok else 'HTTP 500')
            def find_by_custom_id(self, c): return ew.FindResult(True, [p['id'] for p in fake.staff_list if p.get('customId') == c])
            def employee_role_ids(self, i): return ['R1']
            def create_employee(self, *, name, custom_id, role_id):
                fake.creates.append((merchant_id, name, custom_id, role_id))
                if fake.mode_ == 'refuse': return ew.CreateResult('REFUSED', status_code=400, message='bad')
                if fake.mode_ == 'lost': return ew.CreateResult('UNCERTAIN', message='timeout')
                fake.staff_list.append(dict(id='E%d' % len(fake.creates), name=name, customId=custom_id))
                if fake.mode_ == 'uncertain': return ew.CreateResult('UNCERTAIN', message='timeout')
                return ew.CreateResult('CREATED', employee_id='E%d' % len(fake.creates), status_code=200)
        return W()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.engine, self.factory, self.ids = build(Path(self.tmp.name) / 't.db')
        self.addCleanup(self.tmp.cleanup); self.addCleanup(self.engine.dispose)
        self.fake = Fake()
    def run_(self, available=lambda mid: None):
        return cc.create_for_account(self.factory, account_id=self.ids['who'], actor_id=self.ids['admin'],
                                     writer_factory=self.fake, writer_available=available)
    def links(self):
        with self.factory() as db: return [(l.merchant_id, l.external_employee_id, l.employee_id) for l in db.scalars(select(m.EmployeeCloverLink))]
    def employees(self):
        with self.factory() as db: return db.scalar(select(func.count()).select_from(m.Employee))


class EngineTest(Base):
    def test_creates_once_in_the_right_restaurant_and_links(self):
        out = self.run_()
        self.assertEqual([o.level for o in out], ['info'], out)
        with self.factory() as db:
            eid = directory.context_person_id(db, 'RFONE_ACCOUNT', self.ids['who'])
            self.assertEqual(db.get(profiles.CompanyMembership, self.ids['membership']).employee_id, eid)
            self.assertEqual(profiles.company_ids_for_account(db, self.ids['who']), {self.ids['MD']['company']})
            snap = db.scalar(select(m.EmployeeCloverLink)).snapshot
        self.assertEqual(self.fake.creates, [('MD', 'Testina Prova', f'RF1-{eid}', 'R1')])
        self.assertEqual(self.links(), [('MD', 'E1', eid)])
        self.assertEqual(directory.named_roles(snap), {'R1': 'Server'})
        self.assertIn('Already in Clover', self.run_()[0].message)
        self.assertEqual((len(self.fake.creates), self.employees()), (1, 1))
    def test_off_or_no_role_or_two_roles_writes_nothing(self):
        self.assertEqual(self.run_(lambda mid: 'off')[0].level, 'error')
        with self.factory() as db:
            db.add(profiles.RoleProfileAssignment(membership_id=self.ids['membership'], role_id=self.ids['role2'], area_id=self.ids['area'])); db.commit()
        self.assertIn('more than one', self.run_()[0].message)
        with self.factory() as db:
            for a in db.scalars(select(profiles.RoleProfileAssignment)): a.valid_to = profiles.datetime.now(profiles.timezone.utc)
            db.commit()
        self.assertIn('no current Registry role', self.run_()[0].message)
        self.assertEqual((self.employees(), self.fake.creates, self.links()), (0, [], []))
    def test_role_missing_or_not_unique(self):
        for roles in ({}, {'Server': ['R1', 'R2']}):
            self.fake.roles = roles
            self.assertEqual(self.run_()[0].level, 'error')
        self.assertEqual(self.fake.creates, [])
    def test_already_added_by_hand_is_not_duplicated(self):
        for person in (dict(id='H1', name='testina PROVA'), dict(id='H1', name='Testina'), dict(id='H1', name='Prova Testina'), dict(id='H1', name='X Y', email='TESTINA@example.com')):
            self.fake.staff_list = [person]
            self.assertIn('already has somebody', self.run_()[0].message, person)
        self.assertEqual(self.fake.creates, [])
        with self.factory() as db:   # confirmed in the Registry by a person
            eid = directory.context_person_id(db, 'RFONE_ACCOUNT', self.ids['who'])
            db.add(m.EmployeeCloverLink(employee_id=eid, location_id=self.ids['MD']['location'], merchant_id='MD', external_employee_id='H1', state='PRESENT')); db.commit()
        self.assertIn('Already in Clover', self.run_()[0].message)
    def test_namesake_linked_to_another_person_does_not_block(self):
        with self.factory() as db:
            other = directory.create_person(db, display_name='Testina Prova')
            db.add(m.EmployeeCloverLink(employee_id=other.id, location_id=self.ids['MD']['location'], merchant_id='MD', external_employee_id='OLD', state='PRESENT')); db.commit()
        self.fake.staff_list = [dict(id='OLD', name='Testina Prova')]
        self.assertEqual(self.run_()[0].level, 'info')
    def test_staff_unreadable_sends_nothing(self):
        self.fake.staff_ok = False
        self.assertEqual(self.run_()[0].level, 'error'); self.assertEqual(self.fake.creates, [])
    def test_uncertain_answer_is_recovered_never_repeated(self):
        self.fake.mode_ = 'uncertain'; self.assertEqual(self.run_()[0].level, 'error')
        self.fake.mode_ = 'ok'; self.assertIn('recovered', self.run_()[0].message)
        self.assertEqual((len(self.fake.creates), len(self.links())), (1, 1))
    def test_lost_request_never_sends_a_second(self):
        self.fake.mode_ = 'lost'; self.run_(); self.fake.mode_ = 'ok'
        for _ in range(3): self.assertEqual(self.run_()[0].level, 'error')
        self.assertEqual(len(self.fake.creates), 1)
    def test_refusal_allows_a_new_try(self):
        self.fake.mode_ = 'refuse'; self.assertIn('refused', self.run_()[0].message)
        self.fake.mode_ = 'ok'; self.assertEqual(self.run_()[0].level, 'info')
    def test_reader_saw_it_first(self):
        with self.factory() as db:
            db.add(m.EmployeeCloverLink(location_id=self.ids['MD']['location'], merchant_id='MD', external_employee_id='E1', state='PRESENT', snapshot={'name': 'Testina Prova'})); db.commit()
        self.assertEqual(self.run_()[0].level, 'info')
        self.assertEqual(len(self.links()), 1); self.assertIsNotNone(self.links()[0][2])
    def test_another_companys_restaurant_is_never_touched(self):
        self.run_(); self.assertTrue(all(c[0] == 'MD' for c in self.fake.creates))
    def test_production_token_belongs_to_the_merchant(self):
        env = {ew.ENABLE_ENV: 'production', 'CLOVER_MD_MERCHANT_ID': 'MD', 'CLOVER_MD_API_TOKEN': 'a', 'CLOVER_MERCHANT_ID': 'WP', 'CLOVER_API_TOKEN': 'b'}
        with patch.dict(os.environ, env):
            self.assertEqual((ew._token('MD', 'production'), ew._token('WP', 'production')), ('a', 'b'))
            self.assertIsNotNone(ew.availability('OTHER'))


class HireRouteTest(Base):
    def setUp(self):
        super().setUp()
        with self.factory() as db:
            actor = m.ActingIdentity(kind='HUMAN_USER', display_name='Testina Prova'); db.add(actor); db.flush()
            t = m.TrainingAccount(username='test.hire', password_hash='!', role='student', acting_identity_id=actor.id); db.add(t); db.flush()
            db.add(m.RFOneTrainingIdentityLink(rfone_account_id=self.ids['who'], training_account_id=t.id))
            p = m.CandidatePerson(full_name='Testina Prova'); db.add(p); db.flush()
            db.add(people.PersonAccountLink(account_id=self.ids['who'], person_id=p.id, linked_by_id=self.ids['admin'], linked_at=profiles.datetime.now(profiles.timezone.utc)))
            db.commit(); self.student, self.person = t.id, p.id
        app = Flask(__name__); app.secret_key = 'test'
        auth = type('A', (), dict(require_csrf=staticmethod(lambda: None), load_current_account=staticmethod(lambda db: db.get(m.RFOneAccount, self.ids['admin']))))
        app.add_url_rule('/students', 'tw_students', lambda: '|'.join(get_flashed_messages()))
        hire.install(app, SessionFactory=self.factory, auth=auth, trainer=lambda f: f)
        app.config.update(CLOVER_EMPLOYEE_WRITER_FACTORY=self.fake, CLOVER_EMPLOYEE_WRITER_AVAILABLE=lambda mid: None)
        self.client = app.test_client(); self.app = app
        self.enabled = patch.object(hire.employee_writer, 'enabled_mode', lambda: 'sandbox')
        p = patch.object(hire, 'course_status', lambda *a: {self.ids['who']: {'signed': True}}); p.start(); self.addCleanup(p.stop)
    def post(self, what): return self.client.post(f'/training/manage/students/{self.student}/{what}', follow_redirects=True).text
    def hired(self):
        with self.factory() as db: return 'EMPLOYEE' in people.company_statuses(db, self.person)
    def test_hire_creates_in_clover(self):
        with self.enabled: text = self.post('confirm-hire')
        self.assertIn('Created in Clover', text); self.assertTrue(self.hired()); self.assertEqual(len(self.links()), 1)
    def test_off_is_todays_behaviour(self):
        text = self.post('confirm-hire')
        self.assertIn('as usual', text); self.assertTrue(self.hired()); self.assertEqual((self.fake.creates, self.employees()), ([], 0))
        self.assertEqual(self.client.post(f'/training/manage/students/{self.student}/create-in-clover').status_code, 404)
    def test_clover_problem_never_undoes_the_hire_and_retry_works(self):
        with self.enabled:
            self.fake.mode_ = 'refuse'; self.post('confirm-hire'); self.assertTrue(self.hired()); self.assertEqual(self.links(), [])
            self.fake.mode_ = 'ok'; self.assertIn('Created in Clover', self.post('create-in-clover'))
        self.assertEqual(len(self.links()), 1)
    def test_crash_never_undoes_the_hire(self):
        def boom(mid): raise RuntimeError('x')
        self.app.config['CLOVER_EMPLOYEE_WRITER_FACTORY'] = boom
        with self.enabled: text = self.post('confirm-hire')
        self.assertIn('could not be created', text); self.assertTrue(self.hired())
    def test_button_needs_the_hire(self):
        with self.enabled: self.assertIn('Confirm the hire first', self.post('create-in-clover'))
        self.assertEqual(self.fake.creates, [])


if __name__ == '__main__':
    unittest.main()
