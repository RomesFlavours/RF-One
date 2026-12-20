"""REGISTRY_ADD_PERSON_001 (Product Owner, 2026-12-18): Add person creates one card and one Clover employee per
site, closes the modal after a Registry save, and asks before creating a possible duplicate.

Through the actual HTTP routes, on disposable SQLite and the local JSON Clover writer. No network, no real
merchant, no production database.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import time
import unittest
from unittest.mock import patch

from sqlalchemy import func, select

import test_registry_immediate_clover as immediate
from rfone_data_store import models as m, access_profiles as profiles
from rfone_data_store.technical.connectors.clover import employee_writer as writer_module


class AddPersonOnceTest(unittest.TestCase):
    setUp = immediate.RegistryImmediateCloverTest.setUp
    tearDown = immediate.RegistryImmediateCloverTest.tearDown
    prepare = immediate.RegistryImmediateCloverTest.prepare
    employees = immediate.RegistryImmediateCloverTest.employees
    links = immediate.RegistryImmediateCloverTest.links
    data = immediate.RegistryImmediateCloverTest.data
    inject = immediate.RegistryImmediateCloverTest.inject
    flashes = immediate.RegistryImmediateCloverTest.flashes

    def create(self, jobs, *, name='New Person', token='token-1', client=None, **extra):
        payload = [{'company_id': self.sites[site]['company_id'], 'role_id': self.roles[role]} for site, role in jobs]
        return (client or self.client).post('/admin/roles', data={
            'csrf_token': 'token', 'tab': 'people', 'action': 'person_create', 'person': '', 'name': name,
            'company_ids': sorted({str(p['company_id']) for p in payload}), 'person_roles': json.dumps(payload),
            'create_token': token, **extra})

    def cards(self, name=None):
        with self.factory() as db:
            query = select(m.Employee.id)
            if name:
                query = query.where(func.lower(m.Employee.display_name) == name.lower())
            return list(db.scalars(query.order_by(m.Employee.id)))

    def page_data(self, response):
        text = response.get_data(as_text=True)
        return json.loads(re.search(r'<script id="profile-data" type="application/json">(.*?)</script>', text, re.S).group(1))

    def messages(self):
        return ' | '.join(message for _, message in self.flashes())

    # 1. Normal save: the modal closes (no ?person= in the redirect), the list reloads, Clover is created at once
    #    in the site chosen and only there.
    def test_normal_save_closes_the_modal_and_creates_on_clover_at_the_right_site(self):
        self.prepare()
        response = self.create([('MD', 'Server')])
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('person=', response.headers['Location'])
        self.assertIn('#people-table', response.headers['Location'])
        [card] = self.cards('New Person')
        links = self.links(card)
        self.assertEqual(set(links), {immediate.fx.MD_MERCHANT})
        self.assertEqual(self.employees('WP'), {})
        self.assertEqual(self.employees('MD')[links[immediate.fx.MD_MERCHANT]]['name'], 'New Person')
        self.assertIn('Clover up to date', self.messages())
        with self.factory() as db:
            self.assertEqual(db.get(profiles.RegistryCreateRequest, 'token-1').employee_id, card)

    # 2. Double click / Enter / resend: the same submission arrives twice; one card, one Clover employee.
    def test_same_submission_twice_creates_once(self):
        self.prepare()
        self.assertEqual(self.create([('WP', 'Server')]).status_code, 302)
        second = self.create([('WP', 'Server')])
        self.assertEqual(second.status_code, 302)
        self.assertNotIn('person=', second.headers['Location'])
        self.assertEqual(len(self.cards('New Person')), 1)
        self.assertEqual(len(self.employees('WP')), 1)
        self.assertIn('already saved by this submission', self.messages())

    # 3. Two simultaneous submissions: test_registry_add_person_postgres.py (PostgreSQL, as in production;
    #    SQLite cannot hold two concurrent writers).

    # 4. Clover answers slowly: the save waits for it, then closes the modal with the outcome.
    def test_slow_clover_still_closes_with_the_outcome(self):
        self.prepare()
        original = writer_module.SimulatedCloverEmployeeWriter.create_employee

        def slow_create(writer, **kw):
            time.sleep(1.5)
            return original(writer, **kw)

        with patch.object(writer_module.SimulatedCloverEmployeeWriter, 'create_employee', slow_create):
            started = time.monotonic()
            response = self.create([('MD', 'Server')])
            self.assertGreaterEqual(time.monotonic() - started, 1.5)
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('person=', response.headers['Location'])
        self.assertIn('Clover up to date', self.messages())
        self.assertEqual(len(self.employees('MD')), 1)

    # 4. Clover does not answer in time: the modal closes, the outcome says so, a resend creates nothing.
    def test_clover_timeout_closes_and_never_creates_twice(self):
        self.prepare()
        self.inject('WP', 'create', 'timeout_after')
        response = self.create([('WP', 'Server')])
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('person=', response.headers['Location'])
        self.assertIn('did not answer in time', self.messages())
        self.assertEqual(self.create([('WP', 'Server')]).status_code, 302)
        self.assertEqual(len(self.cards('New Person')), 1)
        self.assertEqual(len(self.employees('WP')), 1)       # the first attempt reached Clover, once

    # 5. Registry saved, Clover refused: the modal closes, the Clover problem is reported, no second person.
    def test_clover_error_after_registry_save(self):
        self.prepare()
        self.inject('MD', 'create', 'refuse')
        response = self.create([('MD', 'Server')])
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('person=', response.headers['Location'])
        errors = [message for category, message in self.flashes() if category == 'error']
        self.assertTrue(any('Clover not synchronized' in e and 'refused' in e for e in errors), errors)
        self.assertEqual(self.create([('MD', 'Server')]).status_code, 302)
        self.assertEqual(len(self.cards('New Person')), 1)
        self.assertEqual(self.employees('MD'), {})

    # Registry fails: the modal stays open with what was typed, nothing is created, the same form can be resent.
    def test_registry_failure_keeps_the_modal_and_the_token(self):
        self.prepare()
        response = self.create([('MD', 'Server')], name='   ')
        self.assertEqual(response.status_code, 422)
        reopen = self.page_data(response)['reopen']
        self.assertEqual(reopen['action'], ['person_create'])
        self.assertEqual(reopen['create_token'], ['token-1'])
        self.assertEqual(self.employees('MD'), {})
        self.assertEqual(self.create([('MD', 'Server')]).status_code, 302)
        self.assertEqual(len(self.cards('New Person')), 1)

    # 6. Namesake in the same site (Alexus Beyer, cards 126/127): asked first, nothing created.
    def test_namesake_in_the_same_site_is_asked(self):
        self.prepare()
        self.assertEqual(self.create([('WP', 'Server')], name='Alexus Beyer', token='first').status_code, 302)
        before_cards, before_clover = self.cards(), len(self.employees('WP'))
        response = self.create([('WP', 'Server')], name='  alexus   BEYER ', token='second')
        self.assertEqual(response.status_code, 422)
        data = self.page_data(response)
        self.assertIn('Possible duplicate', data['error'])
        self.assertEqual(data['reopen']['ask_duplicate'], ['1'])
        [match] = json.loads(data['reopen']['duplicate_matches'][0])
        self.assertEqual(match['name'], 'Alexus Beyer')
        self.assertEqual(match['matched'], ['name'])
        self.assertEqual(match['sites'], [{'site': 'WP', 'roles': ['Server']}])
        self.assertEqual(self.cards(), before_cards)
        self.assertEqual(len(self.employees('WP')), before_clover)

    # 7. The person is already in the other site, or is found by email/phone under another name.
    def test_person_in_the_other_site_or_same_email_or_phone_is_asked(self):
        self.prepare()
        self.assertEqual(self.create([('WP', 'Host')], name='Maria Rossi', token='wp',
                                     email='maria@example.invalid', phone='(407) 555-0100').status_code, 302)
        for name, contact in (('Maria Rossi', {}), ('Mary Ross', {'email': 'MARIA@example.invalid'}),
                              ('M. Rossi', {'phone': '+1 407 555 0100'})):
            response = self.create([('MD', 'Server')], name=name, token='md-' + name, **contact)
            self.assertEqual(response.status_code, 422, name)
            [match] = json.loads(self.page_data(response)['reopen']['duplicate_matches'][0])
            self.assertEqual(match['sites'], [{'site': 'WP', 'roles': ['Host']}])
            self.assertEqual(match['email'], 'maria@example.invalid')
        self.assertEqual(self.employees('MD'), {})

    # 8. A real namesake, explicitly confirmed: a new card, the decision in its history, Clover created at once.
    def test_name_with_same_contact_cannot_be_created_twice(self):
        self.prepare()
        jobs = [('MD', 'Server')]
        self.assertEqual(self.create(jobs, email='demo@example.invalid', phone='4075550101').status_code, 302)
        for key, value in [('email', 'DEMO@example.invalid'), ('phone', '+1 (407) 555-0101')]:
            response = self.create(jobs, name='person NEW', token=key, duplicate_decision='different', **{key: value})
            self.assertEqual(response.status_code, 422)
            [match] = json.loads(self.page_data(response)['reopen']['duplicate_matches'][0])
            self.assertTrue(match['blocked'])
        self.assertEqual(len(self.cards('New Person')), 1)
        self.assertEqual(len(self.employees('MD')), 1)

    def test_confirmed_namesake_is_created_and_recorded(self):
        self.prepare()
        self.assertEqual(self.create([('WP', 'Server')], name='Sam Lee', token='first').status_code, 302)
        [first] = self.cards('Sam Lee')
        self.assertEqual(self.create([('MD', 'Server')], name='Sam Lee', token='second').status_code, 422)
        response = self.create([('MD', 'Server')], name='Sam Lee', token='second', duplicate_decision='different')
        self.assertEqual(response.status_code, 302)
        cards = self.cards('Sam Lee')
        self.assertEqual(len(cards), 2)
        second = [c for c in cards if c != first][0]
        with self.factory() as db:
            event = db.scalar(select(m.EmployeeDirectoryEvent).where(
                m.EmployeeDirectoryEvent.employee_id == second,
                m.EmployeeDirectoryEvent.action == 'REGISTRY_DUPLICATE_CONFIRMED'))
            self.assertEqual(event.details['possible_duplicates'], [{'employee_id': first, 'name': 'Sam Lee', 'matched': ['name']}])
        self.assertEqual(set(self.links(second)), {immediate.fx.MD_MERCHANT})
        self.assertEqual(len(self.employees('MD')), 1)


if __name__ == '__main__':
    unittest.main()
