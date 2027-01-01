"""Check staging-only passwordless preview and scoped Workweek updates."""
from __future__ import annotations
import hashlib
import os
import re
import sys
import tempfile
import time
from datetime import time as clock_time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA = os.path.abspath(os.path.join(ROOT, "..", "RF-One Data Store"))
for p in (ROOT, DATA):
    if p not in sys.path: sys.path.insert(0, p)

fd, file = tempfile.mkstemp(suffix=".db", prefix="rfone_legal_workweek_uat_")
os.close(fd)
os.remove(file)
os.environ["RFONE_DATABASE_URL"] = "sqlite:///" + file
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "isolated-legal-workweek-test-key"
os.environ["RFONE_STAGING_WORLD_MODE"] = "1"
os.environ["RFONE_STAGING_MODE"] = "management"
os.environ["RFONE_STAGING_DB_HOST"] = "rfone-staging-test.local"
os.environ["RFONE_LEGAL_WORKWEEK_PREVIEW"] = "1"
TOKEN = "only-fixture-not-real-u-at-token"
os.environ["RFONE_LEGAL_WORKWEEK_PREVIEW_HASH"] = hashlib.sha256(TOKEN.encode()).hexdigest()
os.environ["RFONE_LEGAL_WORKWEEK_PREVIEW_EXPIRES"] = str(int(time.time()+7200))

from rfone_data_store.database import run_migrations_to_head
run_migrations_to_head(os.environ["RFONE_DATABASE_URL"])
import app as web
from db import SessionFactory
from rfone_data_store import models as m
from rfone_data_store.payroll_calculation import workweek

def csrf(body):
    match = re.search(r'name="csrf_token" value="([^"]+)"', body.decode())
    assert match
    return match.group(1)

try:
    with SessionFactory() as db:
        entity=m.LegalEntity(legal_name="RF Mount Dora",status="ACTIVE")
        other=m.LegalEntity(legal_name="Other Entity",status="ACTIVE")
        merchant=m.Merchant(name="RF MD")
        db.add_all([entity,other,merchant]);db.flush()
        restaurant=m.Restaurant(name="Rome's Flavours MD",legal_entity_id=entity.id)
        db.add(restaurant);db.flush()
        site=m.Location(merchant_id=merchant.id,name="Mount Dora",
                        timezone="America/New_York",operating_day_cutoff_time=clock_time(4))
        db.add(site);db.flush()
        db.add(m.RestaurantLocation(restaurant_id=restaurant.id,location_id=site.id))
        db.commit()
        eid=entity.id; rid=restaurant.id; other_id=other.id
    client=web.app.test_client()
    assert client.get("/uat/legal-entities").status_code==403
    assert client.get("/uat/legal-entities/invite").status_code==200
    assert client.post("/uat/legal-entities/invite",json={"token":"wrong"}).status_code==403
    ok=client.post("/uat/legal-entities/invite",json={"token":TOKEN})
    assert ok.status_code==200,ok.status_code
    assert client.get("/admin/legal-entities").status_code in (302,303), "UAT is not an admin RF-One session"
    listing=client.get("/uat/legal-entities")
    assert listing.status_code==200
    assert b"RF Mount Dora" in listing.data
    assert f"/uat/legal-entities/{eid}/edit".encode() in listing.data
    edit=client.get(f"/uat/legal-entities/{eid}/edit")
    assert edit.status_code==200
    assert b"Locations" in edit.data
    assert b"Workweek" in edit.data
    assert f"/uat/legal-entities/{eid}/workweek/{rid}".encode() in edit.data
    wrong=client.post(f"/uat/legal-entities/{other_id}/workweek/{rid}",data={
        "csrf_token":csrf(edit.data),"start_weekday":"0",
        "effective_business_date":"2027-01-04"})
    assert wrong.status_code==404
    bad=client.post(f"/uat/legal-entities/{eid}/workweek/{rid}",data={
        "csrf_token":csrf(edit.data),"start_weekday":"0",
        "effective_business_date":"2027-01-05"})
    assert bad.status_code in (302,303)
    with SessionFactory() as db:
        assert not workweek.workweek_definitions_for(db,rid)
    good=client.post(f"/uat/legal-entities/{eid}/workweek/{rid}",data={
        "csrf_token":csrf(edit.data),"start_weekday":"0",
        "effective_business_date":"2027-01-04"})
    assert good.status_code in (302,303)
    with SessionFactory() as db:
        history=workweek.workweek_definitions_for(db,rid)
        assert len(history)==1 and history[0].start_weekday==0
    print("PASS UAT preview: invite, scope, rejection, save, history.")
finally:
    for suffix in ("","-wal","-shm","-journal"):
        try:os.remove(file+suffix)
        except FileNotFoundError:pass
