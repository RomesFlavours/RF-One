"""Explicit operator-run migration. No execution on web boot, no stage fixtures."""
import os, sys
from sqlalchemy import create_engine, inspect, text, Date, ForeignKeyConstraint, UniqueConstraint, CheckConstraint
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from alembic import command
from alembic.config import Config
from pathlib import Path
from rfone_data_store import models as m, employee_directory as directory, rfone_account_service as accounts
from rfone_data_store.database import run_migrations_to_head
HEAD="mg3_20261227"; BASE="r3b120261216"
MT=("management_routines","management_activities","management_activity_events","management_decisions","management_decision_reviews")
PT=("registry_monthly_staff_checks","employee_banking_information","registry_duplicate_watch","registry_sync_jobs","project_task","training_assignments","rfone_accounts")
def schema_validate(c):
    i=inspect(c)
    for name in MT:
        t=m.Base.metadata.tables[name]; cols={k["name"]:k for k in i.get_columns(name)}
        assert set(cols)=={x.name for x in t.columns}, (name,"columns")
        for x in t.columns:
            assert cols[x.name]["nullable"]==x.nullable,(name,x.name,"nullable")
            assert str(cols[x.name]["type"].compile(dialect=c.dialect))==str(x.type.compile(dialect=c.dialect)),(name,x.name,"type")
        assert i.get_pk_constraint(name)["constrained_columns"]==[x.name for x in t.primary_key],(name,"pk")
        fks={(tuple(x["constrained_columns"]),x["referred_table"],tuple(x["referred_columns"])) for x in i.get_foreign_keys(name)}
        expected={(tuple(x.column_keys),list(x.elements)[0].column.table.name,tuple(y.column.name for y in x.elements)) for x in t.constraints if isinstance(x,ForeignKeyConstraint)}
        assert fks==expected,(name,"fk")
        expected_unique={tuple(x.columns.keys()) for x in t.constraints if isinstance(x,UniqueConstraint)}
        assert {tuple(x["column_names"]) for x in i.get_unique_constraints(name)}==expected_unique,(name,"unique")
        expected_checks={x.name for x in t.constraints if isinstance(x,CheckConstraint)}
        actual_checks={x["name"]:x["sqltext"] for x in i.get_check_constraints(name)}
        assert set(actual_checks)==expected_checks,(name,"checks")
        import re
        for ck,sql in actual_checks.items():
            tokens=set(re.findall(r"'([^']+)'",sql))
            if ck=="ck_mgmt_status": assert tokens=={"ASSIGNED","IN_PROGRESS","WAITING","BLOCKED","DONE","CANCELLED"} and "status" in sql
            if ck=="ck_mgmt_priority": assert tokens=={"HIGH","NORMAL","LOW"} and "priority" in sql
            if ck=="ck_mgmt_routine_interval": assert "interval_days" in sql and set(re.findall(r"\b\d+\b",sql))=={"1","7"}
            if ck=="ck_mgmt_decision_review_date": assert "review_date >= decision_date" in sql

        expected_indexes={tuple(x.columns.keys()) for x in t.indexes}
        indexes={tuple(x["column_names"]) for x in i.get_indexes(name) if not x.get("duplicates_constraint")}
        assert expected_indexes<=indexes,(name,"indexes")
    for name in ("management_activities","project_task","training_assignments"):
        v=next(x for x in i.get_columns(name) if x["name"]=="scheduled_date")
        assert isinstance(v["type"],Date) and v["nullable"],(name,"date")
def grants(db, apply):
    # Existing explicit denies/grants are respected. Only confirmed live accounts.
    from management_routes import organization_manager
    stats={"owner":0,"manager":0,"employee":0,"unlinked_or_inactive":0,"existing":0}
    for a in db.query(m.RFOneAccount).filter_by(status="ACTIVE").order_by(m.RFOneAccount.id):
        if db.query(m.RFOneAccountDomainAccess).filter_by(account_id=a.id,domain_code="MANAGEMENT").first():
            stats["existing"]+=1;continue
        try: pid=directory.context_person_id(db,"RFONE_ACCOUNT",a.id)
        except ValueError: pid=None
        person=db.get(m.Employee,pid) if pid is not None else None
        if a.is_owner: role="owner"; items=["personal","directory","team","control"]
        elif person is None or not directory.employee_is_active(person,[]):stats["unlinked_or_inactive"]+=1;continue
        elif organization_manager(db,a):role="manager";items=["personal","directory","team"]
        else:role="employee";items=["personal","directory"]
        stats[role]+=1
        if apply:accounts.set_domain_access(db,account_id=a.id,domain_code="MANAGEMENT",enabled=True,role_code="admin" if role=="owner" else None,scope="SELECTED",item_codes=items)
    print("REAL_ACCOUNT_GRANT_PLAN",stats,flush=True)
    return stats
def main(mode):
    sys.path.insert(0,"/app/RF-One Web")
    u=os.environ["RFONE_DATABASE_URL"]; parsed=make_url(u)
    assert parsed.get_backend_name()=="postgresql"
    stage=mode=="stage-reconcile"
    assert ((parsed.host or "").startswith("rfone-staging-quarantine.") and parsed.database=="rfone_staging_management") if stage else ((parsed.host or "").startswith("rfone-dev.") and parsed.database=="rfone"),"database guard"
    e=create_engine(u,connect_args={"options":"-c lock_timeout=5000 -c statement_timeout=120000"})
    with e.connect() as lock:
        lock.execute(text("SELECT pg_advisory_lock(82761227)"))
        try:
            version=lock.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            assert version in ([BASE],[HEAD]),version
            i=inspect(lock)
            assert all(i.has_table(x) for x in PT), "existing schema missing"
            assert {x["name"] for x in i.get_columns("registry_monthly_staff_checks")}=={"month","tried_day","sent","done","result","still_here"}
            assert {x["name"] for x in i.get_columns("employee_banking_information")}=={"id","employee_id","record_key","ciphertext"}
            before={x:lock.execute(text("SELECT count(*) FROM "+x)).scalar() for x in PT}
            print("PRECHECK",mode,version,before,flush=True)
            if stage:
                schema_validate(lock)
                counts={x:lock.execute(text("SELECT count(*) FROM "+x)).scalar() for x in MT}
                if version==[BASE]:
                    assert lock.execute(text("UPDATE alembic_version SET version_num=:new WHERE version_num=:old"),{"new":HEAD,"old":BASE}).rowcount==1
                    lock.commit()
                assert counts=={x:lock.execute(text("SELECT count(*) FROM "+x)).scalar() for x in MT}
                print("STAGE_RECONCILED",counts,flush=True)
            elif mode=="prod-plan":
                assert all(not i.has_table(x) for x in MT),"management already exists"
                assert all("scheduled_date" not in {x["name"] for x in i.get_columns(n)} for n in ("project_task","training_assignments"))
                with Session(e) as db: grants(db,False);db.rollback()
                print("PROD_PLAN_PASS",flush=True)
                return
            elif mode=="prod-migrate":
                assert version==[BASE]
                assert all(not i.has_table(x) for x in MT),"partial Management schema"
                assert all("scheduled_date" not in {x["name"] for x in i.get_columns(n)} for n in ("project_task","training_assignments"))
                cfg=Config(str(Path(__file__).parent/"alembic.ini"))
                cfg.set_main_option("script_location",str(Path(__file__).parent/"migrations"))
                cfg.attributes["connection"]=lock
                command.upgrade(cfg,HEAD)
                schema_validate(lock)
                assert lock.execute(text("SELECT version_num FROM alembic_version")).scalars().all()==[HEAD]
                with Session(bind=lock,join_transaction_mode="rollback_only") as db:
                    grants(db,True)
                    db.flush()
                lock.commit()
                print("PROD_MIGRATION_PASS",flush=True)
            else:raise ValueError(mode)
            print("PRESERVED_TABLE_COUNTS", {x:lock.execute(text("SELECT count(*) FROM "+x)).scalar() for x in PT},flush=True)
        finally:
            lock.rollback();lock.execute(text("SELECT pg_advisory_unlock(82761227)"));lock.commit()
if __name__=="__main__": main(sys.argv[1])
