"""Canonical Legal Entity dossier and Location operating-hours / compliance records.

Core owning objects remain the existing LegalEntity, Restaurant and Location.
This module adds information, never duplicates or redefines their identities.
DDL is supplied by a separate Alembic migration; importing this module does
NOT create tables or alter the database.
"""
from __future__ import annotations

import re
import os
from cryptography.fernet import Fernet
from datetime import date, datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, Integer, String, Text, Time, UniqueConstraint, func, select
from .models import Base

class LegalEntityProfile(Base):
    __tablename__ = "rfone_legal_entity_profiles"
    legal_entity_id = Column(Integer, ForeignKey("legal_entities.id", ondelete="CASCADE"), primary_key=True)
    legal_form = Column(String(60))
    incorporation_state = Column(String(60))
    incorporation_date = Column(Date)
    sunbiz_document_number = Column(String(80))
    ein_ciphertext = Column(String(500))  # Fernet authenticated ciphertext, never raw EIN
    ein_last4 = Column(String(4))  # Only masked projection in templates
    registered_agent_name = Column(String(160))
    registered_agent_address = Column(String(400))
    principal_address = Column(String(400))
    mailing_address = Column(String(400))
    phone = Column(String(50))
    email = Column(String(255))
    website = Column(String(255))
    contact_person = Column(String(160))
    notes = Column(Text)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

class LocationProfile(Base):
    __tablename__ = "rfone_location_profiles"
    location_id = Column(Integer, ForeignKey("locations.id", ondelete="CASCADE"), primary_key=True)
    trade_name = Column(String(255))
    street_address = Column(String(255))
    address_line_2 = Column(String(255))
    city = Column(String(120))
    state = Column(String(60))
    postal_code = Column(String(30))
    country = Column(String(90))
    phone = Column(String(50))
    email = Column(String(255))
    website = Column(String(255))
    seats_indoor = Column(Integer)
    seats_outdoor = Column(Integer)
    public_notes = Column(Text)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

class LocationOpeningHour(Base):
    __tablename__ = "rfone_location_opening_hours"
    __table_args__ = (CheckConstraint("weekday >= 0 AND weekday <= 6", name="ck_location_opening_weekday"),)
    location_id = Column(Integer, ForeignKey("locations.id", ondelete="CASCADE"), primary_key=True)
    weekday = Column(Integer, primary_key=True)  # 0=Monday, 6=Sunday
    closed = Column(Boolean, nullable=False, default=True)
    opening_time = Column(Time)
    closing_time = Column(Time)
    closes_next_day = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

class LegalComplianceRecord(Base):
    __tablename__ = "rfone_legal_compliance_records"
    __table_args__ = (CheckConstraint("kind IN ('LICENSE','INSURANCE','CONTRACT','DOCUMENT')", name="ck_legal_record_kind"),)
    id = Column(Integer, primary_key=True)
    legal_entity_id = Column(Integer, ForeignKey("legal_entities.id", ondelete="CASCADE"), nullable=False, index=True)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=True)
    kind = Column(String(20), nullable=False)
    name = Column(String(255), nullable=False)
    issuing_authority = Column(String(255))
    registration_number = Column(String(140))
    effective_date = Column(Date)
    expiration_date = Column(Date)
    status = Column(String(40))
    contact = Column(String(160))
    document_url = Column(String(500))
    notes = Column(Text)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

KINDS = ("LICENSE", "INSURANCE", "CONTRACT", "DOCUMENT")
WEEKDAYS = ("Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday")
PROFILE_FIELDS = ("legal_form","incorporation_state","incorporation_date","sunbiz_document_number",
                  "registered_agent_name","registered_agent_address","principal_address","mailing_address",
                  "phone","email","website","contact_person","notes")
LOCATION_FIELDS = ("trade_name","street_address","address_line_2","city","state","postal_code","country",
                   "phone","email","website","seats_indoor","seats_outdoor","public_notes")

def _clean(raw, maxlen=500):
    value = str(raw or "").strip()
    if len(value)>maxlen or any(ord(char)<32 for char in value):
        raise ValueError("Invalid or overlong field.")
    return value or None

def _date(raw):
    value = _clean(raw, 16)
    return date.fromisoformat(value) if value else None

def _time(raw):
    value = _clean(raw, 5)
    if not value:
        return None
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",value):
        raise ValueError("Time must be HH:MM (24-hour).")
    return datetime.strptime(value, "%H:%M").time()

def _email(value):
    value = _clean(value,255)
    if value and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",value):
        raise ValueError("Invalid email.")
    return value

def _url(value):
    value = _clean(value,500)
    if value:
        p=urlparse(value)
        if p.scheme not in ("http","https") or not p.netloc or p.username or p.password:
            raise ValueError("Document / website URL must use HTTP(S).")
    return value

def _num(value):
    value = _clean(value,6)
    if value is None:
        return None
    v=int(value)
    if not 0<=v<=99999:
        raise ValueError("Invalid seating capacity.")
    return v

def format_ein(raw):
    digits = re.sub(r"\D", "", raw or "")
    if not digits:
        return None
    if len(digits)!=9:
        raise ValueError("EIN must contain exactly nine digits.")
    return digits[:2]+"-"+digits[2:]

def company_profile(db, entity_id):
    return db.get(LegalEntityProfile,entity_id)

def location_profile(db, loc_id):
    return db.get(LocationProfile,loc_id)

def hours_by_location(db, loc_id):
    return {r.weekday:r for r in db.scalars(select(LocationOpeningHour).where(LocationOpeningHour.location_id==loc_id))}

def records_for_entity(db, entity_id):
    return list(db.scalars(select(LegalComplianceRecord).where(LegalComplianceRecord.legal_entity_id==entity_id)
                           .order_by(LegalComplianceRecord.kind,LegalComplianceRecord.expiration_date,LegalComplianceRecord.id)))

def save_company(db, entity_id, values):
    o=company_profile(db,entity_id) or LegalEntityProfile(legal_entity_id=entity_id)
    for field in PROFILE_FIELDS:
        value=values.get(field)
        if field=="incorporation_date":value=_date(value)
        elif field=="email":value=_email(value)
        elif field=="website":value=_url(value)
        else:value=_clean(value, 10000 if field=="notes" else 500)
        setattr(o,field,value)
    raw=_clean(values.get("ein"),16)
    if raw:
        normalized=format_ein(raw)
        try:
            key=os.environ.get("RFONE_EMPLOYEE_BANKING_KEY","").encode("ascii")
            token=Fernet(key).encrypt(normalized.encode("utf8"))
        except (ValueError,UnicodeError):
            raise ValueError("Encrypted legal identifier storage is unavailable.") from None
        o.ein_ciphertext=token.decode("ascii")
        o.ein_last4=normalized[-4:]
    db.add(o)
    db.flush()
    return o

def save_location(db, loc_id, values):
    o=location_profile(db,loc_id) or LocationProfile(location_id=loc_id)
    for field in LOCATION_FIELDS:
        value=values.get(field)
        if field in ("seats_indoor","seats_outdoor"):value=_num(value)
        elif field=="email":value=_email(value)
        elif field=="website":value=_url(value)
        else:value=_clean(value,10000 if field=="public_notes" else 500)
        setattr(o,field,value)
    # Validate all hours as a unit, without guessing missing opening hours.
    changes={}
    for day in range(7):
        closed = str(values.get(f"closed_{day}","")) == "1"
        opening = _time(values.get(f"open_{day}"))
        closing = _time(values.get(f"close_{day}"))
        nextday = str(values.get(f"next_day_{day}","")) == "1"
        if not closed and (opening is None or closing is None):
            raise ValueError(f"{WEEKDAYS[day]}: enter both opening and closing hours.")
        if not closed and not nextday and opening>=closing:
            raise ValueError(f"{WEEKDAYS[day]}: closing must be later than opening.")
        # A checked Closed box clears previously entered times. Disabled
        # browser controls may still submit old values; never resurrect them.
        if closed:
            opening, closing, nextday = None, None, False
        changes[day] = (closed,opening,closing,nextday)
    db.add(o)
    for day,(closed,opening,closing,nextday) in changes.items():
        row=db.get(LocationOpeningHour,(loc_id,day))
        if row is None:
            row=LocationOpeningHour(location_id=loc_id,weekday=day)
        row.closed,row.opening_time,row.closing_time,row.closes_next_day=closed,opening,closing,nextday
        db.add(row)
    db.flush()
    return o

def save_record(db,entity_id,values,location_ids):
    record_id=values.get("record_id")
    record=db.get(LegalComplianceRecord,int(record_id)) if record_id else None
    if record is not None and record.legal_entity_id!=entity_id:
        raise ValueError("Record is not part of this entity.")
    if record is None:
        record=LegalComplianceRecord(legal_entity_id=entity_id)
    kind=_clean(values.get("kind"),20)
    if kind not in KINDS:
        raise ValueError("Choose a valid record category.")
    loc=_clean(values.get("location_id"),12)
    loc=int(loc) if loc else None
    if loc is not None and loc not in set(location_ids):
        raise ValueError("That location is not linked to this legal entity.")
    name=_clean(values.get("name"),255)
    if not name:
        raise ValueError("Record name required.")
    issue=_date(values.get("effective_date"))
    expiry=_date(values.get("expiration_date"))
    if issue and expiry and expiry<issue:
        raise ValueError("Expiration is earlier than start.")
    record.kind,record.location_id,record.name=kind,loc,name
    record.issuing_authority=_clean(values.get("issuing_authority"),255)
    record.registration_number=_clean(values.get("registration_number"),140)
    record.effective_date,record.expiration_date=issue,expiry
    record.status=_clean(values.get("status"),40)
    record.contact=_clean(values.get("contact"),160)
    record.document_url=_url(values.get("document_url"))
    record.notes=_clean(values.get("notes"),10000)
    db.add(record);db.flush()
    return record
