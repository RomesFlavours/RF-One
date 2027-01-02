"""Shift central storage: version locking, content validation and append-only history.

Uses a disposable in-memory SQLite database; no production or staging data.
"""
from __future__ import annotations
import sys
from datetime import date
from pathlib import Path
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
WEB=Path(__file__).resolve().parent.parent
DATA=WEB.parent/"RF-One Data Store"
sys.path.insert(0,str(DATA))
from rfone_data_store import models as m,shift_week_storage as st

engine=create_engine("sqlite:///:memory:",future=True)
m.Base.metadata.create_all(bind=engine,tables=[st.ShiftWeek.__table__,st.ShiftWeekRevision.__table__])

def assert_error(payload, expected):
    try:st.validate_snapshot(payload,[11,22])
    except st.ShiftInputError as e:
        assert expected in str(e),(expected,str(e))
    else:raise AssertionError("Expected Shift validation error")

def run():
    empty=[[] for _ in range(7)]
    w1=[[20,35],[38,48]]
    week1=[w1]+[[] for _ in range(6)]
    valid=st.validate_snapshot({"ids":[11,22],"shifts":[week1,[list(v) for v in empty]]},[11,22])
    assert valid["shifts"][0][0]==w1
    assert_error({"ids":[999],"shifts":[[[] for _ in range(7)]]},"Roster changed")
    assert_error({"ids":[11],"shifts":[[[[30,None]]]+[[] for _ in range(6)]]},"Complete every shift")
    assert_error({"ids":[11],"shifts":[[[[40,30]]]+[[] for _ in range(6)]]},"Complete every shift")
    assert_error({"ids":[11],"shifts":[[[[20,35],[30,44]]]+[[] for _ in range(6)]]},"Overlapping")
    assert_error({"ids":[11,11],"shifts":[[[] for _ in range(7)] for _ in range(2)]},"identities")
    with Session(engine) as db:
        first=st.save(db,location_id=1,area="FOH",week_start=date(2027,1,1),
            actor_id=1,expected_version=None,snapshot=valid,action="SAVE_DRAFT")
        assert first.version==1 and first.status=="DRAFT"
        db.commit()
    with Session(engine) as db:
        assert st.current(db,1,"FOH",date(2027,1,1)).snapshot==valid
        c=st.save(db,location_id=1,area="FOH",week_start=date(2027,1,1),
            actor_id=2,expected_version=1,snapshot=valid,action="CONSOLIDATE")
        assert c.version==2 and c.status=="CONSOLIDATED"
        db.commit()
    with Session(engine) as db:
        try:st.save(db,location_id=1,area="FOH",week_start=date(2027,1,1),
            actor_id=3,expected_version=1,snapshot=valid,action="SAVE_DRAFT")
        except st.ShiftConflict:pass
        else:raise AssertionError("Concurrent edits were silently overwritten")
        db.rollback()
        revisions=db.scalars(select(st.ShiftWeekRevision).order_by(st.ShiftWeekRevision.version)).all()
        assert [r.action for r in revisions]==["SAVE_DRAFT","CONSOLIDATE"]
        assert [r.version for r in revisions]==[1,2]
        assert all(r.snapshot==valid for r in revisions)
        assert st.current(db,1,"FOH",date(2027,1,1)).status=="CONSOLIDATED"
    with Session(engine) as db:
        other=st.save(db,location_id=2,area="BOH",week_start=date(2027,1,8),
            actor_id=1,expected_version=None,snapshot=valid,action="CONSOLIDATE")
        db.commit()
        assert other.version==1
    print("SHIFT_CENTRAL_STORAGE_HISTORY_AND_CONCURRENCY_PASS",flush=True)

if __name__=="__main__":run()
