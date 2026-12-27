"""Owner authority is independent of past employment; dismissed employees remain ineligible."""
from test_management_http import web_app, SessionFactory, m, ids, ceo, remote, check
from rfone_data_store import management_service as mg
from sqlalchemy import select
with SessionFactory() as db:
    a=db.get(m.RFOneAccount,ids["CEO"][0]);p=db.get(m.Employee,ids["CEO"][1])
    other=db.get(m.Employee,ids["Remote"][1])
    existing=db.scalar(select(m.RFOneAccount).where(m.RFOneAccount.is_owner.is_(True)))
    if existing is not None and existing.id!=a.id:existing.is_owner=False;db.flush()
    a.is_owner=True;a.is_admin=True
    p.active=False;other.active=False
    db.commit()
with SessionFactory() as db:
    names=mg.participants(db)
    check("Confirmed Owner remains eligible despite historical employee dismissal",ids["CEO"][1] in names)
    check("Dismissed non-owner excluded from Management assignments",ids["Remote"][1] not in names)
    a=db.get(m.RFOneAccount,ids["CEO"][0])
    check("Owner retains canonical identity",mg.person_id(db,a)==ids["CEO"][1])
page=ceo.get("/projects")
check("Owner accessible in project responsible picker",page.status_code==200 and f'value="{ids["CEO"][1]}"'.encode() in page.data)
print("OWNER_IDENTITY_PASS",flush=True)
