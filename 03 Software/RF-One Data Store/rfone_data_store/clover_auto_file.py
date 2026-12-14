"""People added in Clover are filed in RF-One by themselves (CLOVER_AUTO_FILE_001, Shelbi, 14 Dec 2026).

Managers keep adding new people in Clover, the way they always have. When the Clover import sees a Clover
employee that no RF-One person is linked to, RF-One files it at once, with nobody asked and nothing sent:

1. It looks for the person RF-One already knows. Exact matches only, never "looks similar": the same full
   name (word order and accents ignored) or the same email, on a Registry card, on this person's Clover
   profile at the other restaurant, on a Training account or on a Selection application.
2. One card found: the Clover profile goes on that card. No card but Training or Selection records: a card
   is made from them. Nothing at all: a card is made from Clover (name and email).
   Training and Selection records found are put on the same card.
3. The orders, payments, refunds and hours already waiting for that Clover profile move to the card.
4. The Clover role becomes the Registry role at that restaurant's company when the card has none there
   yet (Registry stays the source: a role already in Registry is never changed). Clover's trainee role
   (spelled "Tainee" at Mount Dora) means Trainee: no job role is set until Training ends.

It does not guess. Two possible cards, two Training accounts / two applications with that name, or (no exact
match but) a card with a similar name or the same email (Pino, 4 Dec: the second Brooke), and the profile
stays in Registry's "to link" list; Tips will not finalize a day with work that has no person.
Every step is written to the Registry history as done by "Clover auto-filing".
"""
from __future__ import annotations

from sqlalchemy import select

from . import models as m
from . import employee_directory as directory

AUTO = "CLOVER_AUTO_FILE"
ENABLED = True        # tests of the manual hold path switch it off
TRAINEE_NAMES = {"trainee", "tainee"}
# Clover role name -> Registry role name, where they differ (clover_role_sync.ROLE_ALIASES/ROLE_MAP, reversed).
CLOVER_TO_REGISTRY = {"line cook": "Cook", "dishwashers": "Dishwasher", "team leade": "Team Leader",
                      "server help": "Server Assistant"}
# Clover's generic roles say nothing about the job (Admin also covers owners): never copied to Registry.
NOT_A_JOB = {"employee", "admin"} | TRAINEE_NAMES


def _key(value):
    return " ".join(sorted(directory._normalized(value).split()))


def _email(value):
    return (value or "").strip().casefold()


def _site_company(db, location_id):
    from .hire_flow import sites
    return next((s.company_id for s in sites(db) if s.location_id == location_id), None)


def matches(db, snapshot):
    """(card ids, {kind: [record ids not yet on a card]}) for exact name/email matches."""
    name, email = _key(snapshot.get("name")), _email(snapshot.get("email"))
    if not name and not email:
        return set(), {}

    def same(other_name, other_email=None):
        return bool((name and _key(other_name) == name) or (email and _email(other_email) == email))

    cards = {e.id for e in db.scalars(directory.canonical_employees()) if same(e.display_name, e.email)}
    for link in db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.employee_id.is_not(None))):
        if same((link.snapshot or {}).get("name"), (link.snapshot or {}).get("email")):
            cards.add(directory.resolve_employee_id(db, link.employee_id))
    records = {}

    def found(kind, target_id):
        person = directory.context_person_id(db, kind, target_id)
        if person is not None:
            cards.add(person)
        else:
            records.setdefault(kind, []).append(target_id)

    for training_id, actor_name, kind in db.execute(select(m.TrainingAccount.id, m.ActingIdentity.display_name,
            m.ActingIdentity.kind).join(m.ActingIdentity, m.ActingIdentity.id == m.TrainingAccount.acting_identity_id)):
        if kind == "HUMAN_USER" and same(actor_name):
            found("TRAINING", training_id)
    for person in db.scalars(select(m.CandidatePerson)):
        if same(person.full_name, person.primary_email):
            found("CANDIDATE", person.id)
    return cards, records


def _set_role(db, card_id, location_id, snapshot):
    """Registry role from the Clover role, only when the card has no role at this company yet."""
    from . import access_profiles as profiles
    from .clover_role_sync import registry_roles
    clover_names = [r.get("name") or "" for r in (snapshot.get("roles") or [])]
    if any(n.strip().casefold() in TRAINEE_NAMES for n in clover_names):
        return "Trainee"
    company_id = _site_company(db, location_id)
    if company_id is None:
        return None
    if registry_roles(db, card_id, company_id):
        return None
    catalog = {r.name.casefold(): r for r in db.scalars(select(m.RestaurantRole).where(m.RestaurantRole.active.is_not(False)))}
    wanted = []
    for n in clover_names:
        key = n.strip().casefold()
        if key in NOT_A_JOB:
            continue
        role = catalog.get((CLOVER_TO_REGISTRY.get(key) or n).strip().casefold())
        if role is not None and role not in wanted:
            wanted.append(role)
    if not wanted:
        return None
    try:
        with db.begin_nested():
            member = profiles.membership(db, f"employee:{card_id}", company_id)
            for role in wanted:
                profiles.assign_role(db, membership_id=member.id, role_id=role.id)
    except ValueError as exc:            # e.g. no area set for the role at this company: leave it for Registry
        return f"role not set: {exc}"
    return ", ".join(r.name for r in wanted)


def file_link(db, link):
    """File one Clover profile with no person. Returns what was done, or None when it must wait."""
    if link.employee_id is not None or link.state != "PRESENT":
        return None
    snapshot = link.snapshot or {}
    if not (snapshot.get("name") or "").strip():
        return None
    cards, records = matches(db, snapshot)
    if len(cards) > 1 or any(len(ids) > 1 for ids in records.values()):
        directory._event(db, "AUTO_FILE_WAIT", link=link, details={
            "reason": "more than one possible person", "cards": sorted(cards),
            "records": {k: sorted(v) for k, v in records.items()}})
        return None
    if cards:
        card_id, how = next(iter(cards)), "existing card"
    elif directory.candidates(db, snapshot):
        # Pino, 4 Dec 2026 (the second Brooke): a new card is never made while a person with a similar
        # name or the same email exists. That one waits in Registry for a human to choose.
        directory._event(db, "AUTO_FILE_WAIT", link=link, details={
            "reason": "a similar person exists", "similar": [c["employee"].id for c in directory.candidates(db, snapshot)]})
        return None
    else:
        card = directory.create_person(db, display_name=snapshot["name"].strip(), email=snapshot.get("email"))
        directory._event(db, "AUTO_FILE_CREATE", employee_id=card.id, link=link,
                         details={"from": "Training/Selection" if records else "Clover"})
        card_id, how = card.id, "new card"
    for kind, ids in records.items():
        directory.link_context(db, employee_id=card_id, kind=kind, target_id=ids[0])
    employee = directory.auto_attach_link(db, link=link, employee_id=card_id)
    role = _set_role(db, employee.id, link.location_id, snapshot)
    result = {"link_id": link.id, "card_id": employee.id, "how": how,
              "records": {k: v[0] for k, v in records.items()}, "role": role}
    directory._event(db, "AUTO_FILE", employee_id=employee.id, link=link, details=result)
    db.flush()
    return result


def file_pending(db, link_ids):
    """File every pending Clover profile in `link_ids`; returns (filed, still_pending_ids)."""
    filed, waiting = [], []
    if not ENABLED:
        return filed, list(link_ids)
    for link_id in link_ids:
        link = db.get(m.EmployeeCloverLink, link_id)
        try:
            with db.begin_nested():
                done = file_link(db, link) if link is not None else None
        except ValueError as exc:         # a rule refused it (e.g. a record already on another card): it waits
            done = None
            directory._event(db, "AUTO_FILE_WAIT", link=link, details={"reason": str(exc)[:300]})
        (filed.append(done) if done else waiting.append(link_id))
    return filed, waiting
