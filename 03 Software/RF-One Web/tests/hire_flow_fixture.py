"""Synthetic data for HIRE_FLOW_001 tests and the local preview (no real person, never AWS or real Clover).

Two sites shaped like production: Winter Park and Mount Dora, each a restaurant with its own legal entity,
company (WP / MD), location and Clover merchant; the shared role catalog with one area per role; an owner
account that is a Training trainer and a Selection owner; and a simulated Clover per merchant with the
real role names plus Trainee.
"""
from __future__ import annotations

import json

from sqlalchemy import select

from rfone_data_store import models as m, access_profiles as profiles, employee_directory as directory
from rfone_data_store import rfone_account_service as accounts
from rfone_data_store.selection import workspace_models as ws, requirements_service as req

WP_MERCHANT, MD_MERCHANT = "SIMWPMERCHANT", "SIMMDMERCHANT"
# The Registry catalog on AWS (2026-12-03): name, code, area.
ROLES = (("Manager", "MANAGER", "Management"), ("Team Leader", "TEAM_LEADER", "FOH-Front of the House"),
         ("Server", "SERVER", "FOH-Front of the House"), ("Busser-Runner", "BUSSER_RUNNER", "FOH-Front of the House"),
         ("Host", "HOST", "FOH-Front of the House"), ("Cook", "COOK", "BOH-Back of the House"),
         ("Dishwasher", "DISHWASHER", "BOH-Back of the House"), ("Server Assistant", "SERVER_HELP", "FOH-Front of the House"),
         ("Bartender", None, "FOH-Front of the House"), ("Head Kitchen", None, "BOH-Back of the House"),
         ("General Manager", None, "Management"), ("BOH Manager", None, "BOH-Back of the House"))
# Clover roles per merchant as read on 2026-12-03 (name, Clover tier). No Trainee: the flow aligns it.
CLOVER_ROLES = {WP_MERCHANT: [("Head Kitchen", "EMPLOYEE"), ("Dishwashers", "EMPLOYEE"), ("Line Cook", "EMPLOYEE"),
                              ("Team Leader", "MANAGER"), ("Server", "EMPLOYEE"), ("Host", "EMPLOYEE"), ("Employee", "EMPLOYEE"),
                              ("Manager", "MANAGER"), ("Admin", "ADMIN")],
                MD_MERCHANT: [("Server Help", "EMPLOYEE"), ("Server", "EMPLOYEE"), ("Host", "EMPLOYEE"), ("Head Kitchen", "EMPLOYEE"),
                              ("Dishwasher", "EMPLOYEE"), ("Team Leade", "EMPLOYEE"), ("Line Cook", "EMPLOYEE"), ("Bartender", "EMPLOYEE"),
                              ("Employee", "EMPLOYEE"), ("Manager", "MANAGER"), ("Admin", "ADMIN")]}


def seed_sites(db):
    out = {}
    for code, legal, name, merchant in (("WP", "RF-Winter Park", "Rome's Flavours - WP", WP_MERCHANT),
                                        ("MD", "RF-Mount Dora", "Rome's Flavours - MD", MD_MERCHANT)):
        entity = m.LegalEntity(legal_name=legal, status="ACTIVE"); db.add(entity); db.flush()
        restaurant = m.Restaurant(name=name, legal_entity_id=entity.id, default_currency="USD"); db.add(restaurant)
        mer = m.Merchant(source_merchant_id=merchant, name=name, active=True); db.add(mer); db.flush()
        location = m.Location(merchant_id=mer.id, source_location_id=merchant, name=name, timezone="America/New_York",
                              active=True); db.add(location); db.flush()
        db.add(m.RestaurantLocation(restaurant_id=restaurant.id, location_id=location.id, is_primary=True))
        out[code] = dict(restaurant_id=restaurant.id, location_id=location.id, merchant=merchant)
    db.flush()
    profiles.seed_companies(db)
    for code in ("WP", "MD"):
        out[code]["company_id"] = db.scalar(select(profiles.CompanyContext.id).where(profiles.CompanyContext.name == code))
    areas = {}
    for _, _, area in ROLES:
        if area not in areas:
            row = m.OperationalArea(name=area, restaurant_id=None, active=True); db.add(row); db.flush(); areas[area] = row.id
    roles = {}
    for name, code, area in ROLES:
        role = m.RestaurantRole(name=name, code=code, restaurant_id=None, active=True); db.add(role); db.flush()
        db.add(m.OperationalAreaRole(operational_area_id=areas[area], restaurant_role_id=role.id)); roles[name] = role.id
    db.flush()
    return out, roles, areas


def seed_owner(db, *, username="rfone", display_name="Pino M.", password="Local-Preview-Pass-1"):
    import training_integration as integration
    owner = accounts.create_account(db, username=username, display_name=display_name, password=password,
                                    email=f"{username}@example.invalid", is_admin=True)
    owner.is_owner = True
    db.flush()
    accounts.set_domain_access(db, account_id=owner.id, domain_code="SELECTION", enabled=True, role_code="OWNER")
    accounts.set_domain_access(db, account_id=owner.id, domain_code="TRAINING", enabled=True, role_code="trainer")
    accounts.set_domain_access(db, account_id=owner.id, domain_code="EMPLOYEES", enabled=True, role_code="admin")
    integration.create_and_link_training_identity(db, rfone_account_id=owner.id, role_code="trainer")
    db.flush()
    return owner


def add_position(db, *, title, site, role_id, manager_id, location_label):
    rs = req.create_requirement_set(db, restaurant_id=None, name=title, target_role="SERVER")
    snap = req.create_requirement_set_snapshot(db, rs.id)
    position = ws.WorkspacePosition(title=title, role_code="SERVER", location_label=location_label, timezone="America/New_York",
                                    status="OPEN", manager_account_id=manager_id, created_by_account_id=manager_id,
                                    requirement_set_id=rs.id, approved_snapshot_id=snap.id, headcount=2,
                                    restaurant_id=site["restaurant_id"] if site else None, planned_role_id=role_id)
    db.add(position); db.flush()
    return position


def add_candidate(db, position, *, name, email, phone, manager_id, decision=ws.D_TRAINING):
    person = m.CandidatePerson(full_name=name, primary_email=email, primary_phone=phone,
                               normalized_name=" ".join(name.casefold().split()))
    candidate = m.Candidate(full_name=name, email=email, phone=phone)
    db.add_all([person, candidate]); db.flush()
    application = m.Application(person_id=person.id, candidate_id=candidate.id); db.add(application); db.flush()
    pc = ws.WorkspacePositionCandidate(position_id=position.id, application_id=application.id, candidate_id=candidate.id,
                                       channel="MANUAL", declared_name=name, declared_email=email, declared_phone=phone)
    db.add(pc); db.flush()
    if decision:
        db.add(ws.WorkspaceDecision(position_candidate_id=pc.id, decision=decision, actor_account_id=manager_id, actor_name="Pino M."))
        db.flush()
    return pc


def add_card(db, *, name, email=None, phone=None, jobs=(), clover=()):
    """jobs: (site, role_id); clover: (site, clover_employee_id)."""
    card = directory.create_person(db, display_name=name, email=email, phone=phone)
    for site, role_id in jobs:
        from rfone_data_store import hire_flow as hf
        member = profiles.membership(db, f"employee:{card.id}", site["company_id"])
        profiles.assign_role(db, membership_id=member.id, role_id=role_id, area_id=hf.role_area(db, site["company_id"], role_id))
    for site, employee_id in clover:
        db.add(m.EmployeeCloverLink(employee_id=card.id, location_id=site["location_id"], merchant_id=site["merchant"],
                                    external_employee_id=employee_id, state="PRESENT", snapshot={"id": employee_id, "name": name}))
    db.flush()
    return card


def write_simulated_clover(path, employees=()):
    """employees: (merchant, clover_employee_id, name, [role names as named on Clover])."""
    data = {"merchants": {}, "faults": []}
    for merchant, names in CLOVER_ROLES.items():
        data["merchants"][merchant] = {"roles": [{"id": f"R-{merchant[3:5]}-{n.replace(' ', '').upper()}", "name": n, "systemRole": tier}
                                                 for n, tier in names], "employees": {}}
    for merchant, employee_id, name, role_names in employees:
        ids = {r["name"]: r["id"] for r in data["merchants"][merchant]["roles"]}
        data["merchants"][merchant]["employees"][employee_id] = {"name": name, "customId": None, "roles": [ids[r] for r in role_names]}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    return data
