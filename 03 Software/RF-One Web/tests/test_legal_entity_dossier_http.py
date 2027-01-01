#!/usr/bin/env python3
"""Full Legal Entity dossier acceptance regression, isolated disposable SQLite."""
from __future__ import annotations
import hashlib, os, re, sys, tempfile, time
from datetime import time as wall_time

ROOT=os.path.abspath(os.path.join(os.path.dirname(__file__),".."))
DATA=os.path.abspath(os.path.join(ROOT,"..","RF-One Data Store"))
for directory in (ROOT,DATA):
    if directory not in sys.path:
        sys.path.insert(0,directory)
fd,path=tempfile.mkstemp(suffix=".db",prefix="rfone_legal_dossier_")
os.close(fd);os.remove(path)
os.environ["RFONE_DATABASE_URL"]="sqlite:///"+path
os.environ["RFONE_WEB_TEST_SECRET_KEY"]="temporary-test-only-legal-dossier"
os.environ["RFONE_STAGING_WORLD_MODE"]="1"
os.environ["RFONE_STAGING_MODE"]="management"
os.environ["RFONE_REGISTRY_DUPLICATE_WATCH"]="0"
os.environ["RFONE_MONTHLY_STAFF_CHECK"]="0"
os.environ["RFONE_STAGING_DB_HOST"]="test-staging-db.local"
os.environ["RFONE_LEGAL_WORKWEEK_PREVIEW"]="1"
TOKEN="fixture-only-legal-test-token"
os.environ["RFONE_LEGAL_WORKWEEK_PREVIEW_HASH"]=hashlib.sha256(TOKEN.encode()).hexdigest()
os.environ["RFONE_LEGAL_WORKWEEK_PREVIEW_EXPIRES"]=str(int(time.time()+3600))
from rfone_data_store.database import run_migrations_to_head
run_migrations_to_head(os.environ["RFONE_DATABASE_URL"])
import app as web
web.app.testing=True  # prevent unrelated background Registry writes during this regression
from db import SessionFactory
from rfone_data_store import models as m,legal_entity_registry as reg

def csrf(response):
    result=re.search(r'name="csrf_token" value="([^"]+)"',response.data.decode())
    assert result,"Missing CSRF token"
    return result.group(1)

try:
    with SessionFactory() as db:
        legal=m.LegalEntity(legal_name="RF-Mount Dora",status="ACTIVE")
        unlinked=m.LegalEntity(legal_name="Other Corporation",status="ACTIVE")
        merchant=m.Merchant(name="MD Merchant")
        db.add_all([legal,unlinked,merchant]);db.flush()
        restaurant=m.Restaurant(name="Rome's Flavours - MD",legal_entity_id=legal.id)
        not_yet=m.Restaurant(name="RF Other",legal_entity_id=None)
        db.add_all([restaurant,not_yet]);db.flush()
        location=m.Location(name="Mount Dora",merchant_id=merchant.id,
                            timezone="America/New_York",operating_day_cutoff_time=wall_time(4))
        db.add(location);db.flush()
        db.add(m.RestaurantLocation(restaurant_id=restaurant.id,location_id=location.id))
        entity_id,location_id,not_yet_id=legal.id,location.id,not_yet.id
        db.commit()
    client=web.app.test_client()
    assert client.get(f"/uat/legal-entities/{entity_id}/edit").status_code==403
    assert client.get("/uat/legal-entities/invite").status_code==200
    assert client.post("/uat/legal-entities/invite",json={"token":TOKEN}).status_code==200
    assert client.get("/admin/legal-entities").status_code in (302,303)  # UAT is not an admin session
    url=f"/uat/legal-entities/{entity_id}/edit"
    page=client.get(url)
    assert page.status_code==200,(page.status_code,page.data[:800])
    for section in ("Company","Locations","Licenses","Insurance","Documents","Workweek","Opening Hours"):
        assert section.encode() in page.data,section
    token=csrf(page)
    save=client.post(f"/uat/legal-entities/{entity_id}/company",data={
        "csrf_token":token,"legal_name":"RF-Mount Dora","status":"ACTIVE",
        "legal_form":"LLC","incorporation_state":"FL",
        "incorporation_date":"2026-01-01",
        "sunbiz_document_number":"L123456789",
        "ein":"123456789","registered_agent_name":"Test Agent",
        "email":"office@example.com","website":"https://example.com"})
    assert save.status_code in (302,303)
    with SessionFactory() as db:
        p=reg.company_profile(db,entity_id)
        assert p.legal_form=="LLC" and p.ein=="12-3456789"
    rendered=client.get(url)
    assert rendered.status_code==200
    assert b"LLC" in rendered.data and b"12-3456789" not in rendered.data

    invalid={
        "csrf_token":csrf(rendered),"street_address":"111 Test Street",
        "city":"Mount Dora","state":"FL","postal_code":"32757",
        "open_0":"22:00","close_0":"11:00",
        **{f"closed_{day}":"1" for day in range(1,7)}
    }
    result=client.post(f"/uat/legal-entities/{entity_id}/locations/{location_id}",data=invalid)
    assert result.status_code in (302,303)
    with SessionFactory() as db:
        assert reg.location_profile(db,location_id) is None
    good=dict(invalid,open_0="11:00",close_0="22:00")
    result=client.post(f"/uat/legal-entities/{entity_id}/locations/{location_id}",data=good)
    assert result.status_code in (302,303)
    with SessionFactory() as db:
        hours=reg.hours_by_location(db,location_id)
        assert len(hours)==7
        assert hours[0].opening_time.hour==11 and hours[0].closing_time.hour==22
        assert hours[1].closed and hours[1].opening_time is None
        assert reg.location_profile(db,location_id).street_address=="111 Test Street"
    saved=client.post(f"/uat/legal-entities/{entity_id}/compliance",data={
        "csrf_token":csrf(client.get(url)),
        "kind":"LICENSE","name":"DBPR Food Service",
        "location_id":str(location_id),
        "registration_number":"TEST-123",
        "issuing_authority":"DBPR",
        "effective_date":"2027-01-01","expiration_date":"2027-12-31",
        "status":"ACTIVE"})
    assert saved.status_code in (302,303)
    with SessionFactory() as db:
        docs=reg.records_for_entity(db,entity_id)
        assert len(docs)==1 and docs[0].kind=="LICENSE"
        assert docs[0].location_id==location_id
    assert b"DBPR Food Service" in client.get(url).data
    link=client.post(f"/uat/legal-entities/{entity_id}/link-restaurant",data={
        "csrf_token":csrf(client.get(url)),
        "restaurant_id":str(not_yet_id),"confirm_link":"yes"})
    assert link.status_code in (302,303)
    with SessionFactory() as db:
        assert db.get(m.Restaurant,not_yet_id).legal_entity_id==entity_id
    print("PASS dossier: visibility, restricted access, company/EIN, seven-day hours, validation, license, explicit linking")
finally:
    for suffix in ("","-wal","-shm","-journal"):
        try:os.remove(path+suffix)
        except FileNotFoundError:pass
