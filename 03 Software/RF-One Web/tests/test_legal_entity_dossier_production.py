#!/usr/bin/env python
"""Production Legal Entity dossier regression against disposable SQLite only."""
from __future__ import annotations
import os, re, sys, tempfile
from datetime import time
from cryptography.fernet import Fernet

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.normpath(os.path.join(HERE, ".."))
DATA = os.path.normpath(os.path.join(WEB, "..", "RF-One Data Store"))
for d in (WEB, DATA):
    if d not in sys.path: sys.path.insert(0, d)

fd, dbfile = tempfile.mkstemp(suffix=".db", prefix="rfone_test_legal_dossier_")
os.close(fd); os.remove(dbfile)
os.environ["RFONE_DATABASE_URL"] = "sqlite:///" + dbfile
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "test-key-dossier"
os.environ["RFONE_REGISTRY_DUPLICATE_WATCH"] = "0"
os.environ["RFONE_MONTHLY_STAFF_CHECK"] = "0"
os.environ["RFONE_EMPLOYEE_BANKING_KEY"] = Fernet.generate_key().decode("ascii")

from rfone_data_store.database import run_migrations_to_head
run_migrations_to_head(os.environ["RFONE_DATABASE_URL"])
from legal_entity_dossier_wsgi import app
from db import SessionFactory
from rfone_data_store import models as m, rfone_account_service as accounts
from rfone_data_store import legal_entity_registry as registry
from rfone_data_store.payroll_calculation import workweek
app.testing = True

def csrf(response):
    match=re.search(r'name="csrf_token" value="([^"]+)"',response.data.decode())
    assert match,"No CSRF token"
    return match.group(1)

def login(client,user,pwd):
    page=client.get("/login")
    assert page.status_code==200
    response=client.post("/login",data={"username":user,"password":pwd,"csrf_token":csrf(page)})
    assert response.status_code in (302,303),(user,response.status_code)

try:
    with SessionFactory() as db:
        accounts.create_account(db, username="dossier-admin",display_name="Dossier Admin",
                                password="Admin123!Test",status="ACTIVE",is_admin=True)
        accounts.create_account(db, username="dossier-user",display_name="Other User",
                                password="User123!Test",status="ACTIVE",is_admin=False)
        legal=m.LegalEntity(legal_name="RF-Mount Dora",status="ACTIVE")
        other=m.LegalEntity(legal_name="Other Company",status="ACTIVE")
        source=m.Merchant(name="Restaurant Merchant")
        db.add_all([legal,other,source]);db.flush()
        restaurant=m.Restaurant(name="Rome's Flavours MD",legal_entity_id=legal.id)
        free_restaurant=m.Restaurant(name="Future restaurant",legal_entity_id=None)
        db.add_all([restaurant,free_restaurant]);db.flush()
        location=m.Location(merchant_id=source.id,name="Mount Dora",
                            timezone="America/New_York",operating_day_cutoff_time=time(4))
        db.add(location);db.flush()
        db.add(m.RestaurantLocation(restaurant_id=restaurant.id,location_id=location.id))
        ids=(legal.id,other.id,restaurant.id,free_restaurant.id,location.id)
        db.commit()
    entity_id,other_id,restaurant_id,free_restaurant_id,location_id=ids
    admin=app.test_client();plain=app.test_client()
    login(admin,"dossier-admin","Admin123!Test")
    login(plain,"dossier-user","User123!Test")
    page=admin.get(f"/admin/legal-entities/{entity_id}/edit")
    assert page.status_code==200,page.status_code
    for title in (b"Company",b"Locations",b"Opening Hours",b"Licenses",b"Insurance",b"Documents",b"Workweek"):
        assert title in page.data,title
    assert plain.get(f"/admin/legal-entities/{entity_id}/edit").status_code==403
    assert plain.post(f"/admin/legal-entities/{entity_id}/locations/{location_id}").status_code==403
    assert admin.get("/uat/legal-entities/invite").status_code==404
    entity_form={
        "legal_name":"RF-Mount Dora","status":"ACTIVE",
        "legal_form":"LLC","incorporation_state":"Florida",
        "sunbiz_document_number":"L0123456789","ein":"12-3456789",
        "registered_agent_name":"Agent Name",
        "email":"office@example.com","website":"https://example.com",
        "csrf_token":csrf(page)}
    response=admin.post(f"/admin/legal-entities/{entity_id}/edit",data=entity_form)
    assert response.status_code in (302,303)
    with SessionFactory() as db:
        value=registry.company_profile(db,entity_id)
        assert value and value.legal_form=="LLC" and value.ein_last4=="6789"
        assert value.ein_ciphertext and "12-3456789" not in value.ein_ciphertext
        assert Fernet(os.environ["RFONE_EMPLOYEE_BANKING_KEY"].encode()).decrypt(value.ein_ciphertext.encode())==b"12-3456789"
    p=admin.get(f"/admin/legal-entities/{entity_id}/edit")
    assert b"12-3456789" not in p.data and b"6789" in p.data
    form={"csrf_token":csrf(p),"street_address":"Test Avenue",
          "open_0":"11:00","close_0":"22:30",
          **{f"closed_{d}":"1" for d in range(1,7)}}
    invalid=dict(form,close_0="10:00")
    response=admin.post(f"/admin/legal-entities/{entity_id}/locations/{location_id}",data=invalid)
    assert response.status_code in (302,303)
    with SessionFactory() as db:
        assert registry.location_profile(db,location_id) is None
    response=admin.post(f"/admin/legal-entities/{entity_id}/locations/{location_id}",data=form)
    assert response.status_code in (302,303)
    with SessionFactory() as db:
        hours=registry.hours_by_location(db,location_id)
        assert len(hours)==7 and hours[0].opening_time.hour==11 and hours[0].closing_time.minute==30
        assert all(hours[d].closed for d in range(1,7))
    license_form={
        "csrf_token":csrf(admin.get(f"/admin/legal-entities/{entity_id}/edit")),
        "kind":"LICENSE","location_id":str(location_id),"name":"DBPR Food Service",
        "registration_number":"TEST-LICENSE","issuing_authority":"DBPR",
        "effective_date":"2027-01-01","expiration_date":"2027-12-31"}
    response=admin.post(f"/admin/legal-entities/{entity_id}/compliance",data=license_form)
    assert response.status_code in (302,303)
    with SessionFactory() as db:
        rows=registry.records_for_entity(db,entity_id)
        assert len(rows)==1 and rows[0].location_id==location_id
    assert b"DBPR Food Service" in admin.get(f"/admin/legal-entities/{entity_id}/edit").data
    workweek_data={"csrf_token":csrf(admin.get(f"/admin/legal-entities/{entity_id}/edit")),
                   "start_weekday":"0","effective_business_date":"2027-01-04"}
    update=admin.post(f"/admin/workweek/{restaurant_id}",data=workweek_data)
    assert update.status_code in (302,303)
    assert f"/admin/legal-entities/{entity_id}/edit" in update.headers["Location"]
    with SessionFactory() as db:
        definitions=workweek.workweek_definitions_for(db,restaurant_id)
        assert len(definitions)==1 and definitions[0].start_weekday==0
    main=admin.get("/")
    assert main.status_code==200 and b'href="/admin/workweek"' not in main.data
    other_page=admin.get(f"/admin/legal-entities/{other_id}/edit")
    assert other_page.status_code==200
    assert b"Test Avenue" not in other_page.data
    print("PASS: company, encrypted EIN, location weekly hours, license, Workweek history, access control, Home",flush=True)
finally:
    for suffix in ("","-wal","-shm","-journal"):
        try:os.remove(dbfile+suffix)
        except FileNotFoundError:pass
