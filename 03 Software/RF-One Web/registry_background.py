"""Transactional outbox for edits. No request/session objects cross threads.

The persisted job is claimed once; transient Clover errors get a short bounded
retry without requiring an operator to save an unchanged person again.
"""
from threading import Lock, Thread
from time import sleep
from sqlalchemy import select, func
from rfone_data_store.access_profiles import RegistrySyncJob as Job
from rfone_data_store import clover_role_sync as sync


def latest(db, cards):
    ids = select(func.max(Job.id)).where(Job.card.in_(cards)).group_by(Job.card)
    return {j.card: j for j in db.scalars(select(Job).where(Job.id.in_(ids)))}


def process(factory):
    # Lock the oldest pending job for each card on a separate connection:
    # Clover's reconciliation path commits its own transactions. A crashed
    # process releases this lock, leaving work available for the next scan.
    with factory() as owner:
        first = select(func.min(Job.id)).where(Job.result.is_(None)).group_by(Job.card)
        job = owner.scalar(select(Job).where(Job.id.in_(first)).order_by(Job.id)
                           .limit(1).with_for_update(skip_locked=True))
        if job is None:
            return False
        if owner.get_bind().dialect.name == "sqlite":
            owner.expunge(job)
            owner.rollback()
            owner.add(job)
        # Re-enter the same idempotent person+merchant reconciliation, never a
        # blind second Clover create. Keep the durable job pending until a final
        # outcome is committed; a worker crash leaves it for the next scan.
        for attempt in range(3):
            with factory() as db:
                try:
                    rows = sync.sync_saved_person(db, job.card, set(job.companies), actor_id=job.actor)
                    db.commit()
                    result = [{k: row.get(k) for k in ('site', 'state', 'reason')} for row in rows]
                except Exception:
                    db.rollback()
                    result = [dict(site='Clover', state='FAILED',
                                   reason='Clover reconciliation did not complete')]
            # VERIFY/CHOOSE_ROLE/MISSING_ROLE/REFUSED need a human or a role
            # decision; do not loop on them. Retry only transport/uncertain
            # outcomes. _create_now reconciles its RF1 custom code before
            # attempting any previously uncertain external creation.
            retry = any(row['state'] in ('FAILED', 'UNKNOWN') for row in result)
            if retry and attempt < 2:
                sleep(attempt + 1)
                continue
            if retry:
                result = [dict(row, reason=(row.get('reason') or '')
                         + ' · Automatic retry exhausted; investigate Clover before saving again.')
                          if row['state'] in ('FAILED', 'UNKNOWN') else row for row in result]
            job.result = result
            break
        owner.commit()
        return True


class Dispatcher:
    def __init__(self, app, factory):
        self.app, self.factory = app, factory
        self.lock = Lock()
        self.running = self.again = False

    def start(self):
        with self.lock:
            if self.running:
                self.again = True
                return
            self.running = True
            try:
                Thread(target=self.drain, daemon=True, name='registry-clover').start()
            except Exception:
                self.running = False
                self.app.logger.exception('Registry sync queued but worker unavailable')

    def drain(self):
        try:
            with self.app.app_context():
                while True:
                    while process(self.factory):
                        pass
                    with self.lock:
                        if not self.again:
                            self.running = False
                            return
                        self.again = False
        except Exception:
            with self.lock:
                self.running = False
            self.app.logger.exception('Registry sync interrupted; pending jobs retained')
