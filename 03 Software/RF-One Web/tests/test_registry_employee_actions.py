"""Exercise the Registry commands with Training's disposable database and Clover simulator."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from flask import Flask, abort, request
from jinja2 import ChoiceLoader, DictLoader
from sqlalchemy import select, text

import test_hire_flow_http as flow
from rfone_data_store import models as m, access_profiles as profiles, employee_directory as directory
from rfone_data_store.training import service, continuous
from rfone_data_store.technical import account_email
from role_profile_routes import register_role_profile_routes
import training_integration as integration


def registry_app(factory, actor_id, secret):
    app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'templates'))
    app.secret_key = secret
    app.testing = True
    app.jinja_loader = ChoiceLoader([DictLoader({
        'base.html': '{% block content %}{% endblock %}',
        '_nav_macros.html': '{% macro breadcrumb(items) %}{% endmacro %}',
    }), app.jinja_loader])
    app.jinja_env.globals['csrf_token'] = lambda: 'token'
    app.add_url_rule('/', 'home', lambda: 'Home')
    app.add_url_rule('/account/<int:account_id>', 'admin_account_access', lambda account_id: 'Access')
    app.add_url_rule('/account/<int:account_id>/edit', 'admin_account_edit', lambda account_id: 'Edit')

    def csrf():
        if request.form.get('csrf_token') != 'token':
            abort(400)
    register_role_profile_routes(app, SessionFactory=factory, require_admin=lambda fn: fn,
        load_current_account=lambda db: db.get(m.RFOneAccount, actor_id()), require_csrf=csrf, domains=[])
    return app


def activate_student(case, student_client, body):
    activation = '/training/activation'
    link = re.search(r'/training/activation/[\w-]+', body)[0]
    student_client.get(link)
    for step in ['credentials', 'password']:
        token = flow.CSRF_RE.search(student_client.get(activation).text)[1]
        password = re.search(r'Initial password: (\S+)', body)[1] if step == 'credentials' else 'PersonalExample123'
        result = student_client.post(activation, data=dict(step=step, csrf_token=token,
            username=re.search(r'Username: (\S+)', body)[1], password=password, password_confirm=password))
        case.assertEqual(result.status_code, 302)
    return password


class EmployeeActions(unittest.TestCase):
    def setUp(self):
        self.flow = flow.HireFlowHttpTest()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.factory = self.flow.factory
        self.actor = self.flow.owner_id
        self.email = 'direct@example.invalid'
        with self.factory() as db:
            service.ensure_pills_seeded(db)
            self.ids = [p.id for p in service.list_all_pills(db)]
            sites = [site['company_id'] for site in self.flow.sites.values()]
            card = profiles.create_profile_person(db, name='Direct Example', email=self.email,
                company_ids=sites, assignments=[], actor=self.actor)
            for member in db.scalars(select(profiles.CompanyMembership).where(
                    profiles.CompanyMembership.employee_id == card.id)):
                profiles.assign_role(db, membership_id=member.id, role_id=self.flow.roles['Host'],
                                     area_id=self.flow.areas['FOH-Front of the House'], actor=self.actor)
            self.eid = card.id
            self.login = profiles.ensure_profile_account(db, f'employee:{card.id}').id
            db.commit()
        self.client = registry_app(self.factory, lambda: self.actor, self.flow.app.secret_key).test_client()

    def path(self, action):
        return f'/admin/roles/employees/{self.eid}/{action}'

    def post(self, action, **data):
        return self.client.post(self.path(action), data=dict(csrf_token='token', **data))

    def preview(self):
        page = self.client.get(self.path('delete')).get_data(as_text=True)
        match = re.search('name="review" value="([^"]+)"', page)
        self.assertIsNotNone(match, page)
        return match[1]

    def test_direct_multisite_history_delivery_and_retry(self):
        before = self.flow.clover()
        self.assertEqual(self.client.get(self.path('courses')).status_code, 200)
        original_roles = self.flow.open_roles(self.eid)
        self.assertEqual(len(original_roles), 2)
        with self.factory() as db:
            db.add(profiles.RolePermission(role_id=self.flow.roles['Host'], domain_code='TRAINING',
                                           role_code='student', scope='ALL'))
            db.commit()
        context = profiles.company_context.set(self.flow.sites['WP']['company_id'])
        try:
            self.post('courses', course=self.ids[:2])
        finally:
            profiles.company_context.reset(context)
        self.assertEqual(len(self.flow.mails), 1)
        body = self.flow.mails[0]['text_body']
        student_client = self.flow.app.test_client()
        password = activate_student(self, student_client, body)
        home = student_client.get('/training')
        self.assertEqual(home.status_code, 200, home.location)
        with self.factory() as db:
            account, student = continuous.linked_identities(db, self.eid)
            self.assertEqual(account.id, self.login)
            self.assertEqual(integration.check_training_authorization(db, account).training_account.id, student.id)
            assigned = service.student_assignments(db, student.id)
            self.assertEqual(len(assigned), 2)
            from markupsafe import escape
            for item in assigned:
                self.assertIn(escape(item.pill.title), home.text)
            service.mark_assignment_opened(db, assigned[0])
            attempt = service.record_final_attempt(db, assignment=assigned[0], answers={}, submission_token='test')
            original = (student.id, assigned[0].id, attempt.id)
            db.commit()
        self.post('courses', course=self.ids[:2])
        self.assertEqual(len(self.flow.mails), 1)
        with patch.object(account_email, 'send_email', side_effect=account_email.EmailSendError('offline')):
            self.post('courses', course=self.ids[:3])
        with self.client.session_transaction() as session:
            self.assertIn('not delivered', session['_flashes'][-1][1])
        self.client.post(self.path('courses'), data=dict(csrf_token='token', action='resend'))
        self.assertEqual(len(self.flow.mails), 2)
        self.assertEqual(student_client.get(f'/training/attempts/{original[2]}').status_code, 200)
        self.assertIn('Last score', student_client.get('/training').text)
        with self.factory() as db:
            account, student = continuous.linked_identities(db, self.eid)
            self.assertEqual(len(service.student_assignments(db, student.id)), 3)
            retry = self.flow.mails[-1]['text_body']
            self.assertIn(db.get(m.TrainingPill, self.ids[2]).title, retry)
            self.assertNotIn(db.get(m.TrainingPill, self.ids[0]).title, retry)
            self.assertEqual(student.id, original[0])
            self.assertEqual(service.latest_attempt_for_assignment(db, original[1]).id, original[2])
            self.assertEqual(len(profiles.company_ids_for_account(db, account.id)), 2)
            self.assertIsNone(db.scalar(select(flow.hf.HireFlowEntry)))
            self.assertIsNone(db.scalar(select(m.CandidatePerson)))
        self.assertEqual(before, self.flow.clover())
        self.assertEqual(original_roles, self.flow.open_roles(self.eid))
        roster = self.flow.client.get('/training/manage/students?q=direct').text
        self.assertIn('Direct Example', roster)
        self.assertNotIn('>Start hire record</a>', roster)
        self.assertIn('>Employee</span>', roster)
        fresh = self.flow.app.test_client()
        login = '/training/access'
        token = flow.CSRF_RE.search(fresh.get(login).text)[1]
        response = fresh.post(login, data=dict(csrf_token=token, username=account.username, password=password))
        self.assertEqual(response.status_code, 302)
        page = self.client.get(self.path('delete')).text
        self.assertIn('Training student profiles', page)
        self.assertIn('RF-One user account', page)

    def test_after_selection_activation_and_hire(self):
        email = 'hire@example.invalid'
        entry, _ = self.flow._new_entry('WP', self.flow.wp_job, email, 'Hire', 'Example')
        self.eid = entry.employee_id
        before = self.flow.clover(), self.flow.open_roles(self.eid), self.flow.student_id(email)
        self.post('courses', course=self.ids[:1])
        with self.factory() as db:
            account, student = continuous.linked_identities(db, self.eid)
            self.assertIsNotNone(service.find_latest_assignment_for_pill(db, student_account_id=student.id, pill_id=self.ids[0]))
            self.assertEqual(db.get(flow.hf.HireFlowEntry, entry.id).status, 'EMPLOYEE')
        self.assertEqual(before, (self.flow.clover(), self.flow.open_roles(self.eid), self.flow.student_id(email)))
        self.assertEqual(len(self.flow.invitations(email)), 1)
        self.assertIn('/training/access', self.flow.mails[-1]['text_body'])
        self.assertIn('Hire flow entries', self.client.get(self.path('delete')).text)

    def test_no_account_and_no_duplicate_email(self):
        with self.factory() as db:
            card = directory.create_person(db, display_name='Bare Card', email='bare@example.invalid')
            self.eid = card.id
            db.commit()
        self.post('courses', course=self.ids[:1])
        with self.factory() as db:
            self.assertIsNotNone(continuous.linked_identities(db, self.eid)[1])
            self.eid = directory.create_person(db, display_name='Another Card', email='bare@example.invalid').id
            db.commit()
        self.post('courses', course=self.ids[:1])
        with self.factory() as db:
            self.assertEqual(continuous.linked_identities(db, self.eid), (None, None))

    def test_review_cancel_confirm_and_audit(self):
        before = self.flow.clover()
        token = self.preview()
        self.assertEqual(self.client.get('/admin/roles').status_code, 200)
        self.assertEqual(self.post('delete', review=token).status_code, 400)
        self.assertEqual(self.post('delete', review=token+'bad', confirm='delete').status_code, 400)
        self.assertEqual(self.post('delete', review=token, confirm='delete').status_code, 302)
        with self.factory() as db:
            self.assertIsNone(db.get(m.Employee, self.eid))
            self.assertIsNone(db.get(m.RFOneAccount, self.login))
            self.assertFalse(db.execute(text('pragma foreign_key_check')).all())
            audit = db.scalar(select(m.EmployeeDirectoryEvent).where(m.EmployeeDirectoryEvent.action == 'RF1_DELETE'))
            self.assertEqual(audit.account_id, self.actor)
            self.assertEqual(len(audit.details['companies']), 2)
        self.assertEqual(before, self.flow.clover())

    def test_new_work_and_unmapped_cascade_block_confirmation(self):
        token = self.preview()
        with self.factory() as db:
            db.add(m.Shift(employee_id=self.eid, clock_in=datetime.now(timezone.utc)))
            db.add(m.EmployeeCompensationTerm(employee_id=self.eid, function_label='Host',
                compensation_basis='HOURLY', hourly_rate_minor=1500, valid_from=datetime.now(timezone.utc)))
            db.add(m.EmployeeExternalPaymentAccount(employee_id=self.eid, provider='MERCURY',
                provider_recipient_id='test-only', is_active=False))
            for name in ['test_payroll', 'test_accounting', 'test_tips']:
                db.execute(text(f'create table {name}(employee_id integer references employees(id) on delete cascade)'))
                db.execute(text(f'insert into {name} values (:id)'), dict(id=self.eid))
            db.commit()
        self.post('delete', review=token, confirm='delete')
        page = self.client.get(self.path('delete')).text
        for reason in ['Shifts', 'Test payroll', 'Test accounting', 'Test tips',
                       'Employee compensation terms', 'Employee external payment accounts']:
            self.assertIn(reason, page)
        self.assertNotIn('name="review"', page)

    def test_indirect_student_link_preserves_history_and_real_login(self):
        from rfone_data_store import student_registry
        with self.factory() as db:
            account, student = integration.create_student_via_rf_one(db, username='returning',
                display_name='Returning Student', password='ExistingPassword123', email='existing@example.invalid')
            account.email_verified_at = datetime.now(timezone.utc)
            db.delete(integration.get_link_for_rfone_account(db, account.id))
            db.flush()
            directory.link_context(db, employee_id=self.eid, kind='RFONE_ACCOUNT',
                                   target_id=account.id, account_id=self.actor)
            identity = (account.id, account.password_hash, student.id)
            self.assertIsNotNone(db.get(student_registry.TrainingPersonLink, student.id))
            db.commit()
        self.post('courses', course=self.ids[:1])
        with self.factory() as db:
            account, student = continuous.linked_identities(db, self.eid)
            self.assertEqual((account.id, account.password_hash, student.id), identity)
            self.assertEqual(len(service.student_assignments(db, student.id)), 1)
            self.assertEqual(db.get(m.RFOneAccount, self.login).status, 'INACTIVE')

    def test_closed_site_blocks_deletion_and_invalid_course_rolls_back(self):
        self.post('courses', course=[self.ids[0], 999999])
        with self.factory() as db:
            self.assertTrue(profiles.unused_employee_login(db.get(m.RFOneAccount, self.login)))
            member = db.scalar(select(profiles.CompanyMembership).where(profiles.CompanyMembership.employee_id == self.eid))
            member.valid_to = datetime.now(timezone.utc)
            db.commit()
        self.assertIn('Company or role history', self.client.get(self.path('delete')).text)

    def test_rollback_after_child_removal(self):
        token = self.preview()
        with self.factory() as db:
            db.execute(text("CREATE TRIGGER refuse BEFORE DELETE ON employees BEGIN SELECT RAISE(ABORT, 'fail'); END"))
            db.commit()
        self.post('delete', review=token, confirm='delete')
        with self.factory() as db:
            self.assertIsNotNone(db.get(m.RFOneAccount, self.login))
            self.assertIsNotNone(db.get(m.Employee, self.eid))
            self.assertIsNone(db.scalar(select(m.EmployeeDirectoryEvent).where(m.EmployeeDirectoryEvent.action == 'RF1_DELETE')))
            self.assertEqual(len(list(db.scalars(select(profiles.CompanyMembership).where(
                profiles.CompanyMembership.employee_id == self.eid)))), 2)

    def test_real_account_without_training_and_suspended_account(self):
        from rfone_data_store import rfone_account_service as accounts
        with self.factory() as db:
            active = accounts.create_account(db, username='existing', display_name='Existing Login',
                email='existing@example.invalid', password='OriginalCredentials1', status='ACTIVE', is_admin=False)
            active.email_verified_at = datetime.now(timezone.utc)
            card = directory.create_person(db, display_name=active.display_name)
            directory.link_context(db, employee_id=card.id, kind='RFONE_ACCOUNT',
                                   target_id=active.id, account_id=self.actor)
            self.eid, original = card.id, (active.id, active.password_hash)
            db.commit()
        self.post('courses', course=self.ids[:1])
        self.assertIn('/training/access', self.flow.mails[-1]['text_body'])
        with self.factory() as db:
            account, student = continuous.linked_identities(db, self.eid)
            self.assertEqual((account.id, account.password_hash), original)
            account.status = 'INACTIVE'
            db.commit()
        self.post('courses', course=self.ids[1:2])
        with self.factory() as db:
            account, student = continuous.linked_identities(db, self.eid)
            self.assertEqual(account.status, 'INACTIVE')
            self.assertEqual(len(service.student_assignments(db, student.id)), 1)

    def test_registry_actions_follow_trainer_authorization(self):
        page = self.client.get('/admin/roles?tab=people')
        self.assertEqual(page.status_code, 200)
        self.assertIn('>Assign Courses</a>', page.text)
        self.assertIn('>Delete Employee</a>', page.text)
        self.assertIn('>Dismiss person</button>', page.text)
        with self.factory() as db:
            grant = db.scalar(select(m.RFOneAccountDomainAccess).where(
                m.RFOneAccountDomainAccess.account_id == self.actor, m.RFOneAccountDomainAccess.domain_code == 'TRAINING'))
            grant.enabled = False
            db.commit()
        self.assertNotIn('>Assign Courses</a>', self.client.get('/admin/roles?tab=people').text)
        self.assertEqual(self.post('courses', course=self.ids[:1]).status_code, 403)

    def test_backend_permissions_and_csrf(self):
        token = self.preview()
        self.assertEqual(self.client.post(self.path('delete')).status_code, 400)
        with self.factory() as db:
            admin = db.get(m.RFOneAccount, self.actor)
            admin.is_admin = admin.is_owner = False
            db.commit()
        self.assertEqual(self.client.get(self.path('delete')).status_code, 403)
        self.assertEqual(self.post('delete', review=token, confirm='delete').status_code, 403)
        self.actor = self.login
        self.assertEqual(self.post('delete', review=token, confirm='delete').status_code, 403)
        self.assertEqual(self.post('courses', course=self.ids[:1]).status_code, 403)

    def test_trainer_takes_personal_quiz_without_losing_workspace(self):
        with self.factory() as db:
            actor = db.get(m.RFOneAccount, self.actor)
            actor.email_verified_at = datetime.now(timezone.utc)
            card = directory.create_person(db, display_name='Instructor Example')
            directory.link_context(db, employee_id=card.id, kind='RFONE_ACCOUNT',
                                   target_id=actor.id, account_id=actor.id)
            self.eid = card.id
            trainer = integration.check_training_authorization(db, actor).training_account
            identity = trainer.id, actor.password_hash
            pill = next(p for p in service.list_all_pills(db) if p.slug != 'visual-menu'
                        and not db.get(m.TrainingCourse, p.id))
            db.commit()
        self.post('courses', course=pill.id)
        self.assertEqual(len(self.flow.mails), 1)
        with self.factory() as db:
            account, student = continuous.linked_identities(db, self.eid)
            self.assertEqual(identity, (student.id, account.password_hash))
            self.assertEqual(student.role, 'trainer')
            self.assertEqual(integration.check_training_authorization(db, account).training_account.role, 'trainer')
            assignment, = service.student_assignments(db, student.id)
        client = self.flow.client
        self.assertIn('My courses', client.get('/training/manage/students').text)
        self.assertIn('Back to trainer workspace', client.get('/training?personal=1').text)
        path = f'/training/assignments/{assignment.id}'
        self.assertEqual(client.get(path).status_code, 200)
        quiz = path + '/final-quiz'
        page = client.get(quiz)
        response = client.post(quiz, data=dict(csrf_token=flow.CSRF_RE.search(page.text)[1],
                                               submission_token='trainer-attempt'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.get(response.location).status_code, 200)
        self.assertEqual(client.get('/training/manage/students').status_code, 200)
        with self.factory() as db:
            self.assertIsNotNone(service.latest_attempt_for_assignment(db, assignment.id))

    def test_unlinked_trainer_keeps_training_authority(self):
        from rfone_data_store import rfone_account_service as accounts
        with self.factory() as db:
            account = accounts.create_account(db, username='instructor', display_name='Instructor Example',
                email='trainer@example.invalid', password='OriginalCredentials1', status='ACTIVE', is_admin=False)
            accounts.set_domain_access(db, account_id=account.id, domain_code='TRAINING',
                                       enabled=True, role_code='trainer')
            card = directory.create_person(db, display_name=account.display_name)
            directory.link_context(db, employee_id=card.id, kind='RFONE_ACCOUNT',
                                   target_id=account.id, account_id=self.actor)
            self.eid = card.id
            db.commit()
        self.post('courses', course=self.ids[:1])
        with self.factory() as db:
            account, trainer = continuous.linked_identities(db, self.eid)
            self.assertEqual(trainer.role, 'trainer')
            self.assertEqual(integration.check_training_authorization(db, account).training_account.role, 'trainer')
            self.assertEqual(len(service.student_assignments(db, trainer.id)), 1)

    def test_group_personal_delivery_partial_failure_and_retry(self):
        path = '/admin/roles/employees/courses'
        with self.factory() as db:
            other = directory.create_person(db, display_name='Second Example', email='second@example.invalid').id
            db.commit()
        form = dict(csrf_token='token', employee=[self.eid, other, self.eid, 999999])
        self.assertEqual(self.client.post(path).status_code, 400)
        self.assertIn('Second Example', self.client.post(path, data=form).text)
        form.update(course=self.ids[:2], action='assign')
        def deliver(**mail):
            if mail['to_address'] == self.email:
                raise account_email.EmailSendError('offline')
            self.flow.mails.append(mail)
        with patch.object(account_email, 'send_email', side_effect=deliver) as send:
            page = self.client.post(path, data=form)
            self.assertEqual(send.call_count, 2)
        self.assertIn('Resend instructions to Direct Example', page.text)
        self.assertIn('Employee no longer available', page.text)
        self.assertIn('Instructions sent', page.text)
        self.assertEqual(self.flow.mails[0]['to_address'], 'second@example.invalid')
        self.assertNotIn(self.email, self.flow.mails[0]['text_body'])
        self.client.post(path, data=form)
        self.assertEqual(len(self.flow.mails), 1)
        form.update(action='resend', employee=self.eid)
        self.assertIn('not delivered', self.client.post(path, data=form).text)
        # Advance the synthetic code past RF-One's existing resend cooldown.
        with self.factory() as db:
            code = db.scalar(select(m.RFOneAccountVerificationCode).where(
                m.RFOneAccountVerificationCode.account_id == self.login))
            code.created_at -= timedelta(minutes=2)
            db.commit()
        retry = self.client.post(path, data=form, headers={'Accept': 'application/json'})
        self.assertIn('Instructions sent', retry.json['message'])
        self.assertFalse(retry.json['retry'])
        self.assertEqual(len(self.flow.mails), 2)
        self.assertEqual(self.flow.mails[-1]['to_address'], self.email)
        with self.factory() as db:
            for eid in (self.eid, other):
                account, student = continuous.linked_identities(db, eid)
                assignments = service.student_assignments(db, student.id)
                self.assertEqual(len(assignments), 2)
                for item in assignments:
                    for mail in self.flow.mails:
                        self.assertIn(item.pill.title, mail['text_body'])
        with self.factory() as db:
            admin = db.get(m.RFOneAccount, self.actor)
            admin.is_admin = admin.is_owner = False
            db.commit()
        self.assertEqual(self.client.post(path, data=form).status_code, 403)
