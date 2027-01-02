"""Regression: official Location opening hours define 1h Gantt margins.

Run without real database; the SQLAlchemy statements use the canonical
LocationOpeningHour model and a fake read-only session with controlled rows.
"""
from __future__ import annotations
from datetime import time
from types import SimpleNamespace
from rf_shift_schedule import site_day_windows

class Session:
    def __init__(self,rows):
        self.rows=rows
    def scalars(self,_):
        return iter(self.rows)

def setting(weekday,opening,closing,closed=False,nextday=False):
    return SimpleNamespace(weekday=weekday,opening_time=opening,
            closing_time=closing,closed=closed,closes_next_day=nextday)

def test():
    empty=site_day_windows(Session([]),1)
    assert len(empty)==7
    assert all(d["provisional"] and not d["configured"] and d["start"]==20 and d["end"]==48 for d in empty)
    rows=[
      setting(4,time(11,0),time(22,0)),           # Fri 10:00 -> 23:00
      setting(5,time(9,0),time(1,0),nextday=True),  # Sat 08:00 -> 02:00 +1d
      setting(6,time(12,0),time(23,30)),          # Sun 11:00 -> 00:30 +1d
      setting(0,None,None,closed=True),           # Mon closed
      setting(1,time(0,30),time(4,30)),          # Tue -1d 23:30 -> 05:30
      setting(2,time(10,15),time(19,45)),        # Wed round outward, not inward
    ]
    days=site_day_windows(Session(rows),2)
    assert [d["weekday"] for d in days]==[4,5,6,0,1,2,3]
    assert (days[0]["start"],days[0]["end"])==(20,46),days[0]
    assert (days[1]["start"],days[1]["end"])==(16,52),days[1]
    assert (days[2]["start"],days[2]["end"])==(22,49),days[2]
    assert days[3]["closed"] and days[3]["start"] is None
    assert (days[4]["start"],days[4]["end"])==(-1,11),days[4]
    assert (days[5]["start"],days[5]["end"])==(18,42),days[5]
    assert days[6]["provisional"] and days[6]["start"]==20
    assert sum(1 for x in days if x["configured"])==6
    print("SHIFT_CANONICAL_OPENING_HOURS_TEST_PASS",flush=True)

if __name__=="__main__":test()
