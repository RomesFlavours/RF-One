"""Manual check against the REAL Clover sandbox (never production). Creates one test employee there.

Set CLOVER_SANDBOX_MERCHANT_ID and CLOVER_SANDBOX_API_TOKEN__<MERCHANT ID> (employees read + write) in this
terminal first. Optional CLOVER_SANDBOX_ROLE (default Server). The token is never printed.
"""
import os, random, string, sys, tempfile, time
from pathlib import Path
mid = os.environ.get('CLOVER_SANDBOX_MERCHANT_ID', '').strip()
if not mid: sys.exit('Set CLOVER_SANDBOX_MERCHANT_ID first.')
os.environ['RFONE_CLOVER_EMPLOYEE_CREATE'] = 'sandbox'
from sqlalchemy import select
from clover_create_fixture import build, m
from rfone_data_store import clover_employee_create as cc
from rfone_data_store.technical.connectors.clover import employee_writer as ew

reason = ew.availability(mid)
if reason: sys.exit(reason)
role = os.environ.get('CLOVER_SANDBOX_ROLE', 'Server')
stamp = time.strftime('%m%d%H%M%S')
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
    engine, factory, ids = build(Path(tmp) / 't.db', md=mid, role=role)
    with factory() as db:   # a new person every run; random name, so an earlier test person is not taken for them
        who = db.get(m.RFOneAccount, ids['who'])
        who.display_name, who.email = ' '.join(''.join(random.choices(string.ascii_lowercase, k=9)).title() for _ in range(2)), None
        db.add(m.Employee(id=int(stamp), display_name='spacer'))   # a custom ID not used before in this sandbox
        db.commit()
    first = cc.create_for_account(factory, account_id=ids['who'], actor_id=ids['admin'])
    again = cc.create_for_account(factory, account_id=ids['who'], actor_id=ids['admin'])
    for o in first + again: print(o.level, '|', o.message)
    with factory() as db:
        link = db.scalar(select(m.EmployeeCloverLink))
    if link is None: sys.exit('NOT created.')
    writer = ew.get_writer(mid)
    found = writer.find_by_custom_id(f'RF1-{link.employee_id}')
    ok = first[0].level == 'info' and 'read-back' not in first[0].message and found.employee_ids == [link.external_employee_id]
    print('Created once, with the role, found by custom ID:', 'YES' if ok else 'NO')
    engine.dispose()
    sys.exit(0 if ok else 1)
