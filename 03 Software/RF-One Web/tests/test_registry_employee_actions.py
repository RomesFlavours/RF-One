"""Exercise the Registry commands with Training's disposable database and Clover simulator."""
from datetime import datetime, timezone
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from flask import Flask, abort, request
from jinja2 import ChoiceLoader, DictLoader
from sqlalchemy import select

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

    def post(self, endpoint, **data):
        return self.client.post(self.path(endpoint), data=dict(csrf_token='token', **data))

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

    def test_historical_training_alone_cannot_be_resent(self):
        with self.factory() as db:
            actor = db.get(m.RFOneAccount, self.actor)
            trainer = integration.check_training_authorization(db, actor).training_account
            account, student, _ = integration.employee_student(
                db, db.get(m.Employee, self.eid), actor, *continuous.linked_identities(db, self.eid))
            need = service.create_need(db, student_account_id=student.id, text='Existing training',
                                       origin='other', created_by_account_id=trainer.id)
            service.assign_pill(db, need_id=need.id, pill_id=self.ids[0], assigned_by_account_id=trainer.id)
            db.commit()
        page = self.client.get(self.path('courses')).text
        self.assertIn('Already assigned', page)
        self.assertNotIn('Resend instructions', page)
        self.post('courses', action='resend')
        self.assertFalse(self.flow.mails)
        self.post('courses', course=self.ids[:2])
        self.assertEqual(len(self.flow.mails), 1)
        self.assertIn('Resend instructions', self.client.get(self.path('courses')).text)

    def assert_activation_blocked(self):
        roles = self.flow.open_roles(self.eid)
        with self.factory() as db:
            accounts = set(db.scalars(select(m.RFOneAccount.id)))
            username = db.get(m.RFOneAccount, self.login).username
        response = self.post('courses', course=self.ids[:1])
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.flow.mails)
        self.assertEqual(roles, self.flow.open_roles(self.eid))
        with self.factory() as db:
            account = db.get(m.RFOneAccount, self.login)
            self.assertEqual((account.status, account.password_hash, account.email, account.session_version),
                             ('INACTIVE', '!', None, 1))
            self.assertEqual(account.username, username)
            self.assertEqual(accounts, set(db.scalars(select(m.RFOneAccount.id))))
            self.assertIsNone(continuous.linked_identities(db, self.eid)[1])
            for site in self.flow.sites.values():
                self.assertEqual(profiles.effective_permissions(db, self.login, company_id=site['company_id']), {})

    def test_inactive_login_with_direct_access(self):
        from rfone_data_store import rfone_account_service as accounts
        for domain, enabled, role in [('BANK', True, None), ('TRAINING', True, 'student'), ('BANK', False, None)]:
            with self.factory() as db:
                accounts.set_domain_access(db, account_id=self.login, domain_code=domain, enabled=enabled, role_code=role)
                db.commit()
            self.assert_activation_blocked()
            with self.factory() as db:
                grant = db.scalar(select(m.RFOneAccountDomainAccess).where(
                    m.RFOneAccountDomainAccess.account_id == self.login,
                    m.RFOneAccountDomainAccess.domain_code == domain))
                self.assertEqual((grant.enabled, grant.role_code), (enabled, role))
                db.delete(grant)
                db.commit()

    def test_inactive_login_with_item_access(self):
        with self.factory() as db:
            db.add(m.RFOneAccountDomainItemAccess(account_id=self.login, domain_code='BANK', item_code='test'))
            db.commit()
        self.assert_activation_blocked()

    def test_inactive_login_linked_to_a_person(self):
        from rfone_data_store import people_registry as people
        with self.factory() as db:
            person = people.create_person(db, db.get(m.RFOneAccount, self.actor), 'Linked Example')
            db.add(people.PersonAccountLink(account_id=self.login, person_id=person.id,
                                           linked_by_id=self.actor, linked_at=datetime.now(timezone.utc)))
            db.commit()
        self.assert_activation_blocked()

    def test_inactive_login_with_access_in_another_company(self):
        with self.factory() as db:
            membership = db.scalar(select(profiles.CompanyMembership).where(
                profiles.CompanyMembership.employee_id == self.eid,
                profiles.CompanyMembership.company_id == self.flow.sites['MD']['company_id']))
            profiles.assign_role(db, membership_id=membership.id, role_id=self.flow.roles['Server'],
                                 area_id=self.flow.areas['FOH-Front of the House'], actor=self.actor)
            db.add(profiles.RolePermission(role_id=self.flow.roles['Server'], domain_code='BANK'))
            db.commit()
        context = profiles.company_context.set(self.flow.sites['WP']['company_id'])
        try:
            self.assert_activation_blocked()
        finally:
            profiles.company_context.reset(context)

    def test_inactive_login_with_inherited_trainer_access(self):
        with self.factory() as db:
            db.add(profiles.RolePermission(role_id=self.flow.roles['Host'], domain_code='TRAINING',
                                           role_code='trainer'))
            db.commit()
        self.assert_activation_blocked()

    def test_invalid_course_rolls_back(self):
        self.post('courses', course=[self.ids[0], 999999])
        with self.factory() as db:
            self.assertTrue(profiles.unused_employee_login(db, db.get(m.RFOneAccount, self.login)))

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

    def test_training_buttons_report_archived_student_without_sending_mail(self):
        from rfone_data_store.training import workspace
        headers = {'Accept': 'application/json'}
        form = dict(action='person_training', person=f'employee:{self.eid}', tab='people', csrf_token='token')
        url = '/admin/roles?tab=people'
        self.assertEqual(self.client.post(url, data=form, headers=headers).json['next'],
                         f'/training/manage/students?from_card={self.eid}')
        self.assertEqual(self.client.get(self.path('courses'), headers=headers).json['next'],
                         self.path('courses'))
        self.post('courses', course=self.ids[:1])
        with self.factory() as db:
            account, student = continuous.linked_identities(db, self.eid)
            workspace.archive_student(db, student.id, True)
            account.status = 'INACTIVE'
            db.commit()
        sent = len(self.flow.mails)
        for response in (self.client.post(url, data=form, headers=headers),
                         self.client.get(self.path('courses'), headers=headers)):
            self.assertEqual(response.status_code, 422)
            self.assertTrue(response.json['archived'])
            self.assertIn('inactive', response.json['error'])
        self.assertEqual(len(self.flow.mails), sent)

    def test_registry_actions_follow_trainer_authorization(self):
        page = self.client.get('/admin/roles?tab=people')
        self.assertEqual(page.status_code, 200)
        self.assertIn('>Assign Courses</a>', page.text)
        self.assertNotIn('>Delete Employee</a>', page.text)
        self.assertNotIn('group-courses', page.text)
        self.assertNotIn('Assign Courses to selected employees', page.text)
        self.assertIn('>Dismiss person</button>', page.text)
        with self.factory() as db:
            grant = db.scalar(select(m.RFOneAccountDomainAccess).where(
                m.RFOneAccountDomainAccess.account_id == self.actor, m.RFOneAccountDomainAccess.domain_code == 'TRAINING'))
            grant.enabled = False
            db.commit()
        # Owner keeps trainer access even when the explicit grant is removed.
        self.assertIn(">Assign Courses</a>", self.client.get("/admin/roles?tab=people").text)
        self.assertEqual(self.client.get(self.path("courses")).status_code, 200)
        with self.factory() as db:
            db.get(m.RFOneAccount, self.actor).is_owner = False
            db.commit()
        self.assertNotIn('>Assign Courses</a>', self.client.get('/admin/roles?tab=people').text)
        self.assertEqual(self.post('courses', course=self.ids[:1]).status_code, 403)

    def test_backend_permissions_and_csrf(self):
        self.assertEqual(self.client.post(self.path('courses')).status_code, 400)
        with self.factory() as db:
            admin = db.get(m.RFOneAccount, self.actor)
            admin.is_admin = admin.is_owner = False
            db.commit()
        self.assertEqual(self.client.get(self.path('courses')).status_code, 403)
        self.assertEqual(self.post('courses', course=self.ids[:1]).status_code, 403)
        self.actor = self.login
        self.assertEqual(self.post('courses', course=self.ids[:1]).status_code, 403)

    def test_only_card_recipient_can_be_enrolled(self):
        with self.factory() as db:
            other = directory.create_person(db, display_name='Other Example', email='other@example.invalid').id
            db.commit()
        data = dict(employee=[self.eid, other], course=self.ids[:2], csrf_token='token')
        self.assertEqual(self.client.post('/admin/roles/employees/courses', data=data).status_code, 404)
        self.assertEqual(self.client.post(self.path('delete'), data=data).status_code, 404)
        self.assertEqual(self.client.post(self.path('courses'), data=data).status_code, 302)
        self.assertEqual([mail['to_address'] for mail in self.flow.mails], [self.email])
        with self.factory() as db:
            self.assertEqual(continuous.linked_identities(db, other), (None, None))
            _, student = continuous.linked_identities(db, self.eid)
            self.assertEqual(len(service.student_assignments(db, student.id)), 2)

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
