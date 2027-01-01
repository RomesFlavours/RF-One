#!/usr/bin/env python
"""Legal Entity / Workweek UI relocation — isolated SQLite regression.

Preserves the canonical Restaurant WorkweekDefinition and its history;
never touches production or the AWS database.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from datetime import time

BASE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA = os.path.abspath(os.path.join(BASE, "..", "RF-One Data Store"))
for path in (BASE, DATA):
    if path not in sys.path:
        sys.path.insert(0, path)

fd, database = tempfile.mkstemp(suffix=".db", prefix="rfone_workweek_legal_entity_")
os.close(fd)
os.remove(database)
os.environ["RFONE_DATABASE_URL"] = "sqlite:///" + database
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "legal-entity-workweek-ui-test"

from rfone_data_store.database import run_migrations_to_head  # noqa: E402
run_migrations_to_head(os.environ["RFONE_DATABASE_URL"])

import app as web  # noqa: E402
from db import SessionFactory  # noqa: E402
from rfone_data_store import models as m, rfone_account_service as accounts  # noqa: E402
from rfone_data_store.payroll_calculation import workweek  # noqa: E402

def csrf(html):
    match = re.search(r'name="csrf_token" value="([^"]+)"', html.decode())
    assert match
    return match.group(1)

def login(client, username, password):
    page = client.get("/login")
    return client.post("/login", data={
        "username": username, "password": password,
        "csrf_token": csrf(page.data)})

try:
    with SessionFactory() as db:
        accounts.create_account(db, username="admin", display_name="Admin",
                                password="Password123!", status="ACTIVE", is_admin=True)
        accounts.create_account(db, username="staff", display_name="Staff",
                                password="Password123!", status="ACTIVE", is_admin=False)
        ent = m.LegalEntity(legal_name="Test WP LLC", status="ACTIVE")
        other = m.LegalEntity(legal_name="Unrelated LLC", status="ACTIVE")
        db.add_all([ent, other]); db.flush()
        r = m.Restaurant(name="Rome's Flavours WP", legal_entity_id=ent.id)
        merchant = m.Merchant(name="WP")
        db.add_all([r, merchant]); db.flush()
        loc = m.Location(merchant_id=merchant.id, name="Winter Park",
                         timezone="America/New_York", operating_day_cutoff_time=time(4))
        db.add(loc); db.flush()
        db.add(m.RestaurantLocation(restaurant_id=r.id, location_id=loc.id))
        db.commit()
        ids = (ent.id, other.id, r.id)
    ent_id, other_id, restaurant_id = ids
    admin = web.app.test_client()
    staff = web.app.test_client()
    login(admin, "admin", "Password123!")
    login(staff, "staff", "Password123!")
    home = admin.get("/")
    assert home.status_code == 200
    assert b'href="/admin/workweek"' not in home.data
    assert b'href="/admin/legal-entities"' in home.data

    form = admin.get(f"/admin/legal-entities/{ent_id}/edit")
    assert form.status_code == 200
    assert b"Locations" in form.data
    assert b"Winter Park" in form.data
    assert b"Not configured" in form.data
    assert f'/admin/workweek/{restaurant_id}'.encode() in form.data
    other_page = admin.get(f"/admin/legal-entities/{other_id}/edit")
    assert other_page.status_code == 200
    assert b"Rome&#39;s Flavours WP" not in other_page.data
    assert f'/admin/workweek/{restaurant_id}'.encode() not in other_page.data

    cannot = staff.get(f"/admin/legal-entities/{ent_id}/edit")
    assert cannot.status_code == 403
    forbidden = staff.post(f"/admin/workweek/{restaurant_id}", data={
        "start_weekday": "0", "effective_business_date": "2027-01-04"})
    assert forbidden.status_code == 403

    wrong = admin.post(f"/admin/workweek/{restaurant_id}", data={
        "start_weekday": "0", "effective_business_date": "2027-01-05",
        "csrf_token": csrf(form.data)})
    assert wrong.status_code in (302, 303)
    assert f"/admin/legal-entities/{ent_id}/edit" in wrong.headers["Location"]
    with SessionFactory() as db:
        assert workweek.workweek_definitions_for(db, restaurant_id) == []

    valid = admin.post(f"/admin/workweek/{restaurant_id}", data={
        "start_weekday": "0", "effective_business_date": "2027-01-04",
        "csrf_token": csrf(form.data)})
    assert valid.status_code in (302, 303)
    assert f"/admin/legal-entities/{ent_id}/edit" in valid.headers["Location"]
    with SessionFactory() as db:
        history = workweek.workweek_definitions_for(db, restaurant_id)
        assert len(history) == 1 and history[0].start_weekday == 0
    after = admin.get(f"/admin/legal-entities/{ent_id}/edit")
    assert after.status_code == 200
    assert b"Monday" in after.data
    assert b"Workweek history (1)" in after.data
    print("PASS: Workweek moved to Legal Entity, retained history and authorization")
finally:
    for suffix in ("", "-wal", "-shm", "-journal"):
        try: os.remove(database + suffix)
        except FileNotFoundError: pass
