"""Production Shift regression on disposable DBs, no business data mutations."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from datetime import date
from pathlib import Path
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

HERE = Path(__file__).resolve().parent
WEB = HERE.parent
DATA = WEB.parent / "RF-One Data Store"
sys.path.insert(0, str(WEB))
sys.path.insert(0, str(DATA))

from rf_shift import _historical_site_forecast

def historical_forecast_test():
    e=create_engine("sqlite:///:memory:",future=True)
    with e.begin() as c:
        c.execute(text("""CREATE TABLE orders(
            id INTEGER PRIMARY KEY, location_id INTEGER,
            created_at TEXT, total INTEGER, state TEXT, test_mode INTEGER
        )"""))
        c.execute(text("""CREATE TABLE payments(
            id INTEGER PRIMARY KEY, order_id INTEGER
        )"""))
        c.execute(text("""CREATE TABLE payment_tips(
            payment_id INTEGER PRIMARY KEY, amount INTEGER
        )"""))
        rows=[
            (1,1,"2026-12-25 19:15:00+00:00",15000,"locked",0), # Fri 14:15 EST
            (2,1,"2026-12-25 19:25:00+00:00",5000,"open",0), # exclude open
            (3,1,"2026-12-25 19:29:00+00:00",8000,"locked",1), # exclude test
            (4,2,"2026-12-25 19:10:00+00:00",9000,"locked",0), # other site
            (5,1,"2026-10-01 19:20:00+00:00",17000,"locked",0), # old
        ]
        for v in rows:
            c.execute(text("""INSERT INTO orders
                (id,location_id,created_at,total,state,test_mode)
                VALUES (:id,:loc,:at,:total,:state,:test)"""),
                dict(zip(("id","loc","at","total","state","test"),v)))
        c.execute(text("INSERT INTO payments(id,order_id) VALUES(100,1)"))
        c.execute(text("INSERT INTO payment_tips(payment_id,amount) VALUES(100,1200)"))
    with Session(e) as db:
        forecast=_historical_site_forecast(db,1,date(2027,1,1))
        assert forecast["f"][0][28] == [150.0,12.0],forecast["f"][0][28]
        assert forecast["f"][0][27] == [0.0,0.0]
    print("PRODUCTION_SHIFT_CANONICAL_ORDER_FORECAST_PASS",flush=True)

def auth_route_test():
    fd,p=tempfile.mkstemp(prefix="rfone_test_shift_prod_",suffix=".db")
    os.close(fd)
    os.remove(p)
    os.environ["RFONE_DATABASE_URL"]="sqlite:///"+p
    os.environ["RFONE_WEB_TEST_SECRET_KEY"]="shift-test-only-key"
    os.environ["RFONE_REGISTRY_DUPLICATE_WATCH"]="0"
    os.environ["RFONE_MONTHLY_STAFF_CHECK"]="0"
    from rfone_data_store.database import run_migrations_to_head
    try:
        run_migrations_to_head(os.environ["RFONE_DATABASE_URL"])
        from shift_production_wsgi import app
        app.testing=True
        rules=[r.rule for r in app.url_map.iter_rules()]
        assert rules.count("/management/shift")==1,rules.count("/management/shift")
        assert rules.count("/management/shift/schedule")==1
        assert "/management/shift/invite" not in rules
        # Actual server-side Jinja compilation must use the existing RF-One
        # shell; this catches malformed inheritance or missing breadcrumbs.
        from flask import render_template_string
        from pathlib import Path
        with app.test_request_context("/management/shift"):
            root = Path(__file__).resolve().parent.parent
            for name in ("rf_shift.html", "rf_shift_home.html"):
                content = (root / name).read_text(encoding="utf-8")
                html = render_template_string(content)
                assert 'class="site-header"' in html, name
                assert "Rome's Flavours" in html, name
                assert 'class="breadcrumb"' in html, name
                assert "rf-one.css" in html, name
                assert "RF-One / Shift</strong>" not in html, name
                if name == "rf_shift.html":
                    assert 'id="printSheet"' in html
                    assert "const seed=SHIFT_JSON;" in html
            print("PRODUCTION_SHIFT_RFONE_SHARED_SHELL_RENDER_PASS",flush=True)

            # MyRF Shift must appear exactly once as a released module, even
            # in release-only mode, and never appear for unauthorized users.
            from types import SimpleNamespace
            from flask import render_template
            ctx=dict(
                account=SimpleNamespace(is_owner=False,is_admin=False,display_name="Test"),
                dashboard=SimpleNamespace(profile="Manager",today=date(2027,1,2),
                    release_only=True,roles=[],project_access=False,attention_ready=False),
                domains_view=[],interview_tasks=[],work_in_progress_codes=frozenset(),
                bank_available=False,clover_acquisition_available=False,
                employees_available=False,can_manage_profiles=False,
                dev_journal_available=False,clover_waiting=lambda:[],
            )
            from domain_registry import DOMAINS, DOMAINS_BY_CODE
            shift_domain=DOMAINS_BY_CODE.get("SHIFT")
            assert shift_domain is not None, "SHIFT missing from Registry domain catalog"
            assert shift_domain.link=="/management/shift"
            assert not shift_domain.items, "SHIFT is a whole-domain grant"
            assert sum(d.code=="SHIFT" for d in DOMAINS)==1
            ctx["domains_view"]=[shift_domain]
            permitted=render_template("home.html",**ctx,shift_available=True)
            ctx["domains_view"]=[]
            denied=render_template("home.html",**ctx,shift_available=False)
            assert permitted.count('href="/management/shift"')==1
            assert '<div class="domain-name">Shift</div>' in permitted
            assert 'href="/management/shift"' not in denied
            assert '<div class="domain-name">Shift</div>' not in denied
            from pathlib import Path
            registry=(Path(__file__).resolve().parent.parent/"templates/role_profiles.html").read_text(encoding="utf-8")
            access=(Path(__file__).resolve().parent.parent/"templates/admin_account_access.html").read_text(encoding="utf-8")
            assert 'for domain in domains' in registry
            assert 'for row in domains_view' in access
            print("MYRF_SHIFT_AUTHORIZED_CARD_ONLY_PASS",flush=True)
            print("REGISTRY_SHIFT_DOMAIN_GRANT_LIST_PASS",flush=True)

        client=app.test_client()
        response=client.get("/management/shift")
        assert response.status_code in (302,303,401),response.status_code
        assert client.post("/management/shift").status_code==405
        assert client.post("/management/shift/schedule").status_code in (302,303,401)
        print("PRODUCTION_SHIFT_SESSION_ROUTE_NO_INVITES_PASS",flush=True)
    finally:
        for suffix in ("","-wal","-shm","-journal"):
            try:os.remove(p+suffix)
            except FileNotFoundError:pass

if __name__=="__main__":
    historical_forecast_test()
    auth_route_test()
