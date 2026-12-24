#!/usr/bin/env python
"""Current Bank happy-path HTTP test, replacing retired Review UI assumptions.

Disposable SQLite ONLY. Exercises login, CSV import, Movimenti page/data,
WHO+WHY manual classification, CSRF, stale versions, and no reconciliation
without explicit company/acceptance. No network provider calls or live DB.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB = HERE.parent
STORE = WEB.parent / "RF-One Data Store"
sys.path[:0] = [str(WEB), str(STORE)]
tmp = tempfile.TemporaryDirectory(prefix="rf1w_current_bank_")
os.environ["RFONE_DATABASE_URL"] = "sqlite:///" + str(Path(tmp.name) / "bank.sqlite3")
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "rf1w-local-test-secret"
os.environ["RFONE_REGISTRY_DUPLICATE_WATCH"] = "0"
os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
os.environ["AWS_CONFIG_FILE"] = os.devnull
os.environ["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull

from rfone_data_store.database import run_migrations_to_head
run_migrations_to_head(os.environ["RFONE_DATABASE_URL"])
import app as web_app
from db import SessionFactory, _engine
from _bank_upload_helper import upload_and_confirm
from rfone_data_store import models as m, rfone_account_service as accounts
from rfone_data_store.bank_reconciliation import classification as klass

client = web_app.app.test_client()
web_app.app.config["TESTING"] = True
web_app.app.config["BANK_IMPORT_STAGING_DIR"] = str(Path(tmp.name) / "imports")
CSRF = re.compile(rb'name="csrf_token" value="([^"]+)"')

def token(resp):
    match = CSRF.search(resp.data)
    assert match, ("CSRF token unavailable", resp.status_code)
    return match.group(1).decode()

def check(cond, label):
    if not cond:
        raise AssertionError(label)
    print("RF1W_BANK_PASS", label, flush=True)

def main():
    with SessionFactory() as db:
        user=accounts.create_account(db, username="rf1w_bank_demo",
            display_name="Bank Demo", password="DemoBankPass123!",
            status="ACTIVE", is_admin=False)
        company=m.LegalEntity(legal_name="Synthetic RF1W LLC", status="ACTIVE")
        db.add(company)
        db.commit()
        uid=user.id
        entity_id=company.id
    login=client.get("/login")
    check(client.post("/login",data={"username":"rf1w_bank_demo",
        "password":"DemoBankPass123!","csrf_token":token(login)}).status_code in (302,303),"authentication")
    check(client.get("/bank").status_code==403,"Bank access denied before grant")
    with SessionFactory() as db:
        accounts.set_domain_access(db,account_id=uid,domain_code="BANK",enabled=True,role_code=None)
        db.commit()
    check(client.get("/bank").status_code==200,"Bank accessible with grant")
    csrf=token(client.get("/bank"))
    r=client.post("/bank/instruments/new",data=dict(
        institution="CHASE",display_name="RF1W Test Checking",
        instrument_type="BANK_ACCOUNT",legal_entity_id=str(entity_id),csrf_token=csrf))
    check(r.status_code in (302,303),"test instrument created")
    with SessionFactory() as db:
        instrument=db.query(m.PaymentInstrument).filter_by(display_name="RF1W Test Checking").one()
        instrument_id=instrument.id
    csv=("Details,Posting Date,Description,Amount,Type,Balance,Check or Slip #\n"
         "DEBIT,05/05/2026,US FOODS TEST INVOICE,-412.50,ACH_DEBIT,9000.00,\n").encode()
    r=upload_and_confirm(client,dict(files=(io.BytesIO(csv),"rf1w_test.csv"),
        payment_instrument_id=str(instrument_id),csrf_token=csrf))
    check(r.status_code in (302,303),"CSV imported and confirmed")
    html=client.get("/bank/movimenti")
    check(html.status_code==200 and b'bank' in html.data.lower(),"Movimenti page displayed")
    payload=client.get("/bank/movimenti/data")
    check(payload.status_code==200 and payload.is_json,"Movimenti JSON API responds")
    data=payload.get_json()
    rows=[row for row in data["rows"] if "US FOODS TEST INVOICE" in row["description"]]
    check(len(rows)==1,"imported transaction visible")
    target=rows[0]["id"]
    check(rows[0]["locked"] is None,"new transaction editable")
    check(client.post("/bank/movimenti/save",data={}).status_code==400,"save requires CSRF")
    with SessionFactory() as db:
        what=klass.create_accounting_classification(db,code="TEST_FOOD",name="Food Cost",statement_type="PROFIT_LOSS")
        typ=m.BankOccurrenceType(code="TEST_SUPPLIER",name="Supplier")
        db.add(typ)
        db.flush()
        why=klass.create_transaction_reason(db,code="TEST_FOOD_PURCHASE",name="Food Purchase",
            accounting_classification_id=what.id)
        who=klass.create_occurrence(db,canonical_name="US Foods RF1W",occurrence_type_id=typ.id,
            default_transaction_reason_id=why.id)
        db.commit()
        who_id=who.id
        why_id=why.id
    now=client.get("/bank/movimenti/data").get_json()
    check(who_id in {int(i) for i in now["catalog"]["who"]},"WHO in Movimenti catalog")
    check(why_id in {int(i) for i in now["catalog"]["why"]},"WHY in Movimenti catalog")
    form={"csrf_token":csrf,"data":json.dumps(dict(ids=[target],edits=dict(who=who_id,why=why_id),version=now["version"]))}
    r=client.post("/bank/movimenti/save",data=form)
    check(r.status_code==200 and r.get_json().get("saved")==1,"WHO and WHY saved as proposal")
    after=client.get("/bank/movimenti/data").get_json()
    row=next(i for i in after["rows"] if i["id"]==target)
    check(row["whoId"]==who_id and row["whyId"]==why_id,"WHO and WHY persisted")
    check(not row["reviewed"] and row["state"]!="Riconciliato","proposal does not mark reconciled")
    stale=client.post("/bank/movimenti/save",data=form)
    check(stale.status_code==409,"stale version rejected")
    try_reconcile=client.post("/bank/movimenti/save",data={"csrf_token":csrf,
        "data":json.dumps(dict(ids=[target],action="reconcile",checked=True,
                            version=after["version"]))})
    check(try_reconcile.status_code==409,"incomplete movement cannot be reconciled")
    check(client.get("/bank/movimenti/data").get_json()["rows"][0]["state"]!="Riconciliato",
          "failed confirmation makes no accounting change")
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        _engine.dispose()
        tmp.cleanup()
