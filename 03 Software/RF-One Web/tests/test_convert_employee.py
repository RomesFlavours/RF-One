"""Offline regression tests for both directions. Use the disposable hire-flow fixture."""
import unittest
from unittest.mock import patch
from sqlalchemy import select, func
import test_hire_flow_http as flow
import training_integration as integration
import training_hire_confirm as hire
from rfone_data_store import hire_flow as hf, models as m, people_registry as people
from rfone_data_store.training import continuous, workspace as ws


class Conversion(unittest.TestCase):
    csrf = flow.HireFlowHttpTest.csrf

    def setUp(self):
        flow.HireFlowHttpTest.setUp(self)
        with self.factory() as db:
            account, student = integration.create_student_via_rf_one(db, username='DemoAud',
                display_name='Demo Audit', password='Example-Only-772', email='demoaudit@example.invalid')
            self.sid, self.aid = student.id, account.id
            self.pid = hire.person_for(db, account.id)
            self.password = account.password_hash
            db.commit()
        course = patch.object(hire, 'course_status', return_value={self.aid:dict(signed=False,
            complete=False, units_complete=0, units_total=15, checks_done=0, checks_total=9)})
        self.course = course.start()
        self.addCleanup(course.stop)
        self.path = f'/training/manage/students/{self.sid}/confirm-hire'
        self.data = dict(conversion='new', confirm_hire='early',
                         restaurant_id=self.sites['WP']['restaurant_id'], planned_role_id=self.roles['Server'])

    def submit(self, **changes):
        return self.client.post(self.path, data={**self.data, **changes, 'csrf_token':self.csrf()})

    def unchanged(self):
        with self.factory() as db:
            self.assertIsNone(hf.card_for_account(db, self.aid))
            self.assertNotIn('EMPLOYEE', people.company_statuses(db, self.pid))
            self.assertIsNone(db.scalar(select(hf.HireFlowEntry.id)))

    def test_conversion(self):
        self.assertIn('Convert to Employee', self.client.get('/training/manage/students').text)
        page = self.client.get(self.path)
        self.assertEqual(page.text.count('name="confirm_hire"'), 1)
        self.assertNotIn('name="reason"', page.text)
        self.assertIn('Confirm hire without course sign-off', page.text)
        self.assertEqual(self.submit().status_code, 302)
        self.submit()
        with self.factory() as db:
            card = hf.card_for_account(db, self.aid)
            self.assertTrue(card)
            account, student = continuous.linked_identities(db, card)
            self.assertEqual((account.id, student.id, account.password_hash), (self.aid, self.sid, self.password))
            self.assertIn('EMPLOYEE', people.company_statuses(db, self.pid))
            entry = hf.entry_for_card(db, card)
            self.assertEqual(entry.status, 'EMPLOYEE')
            self.assertEqual(entry.planned_role_id, self.roles['Server'])
            self.assertEqual(db.scalar(select(func.count()).select_from(hf.HireFlowEntry)), 1)
            self.assertEqual(db.scalar(select(func.count()).select_from(m.Employee).where(
                m.Employee.display_name=='Demo Audit')), 1)
        self.assertFalse(self.mails)

    def test_invalid_or_legacy(self):
        self.assertIn(self.client.post(self.path, data=self.data).status_code, (400,403))
        for changes in (dict(confirm_hire='signed'), dict(confirm_hire='',reason='Old note'), dict(restaurant_id='999999'),
                        dict(planned_role_id='999999'), dict(conversion='card:1')):
            self.submit(**changes)
            self.unchanged()
        self.client.post(self.path.replace('confirm-hire','release'), data=dict(
            csrf_token=self.csrf(), outcome='hire', reason='Owner reason'))
        self.unchanged()
        with patch.object(hf,'role_area',return_value=None):
            self.submit()
        self.unchanged()
        with self.factory() as db:
            self.assertFalse(db.scalar(select(m.Employee.id).where(m.Employee.display_name=='Demo Audit')))

    def test_match_and_reuse(self):
        with self.factory() as db:
            card = flow.fx.add_card(db, name='Audit Demo', email='demoaudit@example.invalid', jobs=[])
            db.commit()
            cid = card.id
        self.assertIn('Link to Registry card',self.client.get(self.path).text)
        self.submit()
        self.unchanged()
        self.client.post(self.path.replace('confirm-hire','registry-card'),
                         data=dict(csrf_token=self.csrf(), choice=f'card:{cid}'))
        self.course.return_value = {self.aid:dict(signed=True)}
        self.submit(conversion=f'card:{cid}',confirm_hire='signed')
        with self.factory() as db:
            self.assertEqual(hf.card_for_account(db,self.aid),cid)
            self.assertEqual(hf.entry_for_card(db,cid).status,'EMPLOYEE')

    def test_archived(self):
        with self.factory() as db:
            ws.archive_student(db,self.sid,True)
            db.commit()
        self.submit()
        self.unchanged()

    def test_registry_to_training_different_email_same_student(self):
        from test_registry_employee_actions import registry_app
        from rfone_data_store.training import service
        from registry_employee_actions import card_training_destination
        with self.factory() as db:
            service.ensure_pills_seeded(db)
            pill = service.list_all_pills(db)[0].id
            card = flow.fx.add_card(db, name='Audit Demo', email='different@example.invalid', jobs=[])
            cid = card.id
            db.commit()
            with self.assertRaisesRegex(ValueError,'Possible existing student'):
                card_training_destination(db, db.get(m.RFOneAccount,self.owner_id), cid)
        web = registry_app(self.factory,lambda:self.owner_id,self.app.secret_key).test_client()
        result = web.post(f'/admin/roles/employees/{cid}/courses',data=dict(csrf_token='token',course=pill),
                          headers={'Accept':'application/json'})
        self.assertEqual(result.status_code,422)
        self.assertIn('Possible existing student',result.json['error'])
        path = f'/training/manage/students?from_card={cid}'
        self.assertNotIn('name="card" value="new"', self.client.get(path).text)
        for choice in ('new',f'card:{cid}'):
            response = self.client.post(path, data=dict(csrf_token=self.csrf(), action='save', id='',
                first_name='Audit',last_name='Demo',email='different@example.invalid',card=choice))
            self.assertEqual(response.status_code,400)
        self.assertFalse(self.mails)
        with self.factory() as db:
            self.assertEqual(continuous.linked_identities(db,cid),(None,None))
            self.assertEqual(len(ws.roster(db)),1)

    def test_permissions_and_stale_submission(self):
        with patch('training_hire_flow_routes.may_choose_identity',return_value=False):
            self.assertEqual(self.submit().status_code,403)
        self.unchanged()
        with self.factory() as db:
            owner = db.get(m.RFOneAccount,self.owner_id)
            owner.is_owner = False
            owner.is_admin = True
            db.commit()
        self.submit()
        self.unchanged()
