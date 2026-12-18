"""Registry banking: synthetic credentials only, disposable SQLite, no network."""
import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
from flask import Flask, abort, request
from jinja2 import ChoiceLoader, DictLoader
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import IntegrityError

from rfone_data_store import employee_banking as banking, employee_directory as directory, models as m, kitchen, access_profiles
from registry_employee_actions import register

ROOT = Path(__file__).resolve().parents[1]
ROUTING = "012345678"
ACCOUNT = "000123456789"


class RegistryBanking(unittest.TestCase):
    def setUp(self):
        self.key = Fernet.generate_key().decode("ascii")
        self.env = patch.dict(os.environ, {banking.KEY_ENV: self.key})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.engine = create_engine("sqlite://")
        m.Base.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        self.factory = sessionmaker(self.engine)
        with self.factory.begin() as db:
            owner = m.RFOneAccount(username="owner", display_name="Owner", password_hash="synthetic", is_admin=True, is_owner=True)
            worker = m.RFOneAccount(username="worker", display_name="Worker", password_hash="synthetic")
            inactive = m.RFOneAccount(username="inactive", display_name="Inactive", password_hash="synthetic",
                                      is_admin=True, status="INACTIVE")
            direct = m.Employee(display_name="Direct Example", active=True)
            other = m.Employee(display_name="Other Example", active=True)
            db.add_all([owner, worker, inactive, direct, other])
            db.flush()
            self.owner, self.worker, self.inactive = owner.id, worker.id, inactive.id
            self.eid, self.other = direct.id, other.id
        self.actor = self.owner
        app = Flask(__name__, template_folder=str(ROOT / "templates"))
        app.secret_key = "test-only"
        app.testing = True
        app.jinja_loader = ChoiceLoader([DictLoader({
            "base.html": "{% block content %}{% endblock %}",
            "_nav_macros.html": "{% macro breadcrumb(items) %}{% endmacro %}",
        }), app.jinja_loader])
        app.jinja_env.globals["csrf_token"] = lambda: "test-csrf"
        app.add_url_rule("/", "home", lambda: "home")
        app.add_url_rule("/admin/roles", "role_profiles_home", lambda: "registry")
        def csrf():
            if request.form.get("csrf_token") != "test-csrf":
                abort(400)
        register(app, self.factory, lambda fn: fn,
                 lambda db: db.get(m.RFOneAccount, self.actor) if self.actor else None, csrf)
        self.client = app.test_client()
        self.path = f"/admin/roles/employees/{self.eid}/banking"

    def post(self, **kw):
        return self.client.post(self.path, data={"csrf_token": "test-csrf", **kw})

    def set_bank(self):
        response = self.post(routing_number=ROUTING, account_number=ACCOUNT, account_type="CHECKING")
        self.assertEqual(response.status_code, 302)

    def test_optional_masking_encryption_and_audit(self):
        self.assertEqual(self.client.get(self.path).status_code, 200)
        self.assertEqual(self.post().status_code, 302)
        with self.factory() as db:
            self.assertIsNone(db.scalar(select(m.EmployeeBankingInformation)))
        self.set_bank()
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn(ROUTING, response.text)
        self.assertNotIn(ACCOUNT, response.text)
        self.assertIn(ROUTING[-4:], response.text)
        self.assertIn(ACCOUNT[-4:], response.text)
        with self.factory() as db:
            row = db.scalar(select(m.EmployeeBankingInformation))
            self.assertEqual(row.employee_id, self.eid)
            self.assertNotIn(ACCOUNT.encode(), row.ciphertext)
            values = json.loads(Fernet(self.key.encode()).decrypt(row.ciphertext))
            self.assertEqual(values["account_number"], ACCOUNT)
            self.assertEqual(values["routing_number"], ROUTING)
            event = db.scalar(select(m.EmployeeDirectoryEvent))
            self.assertEqual(event.account_id, self.owner)
            self.assertEqual(set(event.details["changed_fields"]), set(banking.FIELDS))
            self.assertNotIn(ACCOUNT, json.dumps(event.details))
            self.assertNotIn(ROUTING, json.dumps(event.details))
            self.assertEqual(db.get(m.Employee, self.eid).display_name, "Direct Example")
            self.assertIsNone(db.scalar(select(m.EmployeeExternalPaymentAccount)))

    def test_partial_update_and_clear(self):
        self.set_bank()
        self.assertEqual(self.post(account_type="SAVINGS").status_code, 302)
        self.assertEqual(self.post().status_code, 302)
        with self.factory() as db:
            row = db.scalar(select(m.EmployeeBankingInformation))
            self.assertEqual(json.loads(Fernet(self.key.encode()).decrypt(row.ciphertext))["account_number"], ACCOUNT)
            self.assertEqual(banking.summary(db, self.eid)["account_type"], "SAVINGS")
            self.assertEqual(len(list(db.scalars(select(m.EmployeeDirectoryEvent)))), 2)
        self.assertEqual(self.post(action="clear").status_code, 422)
        self.assertEqual(self.post(action="clear", confirm_clear="yes").status_code, 302)
        with self.factory() as db:
            self.assertIsNone(db.scalar(select(m.EmployeeBankingInformation)))
            self.assertEqual(len(list(db.scalars(select(m.EmployeeDirectoryEvent)))), 3)

    def test_rejected_input_not_echoed(self):
        self.set_bank()
        for values in ({"routing_number": "12345678", "account_number": "999000111222"},
                       {"routing_number": "１２３４５６７８９"}, {"account_number": "••••6789"},
                       {"account_type": "UNKNOWN"}):
            response = self.post(**values)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("999000111222", response.text)
            self.assertNotIn(ACCOUNT, response.text)
        with self.factory() as db:
            self.assertEqual(len(list(db.scalars(select(m.EmployeeDirectoryEvent)))), 1)

    def test_no_key_wrong_key_and_unauthorized(self):
        self.set_bank()
        for key in ("", "invalid", Fernet.generate_key().decode()):
            with patch.dict(os.environ, {banking.KEY_ENV: key}):
                self.assertEqual(self.client.get(self.path).status_code, 503)
                self.assertEqual(self.post(account_number="987654321").status_code, 503)
        for actor in (self.worker, self.inactive, None):
            self.actor = actor
            self.assertEqual(self.client.get(self.path).status_code, 403)
            self.assertEqual(self.post(account_number="987654321").status_code, 403)
        self.actor = self.owner
        self.assertEqual(self.client.post(self.path, data={"account_number":"987654321"}).status_code, 400)
        with self.factory() as db:
            self.assertEqual(len(list(db.scalars(select(m.EmployeeDirectoryEvent)))), 1)

    def test_multisite_and_transaction_rollback(self):
        with self.factory.begin() as db:
            wp = access_profiles.CompanyContext(name="Test WP")
            md = access_profiles.CompanyContext(name="Test MD")
            db.add_all([wp, md])
            db.flush()
            db.add_all([access_profiles.CompanyMembership(employee_id=self.eid, company_id=site.id)
                        for site in (wp, md)])
        self.set_bank()
        with patch.object(directory, "_event", side_effect=IntegrityError("synthetic failure", {}, Exception())):
            self.assertEqual(self.post(account_number="987654321").status_code, 503)
        with self.factory() as db:
            self.assertEqual(banking.summary(db, self.eid)["account_number"], "••••6789")
            self.assertEqual(len(list(db.scalars(select(m.EmployeeBankingInformation)))), 1)
            self.assertEqual(len(list(db.scalars(select(access_profiles.CompanyMembership)))), 2)
            self.assertEqual(len(list(db.scalars(select(m.EmployeeDirectoryEvent)))), 1)

    def test_consolidation_single_record_preserves_banking_and_conflicts_roll_back(self):
        self.set_bank()
        with self.factory.begin() as db:
            directory.consolidate(db, from_employee_id=self.eid, into_employee_id=self.other, account_id=self.owner)
            self.assertEqual(banking.summary(db, self.other)["account_number"], "••••6789")
        self.assertEqual(self.client.get(self.path).status_code, 404)
        with self.factory.begin() as db:
            third = m.Employee(display_name="Third Example", active=True)
            db.add(third)
            db.flush()
            banking.save(db, third.id, self.owner, account_number="111222333")
            third_id = third.id
            with self.assertRaises(ValueError):
                directory.consolidate(db, from_employee_id=third_id, into_employee_id=self.other, account_id=self.owner)
            self.assertEqual(banking.summary(db, third_id)["account_number"], "••••2333")
            self.assertEqual(banking.summary(db, self.other)["account_number"], "••••6789")


class BankingMigration(unittest.TestCase):
    def test_additive_migration_and_no_silent_downgrade(self):
        migration_path = ROOT.parent / "RF-One Data Store" / "migrations" / "versions" / "r3b120261216_employee_banking_information.py"
        spec = importlib.util.spec_from_file_location("bank_migration", migration_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        engine = create_engine("sqlite://")
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE employees (id INTEGER PRIMARY KEY)"))
            conn.execute(text("INSERT INTO employees VALUES (1)"))
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
                self.assertTrue(inspect(conn).has_table("employee_banking_information"))
                self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM employees")).scalar(), 1)
                conn.execute(text("INSERT INTO employee_banking_information (employee_id, record_key, ciphertext) VALUES (1, 'fixture', X'00')"))
                with self.assertRaises(RuntimeError):
                    mod.downgrade()
                conn.execute(text("DELETE FROM employee_banking_information"))
                mod.downgrade()
                self.assertFalse(inspect(conn).has_table("employee_banking_information"))
        engine.dispose()
