"""REGISTRY_CLOVER_DUPLICATION_FIX_001 test helper: one independent OS process that runs Registry > Add person
against the disposable PostgreSQL database of test_registry_clover_duplication_fix.py (A14). Never used by the
application. The database URL comes from the environment (RFONE_TEST_WORKER_URL), never from the command line.

Arguments: name company_id role_id actor_id token start_at(epoch seconds) hold_seconds
Prints one JSON line: {"outcome": "created"|"asked"|"error", ...}.
"""
import json
import os
import sys
import time

from rfone_data_store import access_profiles as profiles, employee_directory as directory
from rfone_data_store import clover_role_sync  # noqa: F401  (registers its tables)
from rfone_data_store.database import create_configured_engine, create_session_factory


def main():
    name, company_id, role_id, actor_id, token, start_at, hold = sys.argv[1:8]
    engine = create_configured_engine(os.environ['RFONE_TEST_WORKER_URL'])
    factory = create_session_factory(engine)
    original = directory.create_person

    def slow_create_person(db, **kw):            # the identity locks are held while the card is being written
        time.sleep(float(hold))
        return original(db, **kw)

    directory.create_person = slow_create_person
    while time.time() < float(start_at):          # every worker starts at the same instant
        time.sleep(0.005)
    started = time.time()
    with factory() as db:
        try:
            card = profiles.create_profile_person(
                db, name=name, company_ids=[company_id], actor=int(actor_id), create_token=token,
                assignments=[{'company_id': int(company_id), 'role_id': int(role_id)}])
            db.commit()
            out = {'outcome': 'created', 'card': card.id}
        except profiles.RegistryDuplicateQuestion as question:
            db.rollback()
            out = {'outcome': 'asked', 'matches': [match['id'] for match in question.matches]}
        except Exception as exc:                  # reported, never hidden
            db.rollback()
            out = {'outcome': 'error', 'error': f'{exc.__class__.__name__}: {exc}'}
    out.update(pid=os.getpid(), seconds=round(time.time() - started, 3))
    engine.dispose()
    print(json.dumps(out))


if __name__ == '__main__':
    main()
