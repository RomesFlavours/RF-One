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

    def save(self, jobs, *, person='', name='New Person', clover=None, **contacts):
        payload = [{'company_id': self.sites[site]['company_id'], 'role_id': self.roles[role]}
                   for site, role in jobs]
        extra = {}
        if clover is not None:      # Role on Clover per site: {'MD': 'Host', 'WP': ''}
            extra['clover_roles'] = json.dumps({str(self.sites[site]['company_id']): (self.roles[role] if role else '')
                                                for site, role in clover.items()})
        return self.client.post('/admin/roles', data={
            'csrf_token': 'token', 'tab': 'people',
            'action': 'person_save' if person else 'person_create', 'person': person, 'name': name,
            'company_ids': sorted({str(p['company_id']) for p in payload}),
            'person_roles': json.dumps(payload), **extra, **contacts,
        })

    def clear_flashes(self):
        with self.client.session_transaction() as session:
            session.pop('_flashes', None)

    def set_clover_role(self, site, employee, role_name, role_id=None):
        """Set an employee's one role on Clover, outside RF-One."""
        data = self.data()
        merchant = data['merchants'][self.sites[site]['merchant']]
        if role_id and not any(r['id'] == role_id for r in merchant['roles']):
            merchant['roles'].append({'id': role_id, 'name': role_name, 'systemRole': 'EMPLOYEE'})
        ids = {r['name']: r['id'] for r in merchant['roles']}
        merchant['employees'][employee]['roles'] = [ids[role_name]]
        Path(self.clover_file).write_text(json.dumps(data))

    def last_save_event(self, card, merchant):
        with self.factory() as db:
            return [e for e in db.scalars(select(m.EmployeeDirectoryEvent).where(
                m.EmployeeDirectoryEvent.employee_id == card,
                m.EmployeeDirectoryEvent.action == 'CLOVER_REGISTRY_SAVE').order_by(m.EmployeeDirectoryEvent.id))
                if e.details['merchant_id'] == merchant][-1]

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

    def test_registry_canonicalizes_duplicate_login_role_and_preserves_history(self):
        from rfone_data_store import access_profiles as profiles
        self.prepare()
        self.assertEqual(self.save([('MD', 'Server'), ('WP', 'Host')]).status_code, 302)
        card = self.card('New Person')
        links = self.links(card)
        with self.factory() as db:
            account = m.RFOneAccount(username='duplicate-role-test',display_name='New Person',
                password_hash='!',status='ACTIVE',is_admin=False,is_owner=False)
            db.add(account)
            db.flush()
            db.add(m.EmployeeContextLink(employee_id=card,rfone_account_id=account.id))
            member = db.scalar(select(profiles.CompanyMembership).where(
                profiles.CompanyMembership.employee_id==card,
                profiles.CompanyMembership.company_id==self.sites['MD']['company_id'],
                profiles.CompanyMembership.valid_to.is_(None)))
            role = db.scalar(select(profiles.RoleProfileAssignment).where(
                profiles.RoleProfileAssignment.membership_id==member.id,
                profiles.RoleProfileAssignment.valid_to.is_(None)))
            extra = profiles.CompanyMembership(account_id=account.id,company_id=member.company_id)
            db.add(extra)
            db.flush()
            db.add(profiles.RoleProfileAssignment(membership_id=extra.id,role_id=role.role_id,area_id=role.area_id))
            extra_id, member_id, role_id = extra.id, member.id, role.id
            db.commit()
        self.assertEqual(self.save([('MD', 'Server'), ('WP', 'Host')],person=f'employee:{card}').status_code,302)
        with self.factory() as db:
            self.assertIsNotNone(db.get(profiles.CompanyMembership,extra_id).valid_to)
            self.assertIsNone(db.get(profiles.CompanyMembership,member_id).valid_to)
            self.assertIsNone(db.get(profiles.RoleProfileAssignment,role_id).valid_to)
            self.assertTrue(all(a.valid_to is not None for a in db.scalars(select(profiles.RoleProfileAssignment).where(
                profiles.RoleProfileAssignment.membership_id==extra_id))))
        self.assertEqual(self.links(card),links)
        self.assertEqual(self.roles_on_clover('MD',links[fx.MD_MERCHANT]),['Server'])
        self.assertEqual(self.roles_on_clover('WP',links[fx.WP_MERCHANT]),['Host'])

    def test_identical_external_ids_are_scoped_by_merchant(self):
        shared='SHARED-EMPLOYEE'
        self.prepare([(fx.MD_MERCHANT,shared,'New Person',['Server']),
                      (fx.WP_MERCHANT,shared,'New Person',['Host'])])
        with self.factory() as db:
            card = fx.add_card(db,name='New Person',jobs=[(self.sites['MD'],self.roles['Server']),
                (self.sites['WP'],self.roles['Host'])],
                clover=[(self.sites['MD'],shared),(self.sites['WP'],shared)])
            card=card.id
            db.commit()
        self.assertEqual(self.save([('MD','Host'),('WP','Server')],person=f'employee:{card}').status_code,302)
        self.assertEqual(self.roles_on_clover('MD',shared),['Host'])
        self.assertEqual(self.roles_on_clover('WP',shared),['Server'])
        self.assertEqual(self.links(card),{fx.MD_MERCHANT:shared,fx.WP_MERCHANT:shared})

    def test_repeated_edit_does_not_revert_a_later_save(self):
        self.prepare()
        jobs = [('MD','Server')]
        self.assertEqual(self.save(jobs).status_code, 302)
        person = 'employee:' + str(self.card('New Person'))
        for token, name in [('one', 'First Edit'), ('two', 'Second Edit'), ('one', 'First Edit')]:
            self.assertEqual(self.save(jobs, person=person, name=name, edit_token=token).status_code, 302)
        self.assertIsNotNone(self.card('Second Edit'))
        self.assertEqual(len(self.employees('MD')), 1)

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

    def test_registry_authority_replaces_clover_role_per_merchant(self):
        self.prepare()
        self.save([('MD', 'Server'), ('WP', 'Host')])
        card = self.card('New Person')
        links = self.links(card)
        md_id, wp_id = links[fx.MD_MERCHANT], links[fx.WP_MERCHANT]
        for role_name, role_id in (('Admin', None), ('Manager', None),
                                   ('Local POS access', 'LOCAL-ROLE'), ('Employee', 'EMPLOYEE-ROLE')):
            self.set_clover_role('MD', md_id, role_name, role_id)
            self.assertEqual(self.save([('MD', 'Server'), ('WP', 'Host')], person=f'employee:{card}').status_code, 302)
            self.assertEqual(self.roles_on_clover('MD', md_id), ['Server'])
            self.assertEqual(self.roles_on_clover('WP', wp_id), ['Host'])
            self.assertEqual(self.links(card), links)
            event = self.last_save_event(card, fx.MD_MERCHANT)
            self.assertEqual((event.details['state'], event.details['rule']), ('DONE', 'SINGLE'))

    def test_rule_2_role_for_clover_chosen_per_site_never_guessed(self):
        self.prepare()
        # Two roles at each site, no choice: nothing is created, the result asks for the choice.
        self.assertEqual(self.save([('MD', 'Server'), ('MD', 'Host'), ('WP', 'Server'), ('WP', 'Host')]).status_code, 302)
        card = self.card('New Person')
        self.assertIsNotNone(card)                                          # Registry is saved
        self.assertEqual(self.links(card), {})
        self.assertEqual((self.employees('MD'), self.employees('WP')), ({}, {}))
        self.assertTrue(any(category == 'error' and 'choose in Registry which one goes to Clover' in msg
                            for category, msg in self.flashes()))
        # Choose per site: WP and MD are independent.
        jobs = [('MD', 'Server'), ('MD', 'Host'), ('WP', 'Server'), ('WP', 'Host')]
        self.assertEqual(self.save(jobs, person=f'employee:{card}', clover={'MD': 'Host', 'WP': 'Server'}).status_code, 302)
        links = self.links(card)
        md_id, wp_id = links[fx.MD_MERCHANT], links[fx.WP_MERCHANT]
        self.assertEqual((self.roles_on_clover('MD', md_id), self.roles_on_clover('WP', wp_id)), (['Host'], ['Server']))
        page = self.client.get('/admin/roles?tab=people').get_data(as_text=True)
        self.assertIn(f'"{self.sites["MD"]["company_id"]}": {self.roles["Host"]}', page)    # choice shown in the editor
        # Change only MD's choice: WP is not touched.
        wp_before = self.data()['merchants'][fx.WP_MERCHANT]
        self.assertEqual(self.save(jobs, person=f'employee:{card}', clover={'MD': 'Server', 'WP': 'Server'}).status_code, 302)
        self.assertEqual(self.roles_on_clover('MD', md_id), ['Server'])
        self.assertEqual(self.data()['merchants'][fx.WP_MERCHANT], wp_before)
        # A save without the field keeps the choice; the audit log has each change.
        self.assertEqual(self.save(jobs, person=f'employee:{card}', phone='555-0102').status_code, 302)
        self.assertEqual(self.roles_on_clover('MD', md_id), ['Server'])
        from rfone_data_store import access_profiles as profiles
        with self.factory() as db:
            choices = [(e.details['company_id'], e.details['role_id']) for e in db.scalars(
                select(profiles.ProfileEvent).where(profiles.ProfileEvent.action == 'CLOVER_ROLE_CHOICE').order_by(profiles.ProfileEvent.id))]
        md_c, wp_c = self.sites['MD']['company_id'], self.sites['WP']['company_id']
        self.assertEqual(sorted(choices), sorted([(md_c, self.roles['Host']), (wp_c, self.roles['Server']), (md_c, self.roles['Server'])]))
        # A role that is not one of the company's roles cannot be chosen.
        self.assertEqual(self.save([('MD', 'Server'), ('MD', 'Host')], person=f'employee:{card}', clover={'MD': 'Cook'}).status_code, 422)
        # Removing the chosen role clears the choice; with one role left, that role is used.
        self.assertEqual(self.save([('MD', 'Host'), ('WP', 'Server'), ('WP', 'Host')], person=f'employee:{card}').status_code, 302)
        self.assertEqual(self.roles_on_clover('MD', md_id), ['Host'])
        with self.factory() as db:
            member = db.scalar(select(profiles.CompanyMembership).where(profiles.CompanyMembership.employee_id == card,
                profiles.CompanyMembership.company_id == md_c, profiles.CompanyMembership.valid_to.is_(None)))
            self.assertIsNone(member.clover_role_id)

    def test_preview_and_apply_preserve_the_same_roles_per_merchant(self):
        from rfone_data_store import clover_role_sync as sync
        from rfone_data_store.technical.connectors.clover import employee_writer as clover
        self.prepare([(fx.MD_MERCHANT, 'MD-LINK', 'Linked Person', ['Server']),
                      (fx.MD_MERCHANT, 'MD-ADMIN', 'Admin Person', ['Admin']),
                      (fx.WP_MERCHANT, 'WP-LINK', 'Linked Person', ['Admin'])])
        with self.factory() as db:
            card = fx.add_card(db, name='Linked Person', jobs=[(self.sites['MD'], self.roles['Host']),
                (self.sites['WP'], self.roles['Server'])],
                clover=[(self.sites['MD'], 'MD-LINK'), (self.sites['WP'], 'WP-LINK')])
            fx.add_card(db, name='Admin Person', jobs=[(self.sites['MD'], self.roles['Host'])],
                        clover=[(self.sites['MD'], 'MD-ADMIN')])
            db.commit()
            site = hire_flow.site(db, self.sites['MD']['restaurant_id'])
            writer = clover.get_writer(fx.MD_MERCHANT)
            before = self.data()
            preview = sync.site_report(db, site, writer, apply=False)
            self.assertEqual(self.data(), before)
            planned = next(p for p in preview.people if p['clover_id'] == 'MD-LINK')
            self.assertEqual(planned['removed'], ['Server'])
            self.assertEqual(planned['added'], ['Host'])
            self.assertEqual(planned['preserved'], [])
            kept = next(p for p in preview.people if p['clover_id'] == 'MD-ADMIN')
            self.assertEqual((kept['state'], kept['after'], kept['removed'], kept['rule']), ('TO_UPDATE', ['Host'], ['Admin'], 'SINGLE'))
            applied = sync.site_report(db, site, writer, apply=True)
            for clover_id in ('MD-LINK', 'MD-ADMIN'):
                planned_person = next(p for p in preview.people if p['clover_id'] == clover_id)
                actual = next(p for p in applied.people if p['clover_id'] == clover_id)
                for key in ('added', 'removed', 'preserved', 'after'):
                    self.assertEqual(actual[key], planned_person[key], (clover_id, key))
            self.assertEqual(self.roles_on_clover('MD', 'MD-LINK'), ['Host'])
            self.assertEqual(self.roles_on_clover('MD', 'MD-ADMIN'), ['Host'])
            self.assertEqual(self.data()['merchants'][fx.WP_MERCHANT], before['merchants'][fx.WP_MERCHANT])
            unchanged = sync.site_report(db, site, writer, apply=False)
            person = next(p for p in unchanged.people if p['clover_id'] == 'MD-LINK')
            self.assertEqual(person['state'], 'UNCHANGED')

    def test_preview_compares_role_ids_and_recovers_existing_custom_id_without_creation(self):
        from rfone_data_store import clover_role_sync as sync
        from rfone_data_store.technical.connectors.clover import employee_writer as clover
        self.prepare([(fx.MD_MERCHANT, 'E1', 'Linked', ['Server']),
                      (fx.MD_MERCHANT, 'E2', 'Recovered', ['Server'])])
        with self.factory() as db:
            fx.add_card(db, name='Linked', jobs=[(self.sites['MD'], self.roles['Server'])],
                        clover=[(self.sites['MD'], 'E1')])
            recovered = fx.add_card(db, name='Recovered', jobs=[(self.sites['MD'], self.roles['Host'])])
            gm = fx.add_card(db, name='New GM', jobs=[(self.sites['MD'], self.roles['General Manager'])])
            db.commit()
            data = self.data()
            md = data['merchants'][fx.MD_MERCHANT]
            next(r for r in md['roles'] if r['name'] == 'Server')['name'] = 'server'
            md['employees']['E2']['customId'] = f'RF1-{recovered.id}'
            Path(self.clover_file).write_text(json.dumps(data))
            site = hire_flow.site(db, self.sites['MD']['restaurant_id'])
            writer = clover.get_writer(fx.MD_MERCHANT)
            plan = sync.site_report(db, site, writer, apply=False)
            self.assertEqual(self.data(), data)
            self.assertFalse(self.links(recovered.id))
            people = {p['name']: p for p in plan.people}
            self.assertEqual(people['Linked']['state'], 'UNCHANGED')
            self.assertEqual(people['Linked']['removed'], [])
            self.assertEqual(people['Linked']['added'], [])
            self.assertEqual(people['Recovered']['state'], 'TO_LINK')
            self.assertEqual(people['Recovered']['clover_id'], 'E2')
            self.assertEqual(people['Recovered']['removed'], ['server'])
            self.assertEqual(people['Recovered']['added'], ['Host'])
            self.assertEqual(people['Recovered']['preserved'], [])
            self.assertEqual(people['New GM']['after'], ['Admin'])
            result = sync.site_report(db, site, writer, apply=True)
            db.commit()
            applied = {p['name']: p for p in result.people}
            self.assertEqual(applied['Recovered']['state'], 'LINKED')
            self.assertEqual(applied['New GM']['state'], 'CREATED')
            for name in ('Linked', 'Recovered', 'New GM'):
                for key in ('added', 'removed', 'preserved', 'after'):
                    self.assertEqual(people[name][key], applied[name][key], (name, key))
            self.assertEqual(self.links(recovered.id), {fx.MD_MERCHANT: 'E2'})
            self.assertEqual(len(self.employees('MD')), 3)

    def test_incomplete_http_read_does_not_send_replacement_roles(self):
        from rfone_data_store import clover_role_sync as sync
        from rfone_data_store.technical.connectors.clover import employee_writer as clover
        from test_clover_employee_writer import Session, Response
        self.prepare()
        with self.factory() as db:
            person = fx.add_card(db, name='Linked', jobs=[(self.sites['MD'], self.roles['Server'])],
                                 clover=[(self.sites['MD'], 'E1')])
            db.commit()
            http = Session(get={'/employees/E1': Response(200, {'id': 'E1', 'name': 'Linked'})})
            writer = clover.HttpCloverEmployeeWriter(merchant_id=fx.MD_MERCHANT, token='fake', mode='sandbox', session=http)
            state, detail = sync.sync_person(db, person.id, hire_flow.site(db, self.sites['MD']['restaurant_id']), writer)
            self.assertEqual(state, 'FAILED')
            self.assertFalse(any(c[0] == 'POST' for c in http.calls))
            self.assertNotIn('preserved', detail)

    def test_post_download_alignment_same_id_two_sites_and_retry_creation(self):
        from rfone_data_store import clover_role_sync as sync
        shared = 'SHARED-ID'
        self.prepare([(fx.MD_MERCHANT, shared, 'Shared Person', ['Host']),
                      (fx.WP_MERCHANT, shared, 'Shared Person', ['Server'])])
        with self.factory() as db:
            person = fx.add_card(db, name='Shared Person',
                jobs=[(self.sites['MD'], self.roles['Server']), (self.sites['WP'], self.roles['Host'])],
                clover=[(self.sites['MD'], shared), (self.sites['WP'], shared)])
            new = fx.add_card(db, name='Registry only', jobs=[(self.sites['MD'], self.roles['Server'])])
            person_id, new_id = person.id, new.id
            db.commit()
            md = hire_flow.site(db, self.sites['MD']['restaurant_id'])
            wp = hire_flow.site(db, self.sites['WP']['restaurant_id'])
            result = sync.align_after_download(db, md.location_id, md.merchant_id)
            self.assertIn('DONE=1', result)
            self.assertIn('CREATED=1', result)
            self.assertEqual(self.roles_on_clover('MD', shared), ['Server'])
            self.assertEqual(self.roles_on_clover('WP', shared), ['Server'])
            self.assertEqual(self.links(person_id), {fx.MD_MERCHANT: shared, fx.WP_MERCHANT: shared})
            new_links = self.links(new_id)
            self.assertEqual(set(new_links), {fx.MD_MERCHANT})
            result = sync.align_after_download(db, md.location_id, md.merchant_id)
            self.assertIn('UNCHANGED=2', result)
            self.assertEqual(self.links(new_id), new_links)
            self.assertEqual(len(self.employees('MD')), 2)
            self.assertIn('DONE=1', sync.align_after_download(db, wp.location_id, wp.merchant_id))
            self.assertEqual(self.roles_on_clover('WP', shared), ['Host'])

    def test_wrong_id_before_update_never_writes(self):
        from rfone_data_store import clover_role_sync as sync
        from rfone_data_store.technical.connectors.clover import employee_writer as clover
        from test_clover_employee_writer import Session, Response
        self.prepare()
        with self.factory() as db:
            person = fx.add_card(db, name='Linked', jobs=[(self.sites['MD'], self.roles['Server'])],
                                 clover=[(self.sites['MD'], 'E1')])
            person_id = person.id
            db.commit()
            http = Session(get={'/employees/E1': Response(200, {'id': 'WRONG', 'name': 'Linked', 'roles': {'elements': []}})})
            writer = clover.HttpCloverEmployeeWriter(merchant_id=fx.MD_MERCHANT, token='fake', mode='sandbox', session=http)
            state, detail = sync.sync_person(db, person_id, hire_flow.site(db, self.sites['MD']['restaurant_id']), writer)
            self.assertEqual(state, 'VERIFY')
            self.assertFalse(any(c[0] == 'POST' for c in http.calls))
            self.assertEqual(self.links(person_id), {fx.MD_MERCHANT: 'E1'})

    def test_general_manager_mapping_then_registry_replaces_it(self):
        self.prepare()
        self.save([('MD', 'General Manager')])
        card = self.card('New Person')
        md_id = self.links(card)[fx.MD_MERCHANT]
        self.assertEqual(self.roles_on_clover('MD', md_id), ['Admin'])
        self.save([('MD', 'Server')], person=f'employee:{card}')
        self.assertEqual(self.roles_on_clover('MD', md_id), ['Server'])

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
