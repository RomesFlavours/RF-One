"""Explicit Registry correction; isolated SQLite and local Clover only."""
import json
import unittest
from sqlalchemy import select
import test_registry_immediate_clover as fixture
import hire_flow_fixture as fx
from rfone_data_store import models as m, hire_flow as hf, clover_role_sync as sync
from rfone_data_store.technical.connectors.clover import employee_writer as clover


class Correction(unittest.TestCase):
    setUp = fixture.RegistryImmediateCloverTest.setUp
    tearDown = fixture.RegistryImmediateCloverTest.tearDown
    prepare = fixture.RegistryImmediateCloverTest.prepare
    data = fixture.RegistryImmediateCloverTest.data
    roles_on_clover = fixture.RegistryImmediateCloverTest.roles_on_clover
    set_clover_role = fixture.RegistryImmediateCloverTest.set_clover_role

    def seed(self, initial='Server'):
        self.prepare([(fx.MD_MERCHANT,'MD1','Example',['Server']), (fx.WP_MERCHANT,'WP1','Example',['Host'])])
        self.md, self.wp = self.sites['MD'], self.sites['WP']
        with self.factory() as db:
            jobs = [(self.wp,self.roles['Host'])]
            if initial:
                jobs.append((self.md,self.roles[initial]))
            card = fx.add_card(db,name='Example', jobs=jobs, clover=[(self.md,'MD1'),(self.wp,'WP1')])
            self.card=card.id
            entry=hf.HireFlowEntry(restaurant_id=self.md['restaurant_id'],planned_role_id=self.roles['Server'],
                                  created_by_id=self.admin,name='Example')
            db.add(entry)
            db.flush()
            hf.attach_card(db,entry,card.id,self.admin)
            db.commit()

    def submit(self, extra=()):
        return self.client.post('/admin/roles',data={'person':f'employee:{self.card}','name':'Example',
            'csrf_token':'token','tab':'people','action':'person_save',
            'company_ids':[str(self.md['company_id']),str(self.wp['company_id'])],
            'person_roles':json.dumps([dict(company_id=self.md['company_id'],role_id='TRAINEE', planned_role_id=self.roles['Server']),
                dict(company_id=self.wp['company_id'],role_id=self.roles['Host']),*extra])})

    def test_correct_then_hire(self):
        self.seed()
        before=self.data()['merchants'][fx.WP_MERCHANT]
        self.assertEqual(self.submit().status_code,302)
        self.assertEqual(self.roles_on_clover('MD','MD1'),['Trainee'])
        self.assertEqual(self.data()['merchants'][fx.WP_MERCHANT],before)
        self.assertEqual(list(self.data()['merchants'][fx.MD_MERCHANT]['employees']),['MD1'])
        page=self.client.get('/admin/roles?tab=people')
        self.assertIn('Trainee · MD',page.text)
        with self.factory() as db:
            site=hf.site(db,self.md['restaurant_id'])
            entry=hf.entry_for_card(db,self.card)
            self.assertEqual(entry.status,hf.S_TRAINEE)
            self.assertEqual(sync.registry_roles(db,self.card,site.company_id),[])
            self.assertEqual(sync.registry_roles(db,self.card,self.wp['company_id']),['Host'])
            self.assertEqual(entry.planned_role_id,self.roles['Server'])
            self.assertEqual(entry.clover_employee_id,'MD1')
            hf.confirm_hire(db,entry,actor=db.get(m.RFOneAccount,self.admin))
            db.commit()
            self.assertEqual(hf.clover_hire(db,entry,actor_id=self.admin),hf.DONE)
            db.commit()
            self.assertEqual(sync.registry_roles(db,self.card,site.company_id),['Server'])
        self.assertEqual(self.roles_on_clover('MD','MD1'),['Server'])
        self.assertEqual(self.data()['merchants'][fx.WP_MERCHANT],before)
        self.assertEqual(self.submit().status_code,422)
        self.assertEqual(self.roles_on_clover('MD','MD1'),['Server'])

    def test_already_only_on_clover_and_preview(self):
        self.seed(None)
        self.assertEqual(self.submit().status_code,302)
        self.set_clover_role('MD','MD1','Server')
        with self.factory() as db:
            site=hf.site(db,self.md['restaurant_id'])
            writer=clover.get_writer(fx.MD_MERCHANT)
            preview=sync.site_report(db,site,writer)
            row=next(r for r in preview.people if r['card']==self.card)
            self.assertEqual(row['after'],['Trainee'])
            self.assertEqual(self.roles_on_clover('MD','MD1'),['Server'])
            sync.site_report(db,site,writer,apply=True)
            self.assertEqual(self.roles_on_clover('MD','MD1'),['Trainee'])

    def test_mixed_and_ambiguous_rejected(self):
        self.seed()
        self.assertEqual(self.submit([dict(company_id=self.md['company_id'],role_id=self.roles['Host'])]).status_code,422)
        with self.factory() as db:
            db.add(m.EmployeeCloverLink(employee_id=self.card,location_id=self.md['location_id'],
                merchant_id=fx.MD_MERCHANT,external_employee_id='MD2',state='PRESENT'))
            db.commit()
        self.assertEqual(self.submit().status_code,422)
        self.assertEqual(self.roles_on_clover('MD','MD1'),['Server'])

    def test_linked_student_without_hire_entry(self):
        import training_integration
        self.seed()
        with self.factory() as db:
            db.delete(hf.entry_for_card(db,self.card))
            account, _ = training_integration.create_student_via_rf_one(db,username='TestLearner',
                display_name='Training Example',password='Fixture-Only-773',email='testlearner@example.invalid')
            hf.link_account_to_card(db,account_id=account.id,employee_id=self.card,actor_id=self.admin)
            db.commit()
        self.assertEqual(self.submit().status_code,302)
        self.assertEqual(self.roles_on_clover('MD','MD1'),['Trainee'])
        with self.factory() as db:
            entry=hf.entry_for_card(db,self.card)
            self.assertEqual(entry.status,hf.S_TRAINEE)
            self.assertEqual(entry.planned_role_id,self.roles['Server'])

    def test_protected_role_is_not_replaced(self):
        self.seed()
        self.set_clover_role('MD','MD1','Admin')
        self.assertEqual(self.submit().status_code,302)
        self.assertEqual(self.roles_on_clover('MD','MD1'),['Admin'])
