"""Transactional outbox for edits. No request/session objects cross threads."""
from threading import Lock, Thread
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
        with factory() as db:
            try:
                rows = sync.sync_saved_person(db, job.card, set(job.companies), actor_id=job.actor)
                db.commit()
                job.result = [{k: row.get(k) for k in ('site','state','reason')} for row in rows]
            except Exception:
                db.rollback()
                job.result = [dict(site='Clover', state='FAILED', reason='Save again to retry')]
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
