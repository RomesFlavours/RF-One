"""Direct Registry save -> Clover, through the actual HTTP routes.

Only disposable SQLite and the local JSON Clover writer are used. No external
network, mail, real merchant, or production database is contacted.
"""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_registry_clover_confirmation as base
import hire_flow_fixture as fx
from sqlalchemy import select

from rfone_data_store import models as m, hire_flow  # register the hire-flow tables before create_all


class RegistryImmediateCloverTest(unittest.TestCase):
    setUp = base.RegistryCloverTest.setUp
    tearDown = base.RegistryCloverTest.tearDown

    def prepare(self, employees=()):
        with self.factory() as db:
            self.sites, self.roles, _ = fx.seed_sites(db)
            db.commit()
        self.clover_file = str(Path(self.tmp.name) / 'clover.json')
        fx.write_simulated_clover(self.clover_file, employees)
        env = patch.dict('os.environ', {
            'RFONE_CLOVER_EMPLOYEE_CREATE': 'simulated',
            'RFONE_CLOVER_SIMULATOR_FILE': self.clover_file,
            'RFONE_DATABASE_URL': 'sqlite:///' + str(Path(self.tmp.name) / 'test.db'),
            'RFONE_UI_LANGUAGE': 'en',
        })
        env.start()
        self.addCleanup(env.stop)

    def save(self, jobs, *, person='', name='New Person', **contacts):
        payload = [{'company_id': self.sites[site]['company_id'], 'role_id': self.roles[role]}
                   for site, role in jobs]
        return self.client.post('/admin/roles', data={
            'csrf_token': 'token', 'tab': 'people',
            'action': 'person_save' if person else 'person_create', 'person': person, 'name': name,
            'company_ids': sorted({str(p['company_id']) for p in payload}),
            'person_roles': json.dumps(payload), **contacts,
        })

    def data(self):
        return json.loads(Path(self.clover_file).read_text())

    def employees(self, site):
        return self.data()['merchants'][self.sites[site]['merchant']]['employees']

    def roles_on_clover(self, site, employee):
        merchant = self.data()['merchants'][self.sites[site]['merchant']]
        names = {r['id']: r['name'] for r in merchant['roles']}
        return sorted(names[r] for r in merchant['employees'][employee]['roles'])

    def card(self, name):
        with self.factory() as db:
            return db.scalar(select(m.Employee.id).where(m.Employee.display_name == name))

    def links(self, card):
        with self.factory() as db:
            return {link.merchant_id: link.external_employee_id for link in db.scalars(
                select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.employee_id == card))}

    def flashes(self):
        with self.client.session_transaction() as session:
            return list(session.get('_flashes', []))

    def inject(self, site, action, kind):
        data = self.data()
        data.setdefault('faults', []).append({
            'merchant': self.sites[site]['merchant'], 'action': action, 'kind': kind})
        Path(self.clover_file).write_text(json.dumps(data))

    def test_direct_create_then_edit_two_sites_keeps_one_card_and_existing_ids(self):
        self.prepare([(fx.MD_MERCHANT, 'OTHER', 'Other employee', ['Host'])])
        self.assertEqual(self.save([('MD', 'Server')]).status_code, 302)
        card = self.card('New Person')
        self.assertIsNotNone(card)
        links = self.links(card)
        md_id = links[fx.MD_MERCHANT]
        self.assertEqual(self.roles_on_clover('MD', md_id), ['Server'])
        self.assertEqual(self.roles_on_clover('MD', 'OTHER'), ['Host'])
        self.assertEqual(self.employees('WP'), {})
        self.assertEqual(self.employees('MD')[md_id]['customId'], f'RF1-{card}')

        # New name, changed role at MD, add WP with another role.
        self.assertEqual(self.save([('MD', 'Host'), ('WP', 'Server')],
                                   person=f'employee:{card}', name='Renamed Person').status_code, 302)
        self.assertEqual(self.card('Renamed Person'), card)
        links = self.links(card)
        self.assertEqual(links[fx.MD_MERCHANT], md_id)
        wp_id = links[fx.WP_MERCHANT]
        self.assertEqual(self.roles_on_clover('MD', md_id), ['Host'])
        self.assertEqual(self.roles_on_clover('WP', wp_id), ['Server'])
        self.assertEqual(self.employees('MD')[md_id]['name'], 'Renamed Person')
        self.assertEqual(self.employees('WP')[wp_id]['name'], 'Renamed Person')
        self.assertEqual(self.roles_on_clover('MD', 'OTHER'), ['Host'])
        self.assertEqual(self.save([('MD', 'Host'), ('WP', 'Server')],
                                   person=f'employee:{card}', name='Renamed Person').status_code, 302)
        self.assertEqual(self.links(card), links)
        self.assertEqual(len(self.employees('MD')), 2)
        self.assertEqual(len(self.employees('WP')), 1)

    def test_name_only_edit_and_private_contacts_not_sent_to_clover(self):
        self.prepare()
        self.assertEqual(self.save([('MD', 'Server')], email='test@example.invalid',
                                   phone='555-0100').status_code, 302)
        card = self.card('New Person')
        md_id = self.links(card)[fx.MD_MERCHANT]
        self.assertEqual(self.save([('MD', 'Server')], person=f'employee:{card}',
                                   name='Changed Name', email='updated@example.invalid',
                                   phone='555-0101').status_code, 302)
        employee = self.employees('MD')[md_id]
        self.assertEqual(employee['name'], 'Changed Name')
        self.assertNotIn('email', employee)
        self.assertNotIn('phone', employee)
        self.assertEqual(self.roles_on_clover('MD', md_id), ['Server'])
        with self.factory() as db:
            self.assertEqual(db.get(m.Employee, card).email, 'updated@example.invalid')
            self.assertEqual(db.get(m.Employee, card).phone, '555-0101')

    def test_employee_directory_management_edit_uses_same_immediate_sync(self):
        self.prepare()
        from employee_directory_routes import register_employee_directory_routes
        from rfone_data_store import rfone_account_service
        with self.factory() as db:
            rfone_account_service.set_domain_access(db, account_id=self.admin,
                domain_code='EMPLOYEES', enabled=True, role_code='admin')
            db.commit()
        register_employee_directory_routes(self.app, require_domain_access=lambda _: lambda fn: fn,
            SessionFactory=self.factory, load_current_account=lambda db: db.get(m.RFOneAccount, self.admin),
            require_csrf=lambda: None)
        self.assertEqual(self.save([('MD', 'Server')]).status_code, 302)
        card = self.card('New Person')
        md_id = self.links(card)[fx.MD_MERCHANT]
        resp = self.client.post(f'/administration/employees/{card}', data={
            'action': 'management', 'display_name': 'Directory Name', 'active': 'true',
            'custom_id': '', 'email': '', 'phone': ''})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.employees('MD')[md_id]['name'], 'Directory Name')
        self.assertEqual(self.links(card)[fx.MD_MERCHANT], md_id)

    def test_partial_site_failure_registry_still_committed_and_retry_isolated(self):
        self.prepare()
        self.inject('MD', 'create', 'refuse')
        self.assertEqual(self.save([('MD', 'Server'), ('WP', 'Host')]).status_code, 302)
        card = self.card('New Person')
        links = self.links(card)
        self.assertIn(fx.WP_MERCHANT, links)
        self.assertNotIn(fx.MD_MERCHANT, links)
        self.assertTrue(any(category == 'error' and 'MD' in message and 'Registry saved' in message
                            for category, message in self.flashes()))
        self.assertEqual(self.save([('MD', 'Server'), ('WP', 'Host')], person=f'employee:{card}').status_code, 302)
        self.assertEqual(self.links(card)[fx.WP_MERCHANT], links[fx.WP_MERCHANT])
        self.assertEqual(len(self.employees('MD')), 1)
        self.assertEqual(len(self.employees('WP')), 1)

    def test_timeout_after_create_recovers_by_custom_id(self):
        self.prepare()
        self.inject('MD', 'create', 'timeout_after')
        self.assertEqual(self.save([('MD', 'Server')]).status_code, 302)
        card = self.card('New Person')
        self.assertEqual(self.links(card), {})
        remote_id = next(iter(self.employees('MD')))
        self.assertTrue(any(category == 'error' and 'Clover not synchronized' in message
                            for category, message in self.flashes()))
        self.assertEqual(self.save([('MD', 'Server')], person=f'employee:{card}').status_code, 302)
        self.assertEqual(self.links(card), {fx.MD_MERCHANT: remote_id})
        self.assertEqual(len(self.employees('MD')), 1)

    def test_existing_unlinked_same_name_is_not_duplicated(self):
        self.prepare([(fx.MD_MERCHANT, 'UNLINKED', 'New Person', ['Host'])])
        self.assertEqual(self.save([('MD', 'Server')]).status_code, 302)
        card = self.card('New Person')
        self.assertEqual(self.links(card), {})
        self.assertEqual(list(self.employees('MD')), ['UNLINKED'])
        self.assertTrue(any(category == 'error' and 'nothing was created' in message
                            for category, message in self.flashes()))

    def test_removed_site_keeps_existing_clover_role_and_reports_missing(self):
        self.prepare()
        self.assertEqual(self.save([('MD', 'Server'), ('WP', 'Host')]).status_code, 302)
        card = self.card('New Person')
        before = self.links(card)
        self.assertEqual(self.save([('MD', 'Host')], person=f'employee:{card}').status_code, 302)
        self.assertEqual(self.links(card), before)
        self.assertEqual(self.roles_on_clover('WP', before[fx.WP_MERCHANT]), ['Host'])
        self.assertEqual(self.roles_on_clover('MD', before[fx.MD_MERCHANT]), ['Host'])
        self.assertTrue(any(category == 'error' and 'Role missing in Registry' in message
                            for category, message in self.flashes()))
        self.assertEqual(self.save([('MD', 'Host'), ('WP', 'Server')], person=f'employee:{card}').status_code, 302)
        self.assertEqual(self.links(card), before)
        self.assertEqual(self.roles_on_clover('WP', before[fx.WP_MERCHANT]), ['Server'])

    def test_disabled_writer_is_reported_without_rolling_back_registry(self):
        self.prepare()
        with patch.dict('os.environ', {'RFONE_CLOVER_EMPLOYEE_CREATE': ''}):
            self.assertEqual(self.save([('MD', 'Server')]).status_code, 302)
        card = self.card('New Person')
        self.assertIsNotNone(card)
        self.assertEqual(self.links(card), {})
        self.assertEqual(self.employees('MD'), {})
        with self.factory() as db:
            event = db.scalar(select(m.EmployeeDirectoryEvent).where(
                m.EmployeeDirectoryEvent.employee_id == card,
                m.EmployeeDirectoryEvent.action == 'CLOVER_REGISTRY_SAVE'))
            self.assertEqual(event.details['state'], 'FAILED')
            self.assertEqual(event.account_id, self.admin)


if __name__ == '__main__':
    unittest.main()
