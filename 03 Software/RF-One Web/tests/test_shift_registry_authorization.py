"""Disposable end-to-end Registry authorization regression for Shift.

Checks the new SHIFT Domain and actual site/department permission resolution,
including a revoke in the same session. Never touches AWS/real user records.
"""
from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
import os,sys,tempfile
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session

WEB=Path(__file__).resolve().parent.parent
DATA=WEB.parent/"RF-One Data Store"
sys.path[:0]=[str(WEB),str(DATA)]
from rfone_data_store import models as m,access_profiles as profiles
from rfone_data_store import legal_entity_registry
from rfone_data_store.database import run_migrations_to_head
from rfone_data_store import rfone_account_service as account_service
from domain_registry import DOMAINS,DOMAINS_BY_CODE
from rf_shift import authorized_sites

assert len([d for d in DOMAINS if d.code=="SHIFT"])==1
domain=DOMAINS_BY_CODE["SHIFT"]
assert domain.link=="/management/shift" and not domain.items

with tempfile.TemporaryDirectory(prefix="shift-registry-permissions-") as t:
    url="sqlite:///"+str(Path(t)/"db.sqlite")
    os.environ["RFONE_DATABASE_URL"]=url
    run_migrations_to_head(url)
    engine=create_engine(url,future=True)
    with Session(engine) as db:
        user=m.RFOneAccount(username="shift-test",display_name="Shift Test",
            password_hash="!",status="ACTIVE",is_admin=False,is_owner=False,session_version=1)
        owner=m.RFOneAccount(username="shift-owner",display_name="Shift Owner",
            password_hash="!",status="ACTIVE",is_admin=True,is_owner=True,session_version=1)
        source=m.SourceSystem(code="CLOVER",name="Clover",active=True)
        db.add_all([user,owner,source]);db.flush()
        wp_ent=m.LegalEntity(legal_name="Test WP",status="ACTIVE")
        md_ent=m.LegalEntity(legal_name="Test MD",status="ACTIVE")
        db.add_all([wp_ent,md_ent]);db.flush()
        wp_comp=profiles.CompanyContext(name="WP",kind="COMPANY",legal_entity_id=wp_ent.id,active=True)
        md_comp=profiles.CompanyContext(name="MD",kind="COMPANY",legal_entity_id=md_ent.id,active=True)
        db.add_all([wp_comp,md_comp]);db.flush()
        site_infos=[]
        for suffix,ent in (("WP",wp_ent),("MD",md_ent)):
            merchant=m.Merchant(source_system_id=source.id,source_merchant_id=f"M-{suffix}",name=f"Merchant {suffix}")
            db.add(merchant);db.flush()
            loc=m.Location(merchant_id=merchant.id,source_system_id=source.id,
                source_location_id=f"L-{suffix}",name=f"Rome's Flavours - {suffix}",
                timezone="America/New_York",currency="USD")
            rest=m.Restaurant(name=f"RF {suffix}",default_currency="USD",legal_entity_id=ent.id)
            db.add_all([loc,rest]);db.flush()
            db.add(m.RestaurantLocation(restaurant_id=rest.id,location_id=loc.id,is_primary=True))
            site_infos.append(loc)
        foh=m.OperationalArea(name="FOH",code="FOH",active=True)
        boh=m.OperationalArea(name="BOH",code="BOH",active=True)
        server=m.RestaurantRole(name="Server",code="SERVER",active=True)
        cook=m.RestaurantRole(name="Cook",code="COOK",active=True)
        db.add_all([foh,boh,server,cook]);db.flush()
        # Registry effective_permissions requires the explicit role↔area
        # mapping, just as production Registry maintains it.
        db.add_all([
            m.OperationalAreaRole(restaurant_role_id=server.id,operational_area_id=foh.id),
            m.OperationalAreaRole(restaurant_role_id=cook.id,operational_area_id=boh.id),
        ]);db.flush()
        t0=datetime(2026,12,1,tzinfo=timezone.utc)
        for comp,role,area in ((wp_comp,server,foh),(md_comp,cook,boh)):
            member=profiles.CompanyMembership(account_id=user.id,
                company_id=comp.id,valid_from=t0)
            db.add(member);db.flush()
            db.add(profiles.RoleProfileAssignment(membership_id=member.id,
                role_id=role.id,area_id=area.id,valid_from=t0))
        db.flush()
        assert authorized_sites(db,user)=={},"Management must not implicitly grant Shift"
        db.add(profiles.RolePermission(role_id=server.id,domain_code="SHIFT",
            scope="ALL",items=[],role_code=None))
        db.flush()
        sites=authorized_sites(db,user)
        assert set(sites)=={"WP"},sites
        assert sites["WP"]["areas"]==["FOH"],sites
        assert "SHIFT" in profiles.effective_permissions(db,user.id,company_id=wp_comp.id)
        assert "SHIFT" not in profiles.effective_permissions(db,user.id,company_id=md_comp.id)
        account_service.set_domain_access(db,account_id=user.id,domain_code="SHIFT",
            enabled=True,role_code=None,scope="ALL")
        db.flush()
        sites=authorized_sites(db,user)
        assert set(sites)=={"WP","MD"},sites
        assert sites["WP"]["areas"]==["FOH"]
        assert sites["MD"]["areas"]==["BOH"]
        account_service.set_domain_access(db,account_id=user.id,domain_code="SHIFT",
            enabled=False,role_code=None,scope="ALL")
        db.flush()
        sites=authorized_sites(db,user)
        assert set(sites)=={"WP"}, "Disabled direct access must not revoke separate role grants"
        db.delete(db.scalar(select(profiles.RolePermission).where(
            profiles.RolePermission.role_id==server.id,
            profiles.RolePermission.domain_code=="SHIFT")))
        db.flush()
        assert authorized_sites(db,user)=={},"Revocation must affect existing login immediately"
        owner_sites=authorized_sites(db,owner)
        assert set(owner_sites)=={"WP","MD"},owner_sites
        assert all(set(v["areas"])=={"FOH","BOH"} for v in owner_sites.values())
        db.rollback()
    engine.dispose()
print("SHIFT_REGISTRY_DOMAIN_ROLE_DIRECT_AND_SITE_SCOPES_PASS",flush=True)
