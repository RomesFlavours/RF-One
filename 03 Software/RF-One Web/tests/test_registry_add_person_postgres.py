"""REGISTRY_ADD_PERSON_001: two simultaneous submissions of the same Add person, on PostgreSQL as in production.

Opt-in: set RFONE_TEST_PG_BIN to a directory containing initdb and pg_ctl. A disposable cluster is created in
RFONE_TEST_PG_DIR (default: the system temporary folder), on a loopback port, and removed afterwards. The Clover
writer is the local JSON simulator. Never uses a supplied database, network service or real merchant.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, text

import test_registry_clover_confirmation as base
import test_registry_add_person_once as once
from rfone_data_store.technical.connectors.clover import employee_writer as writer_module


def _postgres_schema():
    """The application metadata for a disposable PostgreSQL database (same normalization as
    test_registry_postgres_smtp.py: some unrelated SQLite-oriented models declare 0/1 boolean defaults)."""
    from sqlalchemy import Boolean, DefaultClause, MetaData
    from sqlalchemy.schema import conv
    schema = MetaData()
    for table in base.m.Base.metadata.tables.values():
        copied = table.to_metadata(schema)
        for constraint in copied.constraints | copied.indexes:
            if constraint.name and len(constraint.name) > 63:
                constraint.name = conv(constraint.name)
        for col in copied.columns:
            if isinstance(col.type, Boolean) and col.server_default is not None and str(col.server_default.arg) in ('0', '1'):
                col.server_default = DefaultClause(text('true' if str(col.server_default.arg) == '1' else 'false'))
    return schema


def _port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@unittest.skipUnless(os.getenv('RFONE_TEST_PG_BIN'), 'Requires disposable PostgreSQL binaries')
class SimultaneousAddPersonPostgresTest(once.AddPersonOnceTest):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='rf-add-person-pg-', dir=os.getenv('RFONE_TEST_PG_DIR') or None)
        cls.addClassCleanup(tmp.cleanup)
        root, pg = Path(tmp.name), Path(os.environ['RFONE_TEST_PG_BIN']).resolve()
        password = secrets.token_hex(16)
        (root / 'pw').write_text(password, encoding='ascii')
        port = _port()

        def command(name, *args):
            exe = pg / (name + ('.exe' if os.name == 'nt' else ''))
            subprocess.run([str(exe), '-D', str(root / 'data'), *args], check=True, timeout=120, stdout=subprocess.DEVNULL)

        command('initdb', '-U', 'add_person_test', '--pwfile', str(root / 'pw'), '-A', 'scram-sha-256', '--no-locale', '-E', 'UTF8')
        (root / 'pw').unlink()
        command('pg_ctl', '-l', str(root / 'server.log'), '-o', f'-h 127.0.0.1 -p {port}', '-w', 'start')
        cls.addClassCleanup(command, 'pg_ctl', '-m', 'fast', '-w', 'stop')
        cls.server = f'postgresql+psycopg2://add_person_test:{password}@127.0.0.1:{port}'
        cls.counter = 0

    def setUp(self):
        # A fresh database per test; the base fixture builds its engine through create_configured_engine.
        type(self).counter += 1
        name = f'add_person_{self.counter}'
        admin = create_engine(self.server + '/postgres', isolation_level='AUTOCOMMIT')
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE {name}'))
        admin.dispose()
        real = base.create_configured_engine
        url = self.server + '/' + name
        schema_engine = real(url)
        _postgres_schema().create_all(schema_engine)
        schema_engine.dispose()
        with patch.object(base, 'create_configured_engine', lambda _url: real(url)), \
                patch.object(base.m.Base.metadata, 'create_all', lambda *a, **k: None):
            once.AddPersonOnceTest.setUp(self)
        self.assertEqual(self.engine.dialect.name, 'postgresql')

    # The SQLite cases also run here, on PostgreSQL; plus the case SQLite cannot hold:
    def test_simultaneous_submissions_with_slow_clover_create_once(self):
        self.prepare()
        original = writer_module.SimulatedCloverEmployeeWriter.create_employee

        def slow_create(writer, **kw):
            time.sleep(1.5)                    # Clover slow to answer while the second request arrives
            return original(writer, **kw)

        clients = [self.app.test_client(), self.app.test_client()]
        with patch.object(writer_module.SimulatedCloverEmployeeWriter, 'create_employee', slow_create):
            with ThreadPoolExecutor(2) as pool:
                answers = list(pool.map(lambda c: self.create([('MD', 'Server')], client=c), clients))
        self.assertEqual([a.status_code for a in answers], [302, 302])
        self.assertTrue(all('person=' not in a.headers['Location'] for a in answers))
        self.assertEqual(len(self.cards('New Person')), 1)
        self.assertEqual(len(self.employees('MD')), 1)
        self.assertEqual(self.employees('WP'), {})

    def test_simultaneous_submissions_at_the_same_instant(self):
        # Both requests reach the token insert together: one waits on the primary key, then returns the first card.
        self.prepare()
        clients = [self.app.test_client() for _ in range(4)]
        with ThreadPoolExecutor(4) as pool:
            answers = list(pool.map(lambda c: self.create([('WP', 'Server')], client=c), clients))
        self.assertEqual([a.status_code for a in answers], [302] * 4)
        self.assertEqual(len(self.cards('New Person')), 1)
        self.assertEqual(len(self.employees('WP')), 1)


if __name__ == '__main__':
    unittest.main()
