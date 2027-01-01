"""Read-only Gantt window from canonical Legal Entity -> Location opening hours.

The source is rfone_location_opening_hours. No schedule or opening hours are
stored in Shift. Staging may show a labelled *provisional* window where an
admin has not yet configured a Location's official hours.
"""
from __future__ import annotations
from sqlalchemy import select
from rfone_data_store.legal_entity_registry import LocationOpeningHour

# Existing preview start/end only for sites whose official hours are missing.
# NEVER describe these as official hours or write them to the Legal Entity.
PREVIEW_START, PREVIEW_END = 20, 48  # 10:00 - 24:00
WEEKDAY_SEQUENCE = (4, 5, 6, 0, 1, 2, 3)  # Friday -> Thursday


def _half_hours(time_value):
    return time_value.hour * 2 + (time_value.minute / 30)


def site_day_windows(db, location_id):
    """Seven Friday-to-Thursday windows, strict 1h margin, half-hour rounding.

    Time slots are measured from the local civil day 00:00: values >=48 denote
    the following day (24:00=48). Values <0 denote the prior day. Server does
    not infer absent hours, holidays or special closures.
    """
    values = {row.weekday: row for row in db.scalars(
        select(LocationOpeningHour).where(LocationOpeningHour.location_id == location_id))}
    days = []
    for weekday in WEEKDAY_SEQUENCE:
        row = values.get(weekday)
        if row is None:
            days.append(dict(weekday=weekday, configured=False, closed=False,
                             start=PREVIEW_START, end=PREVIEW_END,
                             open=None, close=None, provisional=True))
            continue
        if row.closed:
            days.append(dict(weekday=weekday, configured=True, closed=True,
                             start=None, end=None, open=None, close=None, provisional=False))
            continue
        if row.opening_time is None or row.closing_time is None:
            # Defensive: incomplete records are NOT silently treated as 00:00.
            days.append(dict(weekday=weekday, configured=False, closed=False,
                             start=PREVIEW_START, end=PREVIEW_END,
                             open=None, close=None, provisional=True))
            continue
        open_slot = _half_hours(row.opening_time)
        close_slot = _half_hours(row.closing_time)
        if row.closes_next_day:
            close_slot += 48
        if close_slot <= open_slot:
            # Invalid source data must not create a fake 24-hour window.
            days.append(dict(weekday=weekday, configured=False, closed=False,
                             start=PREVIEW_START, end=PREVIEW_END,
                             open=None, close=None, provisional=True))
            continue
        from math import floor, ceil
        start = floor(open_slot - 2)
        end = ceil(close_slot + 2)
        days.append(dict(weekday=weekday, configured=True, closed=False,
                         start=start, end=end, open=row.opening_time.strftime("%H:%M"),
                         close=row.closing_time.strftime("%H:%M"),
                         closes_next_day=bool(row.closes_next_day), provisional=False))
    return days
