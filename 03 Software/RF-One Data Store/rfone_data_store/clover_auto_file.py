"""People added in Clover are filed in RF-One by themselves (CLOVER_AUTO_FILE_001, Shelbi, 14 Dec 2026).

Managers keep adding new people in Clover, the way they always have. When the Clover import sees a Clover
employee that no RF-One person is linked to, RF-One files it at once, with nobody asked and nothing sent:

1. It reuses an existing Registry card or Selection identity automatically only with corroborated
   exact NAME AND EMAIL (both nonempty). A name alone, or an email alone, is a review suggestion, not
   proof of identity. A previously verified Clover merchant+employee link remains authoritative.
2. One corroborated card found: the Clover profile goes on that card. Training accounts identified by
   display name alone must be explicitly linked, not silently merged. A possible Registry, Training or
   Selection match with insufficient evidence remains pending for confirmation. Only when none exists
   is a new card made from Clover (name and email).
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


def _verified_person_match(snapshot_name, snapshot_email, other_name, other_email):
    """Only corroborated identity evidence authorizes automatic cross-source linking.

    A name alone is not globally unique, and an email alone can be shared or stale.
    Previously confirmed provider IDs are resolved by EmployeeCloverLink upstream.
    """
    return bool(snapshot_name and snapshot_email
                and _key(other_name) == snapshot_name
                and _email(other_email) == snapshot_email)


def matches(db, snapshot):
    """Confirmed matching candidates only; name-only suggestions stay for manual review."""
    name, email = _key(snapshot.get("name")), _email(snapshot.get("email"))
    if not name or not email:
        return set(), {}

    def verified(other_name, other_email=None):
        return _verified_person_match(name, email, other_name, other_email)

    cards = {e.id for e in db.scalars(directory.canonical_employees())
             if verified(e.display_name, e.email)}
    for link in db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.employee_id.is_not(None))):
        other = link.snapshot or {}
        if verified(other.get("name"), other.get("email")):
            cards.add(directory.resolve_employee_id(db, link.employee_id))
    records = {}
    for person in db.scalars(select(m.CandidatePerson)):
        if verified(person.full_name, person.primary_email):
            linked = directory.context_person_id(db, "CANDIDATE", person.id)
            if linked is not None:
                cards.add(linked)
            else:
                records.setdefault("CANDIDATE", []).append(person.id)
    # A TrainingAccount/ActingIdentity display name carries no verified email.
    # Do not join someone else's course history to a Clover namesake.
    return cards, records


def _unverified_sources(db, snapshot, verified_records):
    """Flag orphan people whose name matches, but whose identity is not corroborated.

    A verified Selection candidate is deliberately excluded; its record can be
    attached to the new canonical card without requiring an extra human step.
    Training identities without reliable email still require explicit review.
    """
    name = _key(snapshot.get("name"))
    if not name:
        return False
    accepted_candidates = set(verified_records.get("CANDIDATE", []))
    if any(person.id not in accepted_candidates and _key(person.full_name) == name
           for person in db.scalars(select(m.CandidatePerson))):
        return True
    return any(kind == "HUMAN_USER" and _key(actor_name) == name
               for actor_name, kind in db.execute(
                   select(m.ActingIdentity.display_name, m.ActingIdentity.kind)
                   .join(m.TrainingAccount, m.TrainingAccount.acting_identity_id == m.ActingIdentity.id)))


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
    elif (suggestions := directory.candidates(db, snapshot)) or _unverified_sources(db, snapshot, records):
        # Possible person, but no verified identity: never auto-link by name alone,
        # and never create a new card behind the manager's back.
        directory._event(db, "AUTO_FILE_WAIT", link=link, details={
            "reason": "identity needs confirmation",
            "similar": [c["employee"].id for c in suggestions]})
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
