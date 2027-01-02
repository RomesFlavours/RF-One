"""One-time, guarded backfill preserving two existing management Shift users.

Run only on the currently deployed pre-SHIFT-domain image. Validates that
both accounts already have Shift access under the legacy MANAGEMENT rules,
then gives those accounts the new independent SHIFT grant in Registry.
Never copies SHIFT to other managers, roles or locations.
"""
from sqlalchemy import select,text
from db import SessionFactory
from rfone_data_store import models as m
from rfone_data_store import rfone_account_service as accounts
from rf_shift import authorized_sites
with SessionFactory() as db:
    assert tuple(db.execute(text("SELECT current_database(),current_user")).one())==("rfone","rfoneadmin")
    active=list(db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.status=="ACTIVE")))
    assert len(active)>=5
    direct_shift=db.execute(text("SELECT count(*) FROM rfone_account_domain_access WHERE domain_code='SHIFT'")).scalar_one()
    assert direct_shift==0,("SHIFT access already exists; stop before changing permissions.",direct_shift)
    already=[]
    for account in active:
        if account.is_owner or account.is_admin:
            continue
        sites=authorized_sites(db,account)
        if not sites:
            continue
        signature=','.join(site+':'+'+'.join(sorted(info['areas'])) for site,info in sorted(sites.items()))
        already.append((account,signature))
    expected={"MD:BOH+FOH":1,"WP:BOH+FOH":1}
    observed={}
    for account,signature in already:
        observed[signature]=observed.get(signature,0)+1
    assert observed==expected,("Unexpected legacy access scopes; no grants changed.",observed)
    for account,signature in already:
        accounts.set_domain_access(db,account_id=account.id,domain_code="SHIFT",
            enabled=True,role_code=None,scope=m.DOMAIN_ACCESS_SCOPE_ALL,item_codes=[])
    db.flush()
    effective=db.execute(text("SELECT count(*) FROM rfone_account_domain_access WHERE domain_code='SHIFT' AND enabled=true")).scalar_one()
    assert effective==2,effective
    db.commit()
    print("SHIFT_LEGACY_ACCESS_PRESERVED_IN_REGISTRY_PASS",effective,observed,flush=True)
