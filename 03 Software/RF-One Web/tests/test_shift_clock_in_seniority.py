"""Shift staff ordering: only earliest imported Shift.clock_in, calendar day,
then alphabetic name within grade. Disposable in-memory DB; no prod writes.
"""
from __future__ import annotations

from types import SimpleNamespace
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
import rf_shift

engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
with engine.begin() as db:
    db.execute(text("""
        CREATE TABLE shifts (
          employee_id INTEGER NOT NULL,
          clock_in TIMESTAMP,
          id INTEGER PRIMARY KEY
        )
    """))
    for employee_id, stamp in [
        (1,"2026-12-25 01:15:00"), # Server Zoe: local December 24
        (1,"2026-12-27 18:00:00"), # Later, must be ignored
        (2,"2026-12-24 20:00:00"), # Server Abby: local December 24
        (3,"2026-12-25 18:00:00"), # Server Bob: local December 25
        (4,"2026-12-28 12:00:00"), # Host Zane
        (5,"2026-12-28 23:00:00"), # Host Alice, same calendar day as Zane
        (6,"2026-12-31 13:00:00"), # Manager independent grade
        (9,"2026-12-25 02:30:00"), # Server Aaron, local December 24 (UTC date December 25)
        (8,None),                 # No observed first clock-in
    ]:
        db.execute(text("INSERT INTO shifts (employee_id,clock_in) VALUES (:id,:stamp)"),
                   {"id":employee_id,"stamp":stamp})

people={
  1:"Zoe Server",
  2:"Abby Server",
  3:"Bob Server",
  4:"Zane Host",
  5:"Alice Host",
  6:"Mary Manager",
  7:"No Clock Server",
  9:"Aaron Server",
}
roles={1:"Server",2:"Server",3:"Server",4:"Host",5:"Host",6:"Manager",7:"Server",9:"Server"}
items=[SimpleNamespace(id=pid,display_name=name) for pid,name in people.items()]
old_options=rf_shift.directory.employee_options
old_roles=rf_shift._all_site_roles
try:
    rf_shift.directory.employee_options=lambda db,location_ids:items
    rf_shift._all_site_roles=lambda db,site_info: {k:[(role,"FOH")] for k,role in roles.items()}
    with Session(engine) as db:
        observed=rf_shift._tenure_dates(db,people)
        assert observed[1].isoformat()=="2026-12-24",observed
        assert observed[9].isoformat()=="2026-12-24",observed
        assert observed[3].isoformat()=="2026-12-25",observed
        assert observed.get(7) is None,observed
        roster,missing=rf_shift.roster_for_area(db,{"location_id":1,"company_id":99},"FOH")
    assert missing==0,missing
    assert [(x["role"],x["name"]) for x in roster]==[
        ("Manager","Mary Manager"),
        ("Server","Aaron Server"),
        ("Server","Abby Server"),
        ("Server","Zoe Server"),
        ("Server","Bob Server"),
        ("Server","No Clock Server"),
        ("Host","Alice Host"),
        ("Host","Zane Host"),
    ],roster
    assert next(x for x in roster if x["id"]==7)["seniority"] is None
    assert next(x for x in roster if x["id"]==1)["seniority"]=="2026-12-24"
    print("SHIFT_CLOCK_IN_ONLY_ORDER_TEST_PASS",flush=True)
finally:
    rf_shift.directory.employee_options=old_options
    rf_shift._all_site_roles=old_roles
