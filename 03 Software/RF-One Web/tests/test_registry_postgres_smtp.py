"""Opt-in loopback integration. Run this file directly as a non-root user.

Install test-only aiosmtpd, trustme, psycopg2 and PostgreSQL 16 tools.
Set RFONE_TEST_PG_BIN to the directory containing initdb and pg_ctl.
Never uses a supplied database, mailbox or delivery service.
"""
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from sqlalchemy import Boolean, DefaultClause, MetaData, func, select, text


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class Inbox:
    reject = False

    def __init__(self):
        self.messages = []
        self.rejections = 0

    async def handle_DATA(self, server, session, envelope):
        if not session.ssl or not session.authenticated:
            return '530 Authentication required'
        if self.reject:
            self.rejections += 1
            return '451 Temporary test failure'
        self.messages.append((envelope.rcpt_tos, BytesParser(policy=policy.default).parsebytes(envelope.content)))
        return '250 Received'


@unittest.skipUnless(os.getenv('RFONE_TEST_PG_BIN'), 'Requires disposable PostgreSQL binaries')
class RegistryIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from aiosmtpd.controller import Controller
        import trustme

        tmp = tempfile.TemporaryDirectory(prefix='rf-registry-')
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        pg = Path(os.environ['RFONE_TEST_PG_BIN']).resolve()
        env = patch.dict(os.environ, clear=False)
        env.start()
        cls.addClassCleanup(env.stop)
        for key in list(os.environ):
            if key.startswith(('PG', 'RFONE_', 'AWS_', 'TRAINING_')):
                del os.environ[key]
        password = secrets.token_hex(20)
        pw = root / 'password'
        pw.write_text(password, encoding='ascii')
        pgport = port()

        def command(name, *args):
            exe = pg / (name + ('.exe' if os.name == 'nt' else ''))
            subprocess.run([str(exe), '-D', str(root / 'data'), *args], check=True,
                           timeout=60, stdout=subprocess.DEVNULL)

        command('initdb', '-U', 'registry_test', '--pwfile', str(pw),
                '-A', 'scram-sha-256', '--no-locale', '-E', 'UTF8')
        pw.unlink()
        command('pg_ctl', '-l', str(root / 'server.log'), '-o',
                f'-h 127.0.0.1 -p {pgport} -c statement_timeout=20000', '-w', 'start')
        cls.addClassCleanup(command, 'pg_ctl', '-m', 'fast', '-w', 'stop')
        url = f'postgresql+psycopg2://registry_test:{password}@127.0.0.1:{pgport}/postgres'
        os.environ.update(RFONE_DATABASE_URL=url, AWS_EC2_METADATA_DISABLED='true',
                          RFONE_FLASK_SECRET_KEY=secrets.token_hex(32),
                          RFONE_SERVER_COURSE_URL='http://127.0.0.1:1')

        # Fail the suite even if an application callback swallows the network error.
        original_connect = socket.socket.connect
        attempts = []

        def local_connect(sock, address):
            if not isinstance(address, tuple) or address[0] not in ('127.0.0.1', '::1'):
                attempts.append('external connection')
                raise OSError('Only loopback connections are allowed')
            return original_connect(sock, address)

        def check_network():
            if attempts:
                raise AssertionError('Attempted non-loopback connection')

        guard = patch.object(socket.socket, 'connect', local_connect)
        guard.start()
        cls.addClassCleanup(guard.stop)
        cls.addClassCleanup(check_network)

        ca = trustme.CA()
        ca.cert_pem.write_to_path(root / 'ca.pem')
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ca.issue_cert('127.0.0.1').configure_cert(tls)
        smtp_port = port()
        user, key = 'sender@example.invalid', secrets.token_hex(20)
        cls.inbox = Inbox()
        controller = Controller(cls.inbox, hostname='127.0.0.1', port=smtp_port,
            tls_context=tls, require_starttls=True, auth_required=True, auth_require_tls=True,
            auth_callback=lambda _, login, secret: (login, secret) == (user.encode(), key.encode()))
        controller.start()
        cls.addClassCleanup(controller.stop)
        os.environ.update(SSL_CERT_FILE=str(root / 'ca.pem'), RFONE_SMTP_HOST='127.0.0.1',
            RFONE_SMTP_PORT=str(smtp_port), RFONE_SMTP_USERNAME=user, RFONE_SMTP_PASSWORD=key,
            RFONE_EMAIL_FROM_ADDRESS=user)

        import test_registry_employee_actions as fixture
        import training_cloud
        from rfone_data_store import database, kitchen
        # Student home normally reads Server Course progress from a separate service.
        progress = patch('training_hire_confirm.course_status', return_value={})
        progress.start()
        cls.addClassCleanup(progress.stop)
        cls.fixture = fixture
        cls.engine = database.create_configured_engine(url)
        cls.addClassCleanup(cls.engine.dispose)
        cls.factory = database.create_session_factory(cls.engine)
        # Some unrelated SQLite-oriented models declare integer boolean defaults.
        # Normalize only the disposable schema, leaving the application metadata intact.
        from sqlalchemy.schema import conv
        schema = MetaData()
        for table in fixture.m.Base.metadata.tables.values():
            copied = table.to_metadata(schema)
            for constraint in copied.constraints | copied.indexes:
                if constraint.name and len(constraint.name) > 63:
                    constraint.name = conv(constraint.name)
            for col in copied.columns:
                if isinstance(col.type, Boolean) and col.server_default is not None:
                    value = str(col.server_default.arg)
                    if value in ('0', '1'):
                        col.server_default = DefaultClause(text('true' if value == '1' else 'false'))
        schema.create_all(cls.engine)
        with cls.factory() as db:
            fx = fixture.flow.fx
            fx.seed_sites(db)
            cls.actor = fx.seed_owner(db).id
            fixture.service.ensure_pills_seeded(db)
            cls.pills = [p.id for p in fixture.service.list_all_pills(db)]
            db.commit()
        cls.training = training_cloud.create_app(SessionFactory=cls.factory)
        cls.training.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
        cls.app = fixture.registry_app(cls.factory, lambda: cls.actor, cls.training.secret_key)

    def setUp(self):
        self.inbox.messages.clear()
        self.inbox.reject = False
        self.inbox.rejections = 0
        self.email = secrets.token_hex(6) + '@example.invalid'
        with self.factory() as db:
            self.eid = self.fixture.profiles.create_profile_person(db, name='Test Employee',
                company_ids=[], assignments=[], actor=self.actor, email=self.email).id
            self.login = self.fixture.profiles.ensure_profile_account(db, f'employee:{self.eid}').id
            db.commit()
        self.path = f'/admin/roles/employees/{self.eid}/'

    def post(self, action, **data):
        client = self.app.test_client()
        response = client.post(self.path + action, data=dict(csrf_token='token', **data))
        with client.session_transaction() as state:
            return response.status_code, [message for _, message in state.get('_flashes', [])]

    def preview(self):
        page = self.app.test_client().get(self.path + 'delete')
        return re.search('name="review" value="([^"]+)"', page.text)[1]

    def contend(self, calls, before_release=None):
        """Release the row only after PostgreSQL confirms distinct waiting sessions."""
        with ThreadPoolExecutor(max_workers=len(calls)) as pool, self.factory() as db:
            db.execute(text('select id from employees where id=:id for update'), dict(id=self.eid))
            jobs = [pool.submit(fn) for fn in calls]
            deadline = time.monotonic() + 10
            while True:
                waiting = db.scalar(text("select count(distinct pid) from pg_locks "
                                         "where not granted and pid <> pg_backend_pid()"))
                if waiting >= len(calls):
                    break
                if time.monotonic() > deadline:
                    self.fail('Concurrent requests did not reach the database lock')
                time.sleep(.02)
            if before_release:
                before_release(db)
            db.commit()
            return [job.result(timeout=25) for job in jobs]

    def history(self):
        with self.factory() as db:
            account, student = self.fixture.continuous.linked_identities(db, self.eid)
            self.assertEqual(account.id, self.login)
            return sorted(a.pill_id for a in self.fixture.service.student_assignments(db, student.id))

    def test_duplicate_assignment(self):
        send = lambda: self.post('courses', course=self.pills[:2])
        results = self.contend([send, send])
        self.assertEqual([code for code, _ in results], [302, 302])
        self.assertEqual(sum('already assigned' in str(msgs) for _, msgs in results), 1)
        self.assertEqual(self.history(), sorted(self.pills[:2]))
        self.assertEqual(len(self.inbox.messages), 1)

    def test_concurrent_delete(self):
        token = self.preview()
        delete = lambda: self.post('delete', review=token, confirm='delete')
        self.assertEqual(sorted(code for code, _ in self.contend([delete, delete])), [302, 404])
        m = self.fixture.m
        with self.factory() as db:
            self.assertIsNone(db.get(m.Employee, self.eid))
            self.assertIsNone(db.get(m.RFOneAccount, self.login))
            self.assertEqual(db.scalar(select(func.count()).select_from(m.EmployeeDirectoryEvent).where(
                m.EmployeeDirectoryEvent.action == 'RF1_DELETE',
                m.EmployeeDirectoryEvent.details['employee_id'].as_integer() == self.eid)), 1)

    def test_shift_committed_during_delete(self):
        token = self.preview()
        m = self.fixture.m
        result, = self.contend([lambda: self.post('delete', review=token, confirm='delete')],
                               lambda db: db.add(m.Shift(employee_id=self.eid)))
        self.assertIn('Shifts', str(result))
        with self.factory() as db:
            self.assertIsNotNone(db.get(m.Employee, self.eid))
            self.assertIsNotNone(db.get(m.RFOneAccount, self.login))
            self.assertIsNotNone(db.scalar(select(m.Shift.id).where(m.Shift.employee_id == self.eid)))

    def activate_first_course(self):
        self.post('courses', course=self.pills[:1])
        self.assertEqual(len(self.inbox.messages), 1)
        recipients, message = self.inbox.messages.pop()
        self.assertEqual(recipients, [self.email])
        self.assertEqual(message['To'], self.email)
        self.assertEqual(message['From'], 'sender@example.invalid')
        body = message.get_content()
        self.assertTrue('/training/activation/' in body and 'Initial password:' in body)
        with self.factory() as db:
            title = db.get(self.fixture.m.TrainingPill, self.pills[0]).title
            self.assertTrue(title in body)
        client = self.training.test_client()
        self.fixture.activate_student(self, client, body)
        self.assertIn(title, client.get('/training').text)

    def test_overlapping_assignments(self):
        self.activate_first_course()
        results = self.contend([lambda: self.post('courses', course=self.pills[1:3]),
                                lambda: self.post('courses', course=self.pills[1:2])])
        self.assertEqual([code for code, _ in results], [302, 302])
        self.assertEqual(self.history(), sorted(self.pills[:3]))
        with self.factory() as db:
            for key in self.pills[1:3]:
                title = db.get(self.fixture.m.TrainingPill, key).title
                self.assertEqual(sum(title in message.get_content() for _, message in self.inbox.messages), 1)

    def test_smtp_activation_delivery_failure_and_resend(self):
        self.activate_first_course()
        self.inbox.reject = True
        _, messages = self.post('courses', course=self.pills[1:2])
        self.assertIn('not delivered', str(messages))
        self.assertEqual(self.inbox.rejections, 1)
        self.assertFalse(self.inbox.messages)
        self.assertEqual(self.history(), sorted(self.pills[:2]))
        self.inbox.reject = False
        self.app.test_client().post(self.path + 'courses', data=dict(action='resend', csrf_token='token'))
        self.assertEqual(len(self.inbox.messages), 1)
        recipients, message = self.inbox.messages.pop()
        self.assertEqual(recipients, [self.email])
        self.assertTrue('/training/access' in message.get_content())
        self.assertTrue('Initial password:' not in message.get_content())
        self.assertEqual(self.history(), sorted(self.pills[:2]))


if __name__ == '__main__':
    unittest.main(verbosity=2)
