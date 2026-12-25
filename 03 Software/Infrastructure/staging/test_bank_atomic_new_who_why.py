"""Read-only snapshot regression for atomic creation of WHO + existing WHY.

The live staging SQLite is never modified. Execute only on an IN-MEMORY copy.
"""
import sys, sqlite3
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from bank_movements import save,snapshot
from rfone_data_store import models as m

source=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True)
memory=sqlite3.connect(':memory:')
source.backup(memory);source.close()
engine=create_engine('sqlite://',creator=lambda:memory,poolclass=StaticPool,future=True)

with Session(engine) as db:
    data=snapshot(db)
    matches=[r for r in data['rows'] if not r['locked'] and
             not r['whoId'] and r['whyId'] and r['companyId']]
    assert matches,"Expected a classified WHY with missing WHO to test one-click create"
    row=matches[0]
    unique='RF BANK ATOMIC WHO TEST 2026 12 25'
    oldcount=db.execute(text("SELECT count(*) FROM bank_occurrences")).scalar_one()
    inputs=dict(
       action='create_who_and_assign',ids=[row['id']],
       name=unique,whyId=row['whyId'],
       version=data['catalogVersion'],stamp=row['stamp'],
    )
    outcome=save(db,inputs,operator=1)
    db.flush()
    assert outcome['created'] and not outcome['reused'],outcome
    assert outcome['saved']==1,outcome
    assert db.execute(text("SELECT count(*) FROM bank_occurrences")).scalar_one()==oldcount+1
    now=snapshot(db,[row['id']])['rows'][0]
    assert now['whoId']==outcome['whoId'],now
    assert now['whyId']==row['whyId'],(now,row)
    assert now['companyId']==row['companyId'],(now,row)
    assert now['origin']=='HUMAN',now
    assoc=db.execute(text("""
        SELECT active,confirmation_count
        FROM bank_occurrence_reason_associations
        WHERE occurrence_id=:w AND transaction_reason_id=:y
    """),dict(w=outcome['whoId'],y=row['whyId'])).one()
    assert assoc[0] and not assoc[1],assoc
    existing=snapshot(db,[row['id']])
    newrow=existing['rows'][0]
    outcome2=save(db,dict(
      action='create_who_and_assign',ids=[row['id']],
      name=unique,whyId=row['whyId'],
      version=existing['catalogVersion'],stamp=newrow['stamp'],
      replace=True,
    ),operator=1)
    assert outcome2['reused'] and not outcome2['created'],outcome2
    assert db.execute(text("SELECT count(*) FROM bank_occurrences")).scalar_one()==oldcount+1
    oldwhy=snapshot(db,[row['id']])['rows'][0]
    try:
        save(db,dict(action='create_who_and_assign',ids=[row['id']],
           name='RF BANK TEST SHOULD NOT EXIST',
           whyId=999999,version=existing['catalogVersion'],
           stamp=oldwhy['stamp'],replace=True),operator=1)
        raise AssertionError('Invalid WHY was accepted')
    except ValueError as e:
        assert 'WHY' in str(e)
    assert db.execute(text("SELECT count(*) FROM bank_occurrences")).scalar_one()==oldcount+1
    # Caller controls rollback; ALL changes made by this test are disposable.
    db.rollback()
    print('BANK_ATOMIC_NEW_WHO_WITH_WHY_STAGING_PASS',dict(
      transaction_id=row['id'],saved_why_id=row['whyId'],
      new_who_id=outcome['whoId'],existing_who_reused=True,
      retained_company=row['companyId'],existing_why_preselected=True,
      invalid_why_rejected=True))
memory.close()
