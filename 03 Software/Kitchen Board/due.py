"""The standard release time of a kitchen ticket (Pino, 13 Dec 2026), from the POS rules of service.

The rules are saved on RF-One (Restaurant > POS > Rules of service) in pos_service_rules: per Clover
category its preparation minutes, plus the standard minutes and the extra seconds per further dish.
A ticket is due after the longest preparation minutes among its dishes (the standard minutes for a
dish whose category has none) plus the extra seconds for every dish after the first. Nothing is
assumed: with no minutes saved there is no due time and the board shows only the elapsed minutes.
"""
import json
import math

from sqlalchemy import text


def _plain(name):
    return ' '.join((name or '').casefold().replace('-', ' ').split())


def load_rules(db, location_id):
    """The saved rules, or None (none saved, or the table is not there yet). Never breaks the board."""
    try:
        with db.begin_nested():
            raw = db.execute(text('select rules from pos_service_rules where location_id = :l'),
                             {'l': location_id}).scalar()
    except Exception:
        return None
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        return None
    cats = raw.get('categories') if isinstance(raw.get('categories'), dict) else {}
    minutes = {_plain(c.get('name')): c.get('minutes') for c in cats.values()
               if isinstance(c, dict) and c.get('name') and isinstance(c.get('minutes'), int)}
    standard = raw.get('standard_minutes') if isinstance(raw.get('standard_minutes'), int) else None
    extra = raw.get('extra_seconds') if isinstance(raw.get('extra_seconds'), int) else 0
    return {'minutes': minutes, 'standard': standard, 'extra': max(0, extra)}


def due_minutes(lines, category_lookup, rules):
    """Minutes from the ticket's arrival to its standard release; None when no minutes apply."""
    if not rules or not lines:
        return None
    each = []
    for line in lines:
        names = category_lookup.get(line.get('id'), line.get('categories', [])) or []
        found = next((rules['minutes'][_plain(n)] for n in names if _plain(n) in rules['minutes']), None)
        each.append(found if found is not None else rules['standard'])
    known = [x for x in each if x is not None]
    if not known:
        return None
    return max(known) + math.ceil(rules['extra'] * (len(lines) - 1) / 60)
