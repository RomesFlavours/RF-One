"""Registry > People shows the email and phone entered in Training when the Registry has none; disposable SQLite only."""
from pathlib import Path
import json, re, sys, tempfile, unittest
from functools import wraps
from flask import Flask, abort, request
from jinja2 import ChoiceLoader, DictLoader
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'RF-One Data Store'), str(ROOT / 'RF-One Web')]
from rfone_data_store import models as m, access_profiles as profiles  # noqa: F401  (tables)
from rfone_data_store import kitchen  # noqa: F401  (tables the wine card pairings point to)
from rfone_data_store.training import workspace as training_ws
from rfone_data_store.database import create_configured_engine, create_session_factory
from role_profile_routes import register_role_profile_routes


class RegistryTrainingContactsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='registry-training-contacts-')
        self.engine = create_configured_engine('sqlite:///' + str(Path(self.tmp.name) / 'test.db'))
        m.Base.metadata.create_all(self.engine)
        self.factory = create_session_factory(self.engine)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.engine.dispose)
        with self.factory() as db:
            source = m.SourceSystem(code='CLOVER', name='Clover'); db.add(source); db.flush()
            merchant = m.Merchant(name='WP', source_system_id=source.id, source_merchant_id='WP'); db.add(merchant); db.flush()
            loc = m.Location(name='Winter Park', merchant_id=merchant.id, source_system_id=source.id, source_location_id='WP', timezone='America/New_York'); db.add(loc); db.flush()
            admin = m.RFOneAccount(username='admin', display_name='Admin', password_hash='!', status='ACTIVE', is_owner=True, is_admin=True, session_version=1)
            db.add(admin); db.flush()
            self.admin = admin.id

            def student(username, name, email, phone, *, contact_email=None, employee_id=None):
                acc = m.RFOneAccount(username=username, display_name=name, password_hash='!', status='ACTIVE', is_owner=False, is_admin=False,
                                     session_version=1, email=email, contact_email=contact_email)
                ident = m.ActingIdentity(kind='HUMAN_USER', display_name=name)
                db.add_all([acc, ident]); db.flush()
                tr = m.TrainingAccount(acting_identity_id=ident.id, username=username, role='student', password_hash='!')
                db.add(tr); db.flush()
                db.add(m.RFOneTrainingIdentityLink(rfone_account_id=acc.id, training_account_id=tr.id))
                db.add(training_ws.TrainingStudentProfile(training_account_id=tr.id, phone=phone, employee_id=employee_id))
                db.flush()
                return acc.id

            # 1. Entered in Training only: the Registry row is the account, with no contact of its own.
            self.only_training = student('onlytr', 'Only Training', 'only@example.com', '407 555 0101')
            # 2. Registry already has its own email: kept; the missing phone comes from Training.
            self.own_email = student('ownmail', 'Own Email', 'login@example.com', '407 555 0102', contact_email='registry@example.com')
            # 3. A Registry card linked from the Training profile: the card's empty fields come from Training.
            card = m.Employee(display_name='Card Person', location_id=loc.id, source_system_id=source.id, source_employee_id='card')
            db.add(card); db.flush()
            self.card = card.id
            self.card_student = student('cardp', 'Card Person', 'card@example.com', '407 555 0103', employee_id=card.id)
            # 4. Not a Training person: an external account stays as it is.
            other = m.RFOneAccount(username='other', display_name='Other', password_hash='!', status='ACTIVE', is_owner=False, is_admin=False,
                                   session_version=1, email='other@example.com')
            db.add(other); db.flush()
            self.other = other.id
            db.commit()
        app = Flask(__name__, template_folder=str(ROOT / 'RF-One Web/templates')); app.secret_key = 'test'; app.testing = True
        app.jinja_loader = ChoiceLoader([DictLoader({'base.html': '{% block content %}{% endblock %}',
                                                     '_nav_macros.html': '{% macro breadcrumb(items) %}{% endmacro %}'}), app.jinja_loader])
        app.jinja_env.globals['csrf_token'] = lambda: 'token'

        def load(db): return db.get(m.RFOneAccount, self.admin)

        def admin_required(fn):
            @wraps(fn)
            def wrapper(*a, **kw):
                return fn(*a, **kw)
            return wrapper

        def csrf():
            if request.form.get('csrf_token') != 'token': abort(400)
        app.add_url_rule('/', 'home', lambda: 'home')
        app.add_url_rule('/account/<int:account_id>', 'admin_account_access', lambda account_id: 'access')
        app.add_url_rule('/account/<int:account_id>/edit', 'admin_account_edit', lambda account_id: 'edit')
        register_role_profile_routes(app, SessionFactory=self.factory, require_admin=admin_required, load_current_account=load,
                                     require_csrf=csrf, domains=[])
        self.client = app.test_client()

    def people(self):
        r = self.client.get('/admin/roles?tab=people')
        self.assertEqual(r.status_code, 200)
        data = json.loads(re.search(r'<script id="profile-data" type="application/json">(.*?)</script>', r.get_data(as_text=True), re.S).group(1))
        return {row['key']: row for row in data['people']}

    def test_training_contacts_fill_only_empty_registry_fields(self):
        rows = self.people()
        only = rows[f'account:{self.only_training}']
        self.assertEqual((only['email'], only['phone']), ('only@example.com', '407 555 0101'))
        own = rows[f'account:{self.own_email}']
        self.assertEqual((own['email'], own['phone']), ('registry@example.com', '407 555 0102'))
        card = rows[f'employee:{self.card}']
        self.assertEqual((card['email'], card['phone']), ('card@example.com', '407 555 0103'))
        other = rows[f'account:{self.other}']
        self.assertFalse(other['email'])
        self.assertFalse(other['phone'])
        self.assertTrue(all('training_accounts' not in row for row in rows.values()))

    def test_page_is_read_only(self):
        self.people()
        with self.factory() as db:
            acc = db.get(m.RFOneAccount, self.only_training)
            self.assertIsNone(acc.contact_email)
            self.assertIsNone(acc.contact_phone)
            self.assertIsNone(db.get(m.Employee, self.card).email)

    def test_saving_from_edit_keeps_them_in_the_registry(self):
        r = self.client.post('/admin/roles?tab=people', data={'csrf_token': 'token', 'action': 'person_save', 'person': f'account:{self.only_training}',
                                                           'name': 'Only Training', 'person_roles': '[]', 'email': 'only@example.com', 'phone': '407 555 0101'})
        self.assertIn(r.status_code, (200, 302, 303))
        with self.factory() as db:
            acc = db.get(m.RFOneAccount, self.only_training)
            self.assertEqual((acc.contact_email, acc.contact_phone), ('only@example.com', '407 555 0101'))


if __name__ == '__main__':
    unittest.main()
