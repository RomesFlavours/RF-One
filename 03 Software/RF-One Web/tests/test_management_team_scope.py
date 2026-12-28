"""Team visibility derives from explicit Organization hierarchy, never global fallback."""
from test_management_http import *

with SessionFactory() as db:
    now = datetime.now(UTC)
    def person(label, items=("personal",)):
        a=account_service.create_account(db, username=label.lower(),display_name=label,password=PASSWORD)
        p=directory.create_person(db,display_name=label)
        i=m.ActingIdentity(kind="HUMAN_USER",display_name=label)
        db.add(i); db.flush()
        directory.link_context(db,employee_id=p.id,kind="RFONE_ACCOUNT",target_id=a.id)
        directory.link_context(db,employee_id=p.id,kind="ACTING_IDENTITY",target_id=i.id)
        account_service.set_domain_access(db,account_id=a.id,domain_code="MANAGEMENT",enabled=True,role_code=None,scope="SELECTED",item_codes=items)
        return a.id,p.id,i.id
    def position(name,parent=None,active=True):
        p=m.Position(name=name,parent_position_id=parent,is_active=active)
        db.add(p);db.flush();return p.id
    def occupant(p,actor,start=None,end=None):
        db.add(m.PositionAssignment(position_id=p,acting_identity_id=actor,valid_from=start or now-timedelta(days=1),valid_to=end))
    # The base regression intentionally left its original lead position ambiguous.
    # Use a newly confirmed separate manager position for the positive scope tests.
    scope_root=position("Confirmed team manager");occupant(scope_root,ids["Lead"][2])
    root=db.get(m.Position,scope_root)
    # The existing remote participant becomes an explicitly confirmed direct report.
    direct=position("Scoped direct",root.id);occupant(direct,ids["Remote"][2])
    indirect=person("ScopedIndirect"); vacancy=position("Scoped vacancy",direct)
    leaf=position("Scoped grandchild",vacancy);occupant(leaf,indirect[2])
    foreign=person("ScopedForeign")
    outside=position("Unrelated role");occupant(outside,foreign[2])
    ambiguous=person("ScopedAmbiguous")
    bad=position("Conflicting assignment",root.id);occupant(bad,ambiguous[2]);occupant(bad,foreign[2])
    below_bad=person("ScopedBelowAmbiguity");bp=position("Under conflict",bad);occupant(bp,below_bad[2])
    inactive=person("ScopedInactive");ip=position("Inactive branch",root.id,False);lp=position("Under inactive",ip);occupant(lp,inactive[2])
    future=person("ScopedFuture");fp=position("Future occupancy",root.id);occupant(fp,future[2],now+timedelta(days=1))
    expired=person("ScopedExpired");ep=position("Expired occupancy",root.id);occupant(ep,expired[2],now-timedelta(days=3),now-timedelta(days=1))
    no_root=person("ScopedNoRoot",("personal","team"))
    # Duplicate position matches for the same person deduplicate.
    duplicate=position("Additional explicit responsibility",root.id);occupant(duplicate,ids["Remote"][2])
    # Ordinary manager with no permanent assignment: temporary coverage is not a team grant.
    db.add(m.PositionTemporaryCoverage(covered_position_id=root.id,delegate_acting_identity_id=no_root[2],
        granted_by_identity_id=ids["CEO"][2],valid_from=now-timedelta(minutes=1),valid_to=now+timedelta(days=1)))
    # A private, unrelated activity must not leak via the fallback count.
    form=dict(owner_employee_id=foreign[1],title="Scoped unrelated assignment",expected_result="Test",verification="Test",next_action="Test",due_date=mg.today().isoformat())
    mg.create_activity(db,db.get(m.RFOneAccount,ids["CEO"][0]),form)
    db.commit()
    manager=db.get(m.RFOneAccount,ids["Lead"][0])
    visible=mg.reporting_team_person_ids(db,manager)
    check("Direct and indirect reports only, deduplicated",visible=={ids["Remote"][1],indirect[1]})
    check("Scoped summary excludes unrelated assignment", {r["name"] for r in mg.team_summary(db,employee_ids=visible)}=={"Remote","ScopedIndirect"})
    check("Empty scope never falls back to global",mg.team_summary(db,employee_ids=set())==[])
    check("Temporary coverage alone does not grant team access",mg.reporting_team_person_ids(db,db.get(m.RFOneAccount,no_root[0]))==set())
    check("Global Control retains unrelated employee",any(r["name"]=="ScopedForeign" and r["open"]==1 for r in mg.team_summary(db)))
h=get(lead,"/management/team")
check("Manager Team Overview contains only explicit team", "ScopedIndirect" in h and "Remote" in h and "ScopedForeign" not in h and "ScopedAmbiguous" not in h)
# Names are present in the table, not just arbitrary menu content.
h=get(lead,"/")
check("Manager homepage links to scoped Team Control without duplicating roster", "Team Control" in h and "ScopedIndirect" not in h and "ScopedForeign" not in h)
h=get(ceo,"/management/team")
check("Control account still sees company-wide summary","ScopedForeign" in h)
check("Employee team route still denied",remote.get("/management/team").status_code==403)
check("Manager cannot assign",post(lead,"/management/control/assign",**form).status_code==403)
c=lead
with SessionFactory() as db:
    # Root overlap revokes access to its entire branch even in an existing session.
    db.add(m.PositionAssignment(position_id=scope_root,acting_identity_id=foreign[2],valid_from=now-timedelta(minutes=1)))
    db.commit()
check("Ambiguous root fails closed on next request","ScopedIndirect" not in get(c,"/management/team"))
check("Existing session no longer exposes former descendants","ScopedIndirect" not in get(c,"/"))
with SessionFactory() as db:
    # A cycle in the Organization cannot become a grant, even when the
    # temporary overlap is closed and the original assignment is unambiguous.
    conflict=db.scalar(select(m.PositionAssignment).where(m.PositionAssignment.position_id==scope_root,m.PositionAssignment.acting_identity_id==foreign[2]))
    conflict.valid_to=datetime.now(UTC)
    db.get(m.Position,scope_root).parent_position_id=direct
    db.commit()
check("Cyclic hierarchy fails closed","ScopedIndirect" not in get(c,"/management/team"))
with SessionFactory() as db:
    db.get(m.Position,scope_root).parent_position_id=None
    db.commit()
check("Restored explicit hierarchy restores only own team","ScopedIndirect" in get(c,"/management/team"))
with SessionFactory() as db:
    a=db.get(m.RFOneAccount,ids["Lead"][0])
    account_service.set_domain_access(db,account_id=a.id,domain_code="MANAGEMENT",enabled=True,role_code=None,scope="SELECTED",item_codes=["personal","directory"])
    db.commit()
check("Permission revoked in existing session cannot open team",c.get("/management/team").status_code==403)
check("Revoked team is absent from homepage","Team Control" not in get(c,"/").split("RF-One modules")[0])
# The actual scoped no-root user remains a manager menu recipient, but no data.
n=web_app.app.test_client()
r=n.post("/login",data={"username":"scopednoroot","password":PASSWORD,"csrf_token":csrf_of(n.get("/login").data)})
check("Unassigned manager logs in",r.status_code==302)
check("Unassigned manager empty view","No activities in this scope" in get(n,"/management/team") and "ScopedForeign" not in get(n,"/management/team"))
print("TEAM_SCOPE_PASS",flush=True)
