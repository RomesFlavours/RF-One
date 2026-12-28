"""Explicit RF Management deployment/tick commands. Never run on application startup."""
import os
import sys
from pathlib import Path
from sqlalchemy import create_engine, inspect, text, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from alembic.config import Config
from alembic import command
from rfone_data_store import models as m, management_service as mg, rfone_web_session as access

BASE="c0adp20261227"
HEAD="mg5_20261228"
TABLES=("management_activities","management_routines","management_activity_events","management_decisions",
        "management_decision_reviews","position_temporary_coverages")
ROOT=Path(__file__).resolve().parent

def database_url():
    url=make_url(os.environ["RFONE_DATABASE_URL"])
    assert url.get_backend_name()=="postgresql" and (url.host or "").startswith("rfone-dev.") and url.database=="rfone", "Production database guard"
    assert not os.environ.get("RFONE_STAGING_MODE"),"staging flag on production job"
    return url

def schema(c):
    i=inspect(c)
    for table in ("management_activities","management_routines"):
        col={x["name"]:x for x in i.get_columns(table)}["verification_required"]
        assert col["nullable"] is False and "true" in str(col["default"]).lower()
    cols={x["name"]:x for x in i.get_columns("management_activities")}
    assert cols["decision_id"]["nullable"]
    assert any(f["constrained_columns"]==["decision_id"] and f["referred_table"]=="management_decisions" for f in i.get_foreign_keys("management_activities"))
    assert any(x["column_names"]==["decision_id"] for x in i.get_indexes("management_activities"))
    cover={x["name"]:x for x in i.get_columns("position_temporary_coverages")}["management_team_delegated"]
    assert cover["nullable"] is False and "false" in str(cover["default"]).lower()
    assert i.has_table("management_routine_gaps")
    assert set(i.get_pk_constraint("management_routine_gaps")["constrained_columns"])=={"routine_id","due_date"}
    assert len(i.get_foreign_keys("management_routine_gaps"))==2
    assert c.execute(text("select version_num from alembic_version")).scalars().all()==[HEAD]

def counts(c):
    return {name:c.execute(text("SELECT count(*) FROM "+name)).scalar_one() for name in TABLES}

def migrate(mode):
    engine=create_engine(database_url(),connect_args={"options":"-c lock_timeout=5000 -c statement_timeout=120000"})
    with engine.begin() as c:
        assert c.execute(text("select current_database()")).scalar_one()=="rfone"
        rev=c.execute(text("select version_num from alembic_version")).scalars().all()
        assert rev in ([BASE],[HEAD]), "Unexpected live migration lineage"
        assert all(inspect(c).has_table(t) for t in TABLES)
        if mode=="preflight":
            if rev==[HEAD]:schema(c)
            else:
                assert "decision_id" not in {x["name"] for x in inspect(c).get_columns("management_activities")}
                assert "verification_required" not in {x["name"] for x in inspect(c).get_columns("management_activities")}
                assert not inspect(c).has_table("management_routine_gaps")
            print("PROD_PREFLIGHT_PASS",rev,counts(c),flush=True)
            return
        if rev==[HEAD]:
            schema(c)
            print("PROD_MIGRATION_ALREADY_APPLIED",flush=True)
            return
        c.execute(text("select pg_advisory_xact_lock(82761227)"))
        # Briefly block concurrent writes to the altered tables: migration and
        # row-preservation checks are in one transaction, rolling back on error.
        c.execute(text("LOCK TABLE "+",".join(TABLES)+" IN SHARE ROW EXCLUSIVE MODE"))
        before=counts(c)
        cfg=Config(str(ROOT/"alembic.ini"))
        cfg.set_main_option("script_location",str(ROOT/"migrations"))
        cfg.attributes["connection"]=c
        command.upgrade(cfg,HEAD)
        schema(c)
        assert counts(c)==before,"Existing Management/Organization rows changed"
        print("PROD_MIGRATION_VALIDATED",before,flush=True)
    print("PROD_MIGRATION_COMMITTED",HEAD,flush=True)

def tick():
    engine=create_engine(database_url(),connect_args={"options":"-c lock_timeout=5000 -c statement_timeout=120000"})
    with Session(engine) as db:
        assert db.execute(text("select version_num from alembic_version")).scalars().all()==[HEAD]
        pending=mg.generate_due(db)
        db.commit()
        print("PROD_MANAGEMENT_TICK_OK",len(pending),flush=True)

def smoke():
    from secrets import token_urlsafe
    url=database_url()
    # Use only read-only database sessions even if a GET handler has a bug.
    os.environ["RFONE_DATABASE_URL"]=url.update_query_dict({"options":"-c default_transaction_read_only=on -c statement_timeout=120000"}).render_as_string(hide_password=False)
    os.environ["RFONE_WEB_TEST_SECRET_KEY"]=token_urlsafe(48)
    os.environ["RFONE_MYRF_RELEASE_MODE"]="operational"
    os.environ["RFONE_REGISTRY_DUPLICATE_WATCH"]="0"
    os.environ["RFONE_MONTHLY_STAFF_CHECK"]="0"
    sys.path.insert(0,str(ROOT.parent/"RF-One Web"))
    from app import app
    from db import SessionFactory
    from auth import SESSION_ACCOUNT_KEY, SESSION_VERSION_KEY
    with SessionFactory() as db:
        assert db.execute(text("show transaction_read_only")).scalar_one()=="on"
        schema(db.connection())
        profiles={}
        for a in db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.status=="ACTIVE").order_by(m.RFOneAccount.id)):
            if not access.account_for_session(db,account_id=a.id,session_version=a.session_version):
                continue
            if not access.account_may_use_domain_item(db,a,"MANAGEMENT","personal"):
                continue
            profile="Owner" if a.is_owner else "Manager" if mg.global_control(db,a) or access.account_may_use_domain_item(db,a,"MANAGEMENT","team") else "Employee"
            if profile not in profiles:profiles[profile]=(a.id,a.session_version,mg.global_control(db,a))
        print("PROD_SMOKE_AVAILABLE_PROFILES",sorted(profiles),flush=True)
    assert "Owner" in profiles,"No eligible live Owner"
    for profile,(aid,version,control) in profiles.items():
        client=app.test_client()
        with client.session_transaction() as session:
            session[SESSION_ACCOUNT_KEY]=aid
            session[SESSION_VERSION_KEY]=version
        paths=["/","/myrf/schedule","/management/personal/decisions"]
        if control:paths+=["/management/control","/management/control/recurring","/management/control/decisions"]
        elif profile=="Manager":paths+=["/management/team"]
        for route in paths:
            result=client.get(route,follow_redirects=False)
            assert result.status_code==200,(profile,route,result.status_code)
            print("PROD_PROFILE_OK",profile,route,flush=True)
        if not control:assert client.get("/management/control").status_code==403
    print("PROD_READ_ONLY_SMOKE_PASS",flush=True)

if __name__=="__main__":
    mode=sys.argv[1]
    if mode in ("preflight","migrate"):migrate(mode)
    elif mode=="tick":tick()
    elif mode=="smoke":smoke()
    else:raise ValueError("Explicit operator mode required")
