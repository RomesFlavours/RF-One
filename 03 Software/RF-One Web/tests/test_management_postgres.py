"""Run only with an isolated localhost rfmg_test_* PostgreSQL database.
Full HTTP test plus true concurrent transactions for a daily routine.
No AWS, production, external services, or real employee records.
"""
import os
if not os.environ.get("RFONE_MANAGEMENT_TEST_POSTGRES_URL"):
    raise SystemExit("Provide disposable loopback RFONE_MANAGEMENT_TEST_POSTGRES_URL.")
from test_management_http import SessionFactory, m, select, mg, ids, own_id, check
from datetime import datetime, UTC
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

with SessionFactory() as db:
    # Restore unambiguous current occupant on the lab's existing position.
    for a in db.scalars(select(m.PositionAssignment).where(m.PositionAssignment.acting_identity_id == ids["Remote"][2])):
        db.delete(a)
    now = datetime.now(UTC)
    rule = mg.create_routine(db, db.get(m.RFOneAccount, ids["CEO"][0]), dict(
        ownership_id=own_id, title="Concurrent routine", expected_result="Stock",
        verification="Count", interval_days=1, start_date=mg.today().isoformat()))
    rid = rule.id
    db.commit()

n = 8
barrier = Barrier(n)
def work(_):
    with SessionFactory() as db:
        barrier.wait(timeout=20)
        mg.generate_due(db, now)
        db.commit()

with ThreadPoolExecutor(max_workers=n) as pool:
    list(pool.map(work, range(n)))
with SessionFactory() as db:
    rows = list(db.scalars(select(m.ManagementActivity).where(m.ManagementActivity.routine_id == rid)))
    check("8 simultaneous PostgreSQL transactions produce exactly one occurrence", len(rows) == 1)
    check("Correct unique owner", rows[0].owner_employee_id == ids["Lead"][1])
    events = list(db.scalars(select(m.ManagementActivityEvent).where(m.ManagementActivityEvent.activity_id == rows[0].id)))
    check("One generated audit event", len(events) == 1 and events[0].action == "GENERATED")
    check("Generated event identifies the canonical system actor", db.get(m.ActingIdentity, events[0].detail["acting_identity_id"]).kind == "SYSTEM")
    check("Cursor advanced exactly once", db.get(m.ManagementRoutine, rid).next_due_date > mg.today())
