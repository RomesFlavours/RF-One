"""From selected candidate to employee on Clover (HIRE_FLOW_001, Product Owner 2026-12-03).

One record per person sent to Training from Selection (`HireFlowEntry`), on top of the existing identity
and Registry structures, never a second registry:

  * the Registry card is the existing `Employee`; it is bridged to the Selection person (`CANDIDATE`) and,
    after activation, to the RF-One account (`RFONE_ACCOUNT`) through `EmployeeContextLink`;
  * the site is the card's company membership (Roles & Areas), created at Send to Training;
  * the planned role is kept on the entry and becomes a role assignment only at Confirm hire, with the area
    of the role in that company (REGISTRY_ROLE_AREA_001);
  * the Clover employee ID is the card's `EmployeeCloverLink` in the site's merchant; its Clover roles are the
    card's Registry roles at that site, plus Trainee while in Training (`clover_role_sync`, Registry is the
    source of roles, Product Owner 2026-12-03).

Each step keeps its own outcome (card, invitation, Clover at entry, Clover at hire), so a failed step can be
resumed alone. No network call is made here except through the Clover writer passed in; callers commit.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String, Text, select, func

from . import models as m
from . import access_profiles as profiles
from . import employee_directory as directory
from . import people_registry as people
from .selection import workspace_models as selection
from .training import enrollment as _enrollment  # noqa: F401  (registers training_enrollment_invitations, a foreign key target)
from .technical.connectors.clover import employee_writer as clover

S_IDENTITY = "IDENTITY_REQUIRED"         # the card must be chosen by the person in charge
S_TRAINEE = "TRAINEE"
S_EMPLOYEE = "EMPLOYEE"
S_RELEASED = "RELEASED"                   # released from Training without a hire (Archive), reason recorded

# Pino, 14 Dec 2026: Release from Training -> Archive records why. Kept structured so Selection can later
# recognise a person released for these reasons when they apply again.
RELEASE_REASONS = {
    "NO_SHOW": ("Stopped coming or did not show up", "Non si è più presentato"),
    "QUIT": ("Left on their own", "Ha lasciato di sua scelta"),
    "NOT_SUITABLE": ("Not suitable for the role", "Non adatto al ruolo"),
    "CONDUCT": ("Conduct or reliability", "Comportamento o affidabilità"),
    "NO_POSITION": ("No position available", "Nessuna posizione disponibile"),
    "OTHER": ("Other (explain in the note)", "Altro (spiega nella nota)"),
}

# Step outcomes
PENDING, DONE, FAILED = "PENDING", "DONE", "FAILED"
BLOCKED, UNCERTAIN, WORKING = "BLOCKED", "UNCERTAIN", "WORKING"


class HireFlowEntry(m.Base):
    __tablename__ = "hire_flow_entries"

    id = Column(Integer, primary_key=True)
    selection_id = Column(ForeignKey("selection_workspace_position_candidates.id"), unique=True, nullable=True)
    person_id = Column(ForeignKey("candidate_persons.id"), nullable=True, index=True)
    employee_id = Column(ForeignKey("employees.id"), nullable=True, index=True)
    restaurant_id = Column(ForeignKey("restaurants.id"), nullable=False)
    planned_role_id = Column(ForeignKey("restaurant_roles.id"), nullable=False)
    status = Column(String(24), nullable=False, default=S_IDENTITY)
    name = Column(String(255), nullable=False, default="")
    email = Column(String(255), nullable=False, default="")
    phone = Column(String(64), nullable=False, default="")
    invitation_id = Column(ForeignKey("training_enrollment_invitations.id"), nullable=True)
    invite_state = Column(String(16), nullable=False, default=PENDING)
    invite_message = Column(Text, nullable=False, default="")
    clover_employee_id = Column(String(128), nullable=True)
    clover_entry_state = Column(String(16), nullable=False, default=PENDING)
    clover_entry_message = Column(Text, nullable=False, default="")
    clover_entry_roles = Column(JSON, nullable=True)       # Clover roles found before the entry update (history)
    clover_hire_state = Column(String(16), nullable=False, default=PENDING)
    clover_hire_message = Column(Text, nullable=False, default="")
    created_by_id = Column(ForeignKey("rfone_accounts.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    hired_at = Column(DateTime(timezone=True), nullable=True)
    hired_by_id = Column(ForeignKey("rfone_accounts.id"), nullable=True)


class CardChoiceRequired(ValueError):
    """More than one card could be this person, or only a name matches: the person in charge chooses."""

    def __init__(self, candidates):
        super().__init__("Choose the Registry card of this person.")
        self.candidates = candidates


def now():
    return datetime.now(timezone.utc)


def _it():
    import os
    return os.environ.get("RFONE_UI_LANGUAGE") == "it"


def _t(en, it):
    return it if _it() else en


# ---------------------------------------------------------------------------
# Sites: a restaurant, its company (same legal entity) and its Clover merchant
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Site:
    restaurant_id: int
    name: str
    company_id: int | None
    location_id: int | None
    merchant_id: str | None          # the Clover merchant ID


def site(db, restaurant_id) -> Site | None:
    restaurant = db.get(m.Restaurant, restaurant_id) if restaurant_id else None
    if restaurant is None:
        return None
    link = db.scalar(select(m.RestaurantLocation).where(m.RestaurantLocation.restaurant_id == restaurant.id,
        m.RestaurantLocation.valid_to.is_(None)).order_by(m.RestaurantLocation.is_primary.desc(), m.RestaurantLocation.id))
    location = db.get(m.Location, link.location_id) if link else None
    merchant = db.get(m.Merchant, location.merchant_id) if location else None
    company = db.scalar(select(profiles.CompanyContext.id).where(
        profiles.CompanyContext.legal_entity_id == restaurant.legal_entity_id)) if restaurant.legal_entity_id else None
    return Site(restaurant.id, restaurant.name, company, location.id if location else None,
                merchant.source_merchant_id if merchant else None)


def sites(db):
    return [s for s in (site(db, r) for r in db.scalars(select(m.Restaurant.id).order_by(m.Restaurant.id))) if s and s.location_id]


# ---------------------------------------------------------------------------
# Cards: who could this person be in the Registry
# ---------------------------------------------------------------------------

def _name_key(value):
    words = re.findall(r"\w+", unicodedata.normalize("NFKC", value or "").casefold())
    return " ".join(sorted(words))


def _phone_key(value):
    digits = re.sub(r"\D", "", value or "")
    return digits[-10:] if len(digits) >= 7 else ""


def card_summary(db, employee_id):
    """Sites, open roles and Clover employee IDs of a card, for display before a choice."""
    card = db.get(m.Employee, employee_id)
    companies = {c.id: c.name for c in db.scalars(select(profiles.CompanyContext))}
    roles = {r.id: r.name for r in db.scalars(select(m.RestaurantRole))}
    memberships = []
    for member in db.scalars(select(profiles.CompanyMembership).where(profiles.CompanyMembership.employee_id == employee_id,
                                                                      profiles.CompanyMembership.valid_to.is_(None))):
        open_roles = [roles.get(a.role_id, "?") for a in db.scalars(select(profiles.RoleProfileAssignment).where(
            profiles.RoleProfileAssignment.membership_id == member.id, profiles.RoleProfileAssignment.valid_to.is_(None)))]
        memberships.append({"company": companies.get(member.company_id, "?"), "company_id": member.company_id, "roles": open_roles})
    locations = {l.id: l.name for l in db.scalars(select(m.Location))}
    clover_ids = [{"location": locations.get(l.location_id, "?"), "location_id": l.location_id,
                   "employee_id": l.external_employee_id, "state": l.state}
                  for l in db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.employee_id == employee_id)
                                      .order_by(m.EmployeeCloverLink.location_id, m.EmployeeCloverLink.id))]
    return {"id": card.id, "name": card.display_name or "", "email": card.email or "", "phone": card.phone or "",
            "memberships": memberships, "clover": clover_ids}


def card_candidates(db, *, name="", email="", phone=""):
    """Active cards with the same email, phone or name. Suggestions only, never a decision."""
    email_key, phone_key, name_key = (email or "").strip().casefold(), _phone_key(phone), _name_key(name)
    out = []
    for card in db.scalars(directory.canonical_employees().order_by(m.Employee.display_name, m.Employee.id)):
        if not directory.employee_is_active(card, []):
            continue
        reasons = []
        if email_key and (card.email or "").strip().casefold() == email_key:
            reasons.append("email")
        if phone_key and _phone_key(card.phone) == phone_key:
            reasons.append("phone")
        if name_key and _name_key(card.display_name) == name_key:
            reasons.append("name")
        if reasons:
            out.append({**card_summary(db, card.id), "reasons": reasons})
    return sorted(out, key=lambda c: (not ({"email", "phone"} & set(c["reasons"])), c["name"].casefold(), c["id"]))


def evident_card(candidates):
    """The single card with contact evidence, when no other card has any; else None."""
    with_evidence = [c for c in candidates if {"email", "phone"} & set(c["reasons"])]
    return with_evidence[0]["id"] if len(with_evidence) == 1 else None


def card_for_account(db, account_id):
    return directory.context_person_id(db, "RFONE_ACCOUNT", account_id) if account_id else None


def placeholder_login(db, employee_id):
    """Only reuse the single inert Registry login, with the same checks as Assign Courses."""
    card_id = directory.resolve_employee_id(db, employee_id)
    accounts = list(db.scalars(select(m.RFOneAccount).join(m.EmployeeContextLink,
        m.EmployeeContextLink.rfone_account_id == m.RFOneAccount.id).where(m.EmployeeContextLink.employee_id == card_id)))
    if len(accounts) != 1:
        return None
    account = accounts[0]
    if (not profiles.unused_employee_login(db, account)
            or profiles.has_additional_role_access(db, card_id, account.id)):
        return None
    return account


def card_for_person(db, person_id):
    if not person_id:
        return None
    link = db.scalar(select(m.EmployeeContextLink).where(m.EmployeeContextLink.candidate_person_id == person_id))
    return directory.resolve_employee_id(db, link.employee_id) if link else None


def _event(db, action, card_id, actor_id, **details):
    directory._event(db, action, employee_id=card_id, account_id=actor_id, details=details)


def merge_account_roles(db, account_id, card_id, actor_id):
    """One person, one list of sites and roles (Pino, 14 Dec 2026: Sophie Rao showed Server twice after her
    Training account was linked to her card). The account's open company memberships become the card's:
    a company the card does not have yet moves to the card as it is; in a company the card already has, each
    role moves to the card's membership, and a role the card already holds there is closed on the account
    side (the card's row stays, with its own dates). Every step is a Registry event; nothing is deleted."""
    stamp = now()
    rows = list(db.scalars(select(profiles.CompanyMembership).where(
        profiles.CompanyMembership.account_id == account_id, profiles.CompanyMembership.valid_to.is_(None))
        .order_by(profiles.CompanyMembership.id).with_for_update()))
    for own in rows:
        card_row = db.scalar(select(profiles.CompanyMembership).where(
            profiles.CompanyMembership.employee_id == card_id, profiles.CompanyMembership.company_id == own.company_id,
            profiles.CompanyMembership.valid_to.is_(None)).with_for_update())
        if card_row is None:
            own.account_id, own.employee_id = None, card_id
            profiles.event(db, "MEMBERSHIP_IDENTITY_LINKED", actor_id, membership_id=own.id, employee_id=card_id,
                           previous_account_id=account_id)
            continue
        held = {a.role_id for a in db.scalars(select(profiles.RoleProfileAssignment).where(
            profiles.RoleProfileAssignment.membership_id == card_row.id, profiles.RoleProfileAssignment.valid_to.is_(None)))}
        for a in list(db.scalars(select(profiles.RoleProfileAssignment).where(
                profiles.RoleProfileAssignment.membership_id == own.id, profiles.RoleProfileAssignment.valid_to.is_(None))
                .order_by(profiles.RoleProfileAssignment.id).with_for_update())):
            if a.role_id in held:
                a.valid_to = stamp
                profiles.event(db, "ROLE_DUPLICATE_CLOSED_ON_LINK", actor_id, id=a.id, role_id=a.role_id,
                               kept_membership_id=card_row.id)
            else:
                a.membership_id = card_row.id
                held.add(a.role_id)
                profiles.event(db, "ROLE_MOVED_TO_CARD_ON_LINK", actor_id, id=a.id, role_id=a.role_id,
                               from_membership_id=own.id, to_membership_id=card_row.id)
        own.valid_to = stamp
        profiles.event(db, "MEMBERSHIP_MERGED_INTO_CARD", actor_id, membership_id=own.id, card_membership_id=card_row.id,
                       account_id=account_id, employee_id=card_id)
    db.flush()


def link_account_to_card(db, *, account_id, employee_id, actor_id):
    """HIRE_FLOW_001 §1: bind an RF-One/Training account (and its Selection person) to an existing card.
    The account's sites and roles join the card's (`merge_account_roles`); Clover employee IDs are not touched."""
    account = db.get(m.RFOneAccount, account_id)
    if account is None:
        raise ValueError(_t("Account not found.", "Account non trovato."))
    card_id = directory.resolve_employee_id(db, employee_id)
    card = db.get(m.Employee, card_id)
    if card is None or not directory.employee_is_active(card, []):
        raise ValueError(_t("Choose an active Registry card.", "Scegli una scheda anagrafica attiva."))
    known = card_for_account(db, account_id)
    if known is not None and known != card_id:
        raise ValueError(_t("This account is already linked to another card.", "Questo account è già collegato a un'altra scheda."))
    directory.link_context(db, employee_id=card_id, kind="RFONE_ACCOUNT", target_id=account_id, account_id=actor_id)
    person = people.person_for_account(db, account_id)
    if person is not None and card_for_person(db, person.id) is None:
        directory.link_context(db, employee_id=card_id, kind="CANDIDATE", target_id=person.id, account_id=actor_id)
    from .training import workspace as ws
    link = db.scalar(select(m.RFOneTrainingIdentityLink).where(m.RFOneTrainingIdentityLink.rfone_account_id == account_id))
    if link is not None:
        profile = ws.profile(db, link.training_account_id)
        if profile.employee_id is None and db.scalar(select(ws.TrainingStudentProfile).where(
                ws.TrainingStudentProfile.employee_id == card_id)) is None:
            profile.employee_id = card_id
    merge_account_roles(db, account_id, card_id, actor_id)
    _event(db, "HIRE_FLOW_CARD_LINKED", card_id, actor_id, account_id=account_id,
           person_id=person.id if person else None)
    # A direct invitation that was waiting for the card choice (more than one possible card) takes this card.
    from .training import enrollment as enroll
    invitation_ids = list(db.scalars(select(enroll.EnrollmentInvitation.id).where(enroll.EnrollmentInvitation.account_id == account_id)))
    waiting = db.scalar(select(HireFlowEntry).where(HireFlowEntry.invitation_id.in_(invitation_ids),
                                                     HireFlowEntry.status == S_IDENTITY)) if invitation_ids else None
    if waiting is not None:
        attach_card(db, waiting, card_id, actor_id)
    db.flush()
    return card_id


# ---------------------------------------------------------------------------
# Entry from Selection
# ---------------------------------------------------------------------------

def entry_for_selection(db, selection_id):
    return db.scalar(select(HireFlowEntry).where(HireFlowEntry.selection_id == selection_id)) if selection_id else None


def entry_for_card(db, card_id):
    return db.scalar(select(HireFlowEntry).where(HireFlowEntry.employee_id == card_id)
                     .order_by(HireFlowEntry.id.desc())) if card_id else None


def position_setup(db, position):
    """(site, role) of a Selection position, or the list of what is missing."""
    missing = []
    the_site = site(db, position.restaurant_id) if position.restaurant_id else None
    role = db.get(m.RestaurantRole, position.planned_role_id) if position.planned_role_id else None
    if the_site is None or the_site.company_id is None or the_site.location_id is None:
        missing.append("site")
    if role is None or role.active is False:
        missing.append("role")
    return the_site, role, missing


def start_from_selection(db, *, source, position, hirer_id):
    """Create (or return) the entry of a Selection candidate sent to Training. `source` is the
    `enrollment.confirmed_candidates` row. Resolves the card when the evidence is unique."""
    entry = entry_for_selection(db, source["id"])
    if entry is not None:
        return entry, False
    the_site, role, missing = position_setup(db, position)
    if missing:
        raise ValueError(_t("Complete the site and the planned role on the position first.",
                            "Completa prima la sede e il ruolo previsto sulla posizione."))
    entry = HireFlowEntry(selection_id=source["id"], person_id=source["person_id"], restaurant_id=the_site.restaurant_id,
                          planned_role_id=role.id, status=S_IDENTITY, name=source["name"] or "",
                          email=(source["email"] or "").strip(), phone=source["phone"] or "", created_by_id=hirer_id)
    db.add(entry)
    db.flush()
    card_id = card_for_person(db, source["person_id"])
    if card_id is None:
        candidates = card_candidates(db, name=entry.name, email=entry.email, phone=entry.phone)
        card_id = evident_card(candidates)
        if card_id is None and not candidates:
            card_id = directory.create_person(db, display_name=entry.name, email=entry.email or None,
                                              phone=entry.phone or None, account_id=hirer_id).id
    if card_id is not None:
        attach_card(db, entry, card_id, hirer_id)
    _event(db, "HIRE_FLOW_SENT_TO_TRAINING", entry.employee_id, hirer_id, entry_id=entry.id,
           selection_id=entry.selection_id, restaurant_id=entry.restaurant_id, planned_role_id=entry.planned_role_id)
    db.flush()
    return entry, True


def _site_and_role(db, restaurant_id, planned_role_id):
    the_site = site(db, restaurant_id) if restaurant_id else None
    role = db.get(m.RestaurantRole, planned_role_id) if planned_role_id else None
    if the_site is None or the_site.company_id is None or the_site.location_id is None:
        raise ValueError(_t("Choose the site.", "Scegli la sede."))
    if role is None or role.active is False:
        raise ValueError(_t("Choose the planned role.", "Scegli il ruolo previsto."))
    return the_site, role


def start_direct(db, *, invitation, restaurant_id, planned_role_id, hirer_id):
    """Pino, 14 Dec 2026: a person invited to Training directly (not from Selection) is a Trainee in the
    Registry too. Same entry as Send to Training, tied to the invitation instead of a Selection candidate:
    card resolved the same way (an evident card, a new card when there is none, the person in charge chooses
    otherwise), membership at the site, planned role kept for Confirm hire."""
    the_site, role = _site_and_role(db, restaurant_id, planned_role_id)
    entry = HireFlowEntry(selection_id=None, person_id=invitation.person_id, restaurant_id=the_site.restaurant_id,
                          planned_role_id=role.id, status=S_IDENTITY, name=invitation.name or "",
                          email=(invitation.email or "").strip(), phone=invitation.phone or "", created_by_id=hirer_id,
                          invitation_id=invitation.id, invite_state=DONE)
    db.add(entry)
    db.flush()
    card_id = card_for_account(db, invitation.account_id) or card_for_person(db, invitation.person_id)
    if card_id is None:
        candidates = card_candidates(db, name=entry.name, email=entry.email, phone=entry.phone)
        card_id = evident_card(candidates)
        if card_id is None and not candidates:
            card_id = directory.create_person(db, display_name=entry.name or entry.email, email=entry.email or None,
                                              phone=entry.phone or None, account_id=hirer_id).id
    if card_id is not None:
        attach_card(db, entry, card_id, hirer_id)
        if invitation.account_id and card_for_account(db, invitation.account_id) is None:
            link_account_to_card(db, account_id=invitation.account_id, employee_id=card_id, actor_id=hirer_id)
    _event(db, "HIRE_FLOW_SENT_TO_TRAINING", entry.employee_id, hirer_id, entry_id=entry.id, invitation_id=invitation.id,
           restaurant_id=entry.restaurant_id, planned_role_id=entry.planned_role_id)
    db.flush()
    return entry


def start_for_student(db, *, account_id, restaurant_id, planned_role_id, actor_id):
    """A student already in Training and linked to a Registry card, without a hire entry (invited before
    14 Dec 2026, or entered in the Registry by hand): the entry is opened on that card, so Confirm hire
    closes the Training position with the planned role instead of Archive."""
    card_id = card_for_account(db, account_id)
    if card_id is None:
        raise ValueError(_t("Link the student to a Registry card first.", "Collega prima lo studente a una scheda anagrafica."))
    current = entry_for_card(db, card_id)
    if current is not None and current.status in (S_IDENTITY, S_TRAINEE):
        raise ValueError(_t("This person already has an open hire record.", "Questa persona ha già una scheda di assunzione aperta."))
    the_site, role = _site_and_role(db, restaurant_id, planned_role_id)
    account = db.get(m.RFOneAccount, account_id)
    person = people.person_for_account(db, account_id)
    card = db.get(m.Employee, card_id)
    entry = HireFlowEntry(selection_id=None, person_id=person.id if person else None, restaurant_id=the_site.restaurant_id,
                          planned_role_id=role.id, status=S_IDENTITY, name=(card.display_name if card else "") or "",
                          email=(account.email if account else "") or "", phone="", created_by_id=actor_id,
                          invite_state=DONE)
    db.add(entry)
    db.flush()
    attach_card(db, entry, card_id, actor_id)
    _event(db, "HIRE_FLOW_OPENED_FOR_STUDENT", card_id, actor_id, entry_id=entry.id, account_id=account_id,
           restaurant_id=entry.restaurant_id, planned_role_id=entry.planned_role_id)
    db.flush()
    return entry


def identity_candidates(db, entry):
    return card_candidates(db, name=entry.name, email=entry.email, phone=entry.phone)


def choose_card(db, entry, choice, actor_id):
    """`choice` is 'card:<id>' among the current candidates, or 'new'."""
    if entry.status != S_IDENTITY:
        raise ValueError(_t("The card of this person is already set.", "La scheda di questa persona è già scelta."))
    if choice == "new":
        card_id = directory.create_person(db, display_name=entry.name, email=entry.email or None,
                                          phone=entry.phone or None, account_id=actor_id).id
    else:
        allowed = {f"card:{c['id']}" for c in identity_candidates(db, entry)}
        if choice not in allowed:
            raise ValueError(_t("The list of cards changed. Review it and choose again.",
                                "L'elenco delle schede è cambiato. Controllalo e scegli di nuovo."))
        card_id = int(choice.split(":", 1)[1])
    attach_card(db, entry, card_id, actor_id)
    return card_id


def attach_card(db, entry, card_id, actor_id):
    """The card becomes this person: Selection person bridged, Trainee at the site (company membership)."""
    card_id = directory.resolve_employee_id(db, card_id)
    linked = card_for_person(db, entry.person_id)
    if linked is not None and linked != card_id:
        raise ValueError(_t("This Selection person is already linked to another card.",
                            "Questa persona di Selection è già collegata a un'altra scheda."))
    if entry.person_id and linked is None:
        directory.link_context(db, employee_id=card_id, kind="CANDIDATE", target_id=entry.person_id, account_id=actor_id)
    the_site = site(db, entry.restaurant_id)
    profiles.membership(db, f"employee:{card_id}", the_site.company_id, actor_id)
    entry.employee_id, entry.status, entry.updated_at = card_id, S_TRAINEE, now()
    from .training import enrollment as enroll
    enroll.mark_trainee(db, entry.person_id)
    _event(db, "HIRE_FLOW_TRAINEE", card_id, actor_id, entry_id=entry.id, company_id=the_site.company_id,
           restaurant_id=entry.restaurant_id, planned_role_id=entry.planned_role_id)
    db.flush()


def on_activation(db, invitation, account_id):
    """After the invitation is activated, the new RF-One account belongs to the entry's card."""
    entry = db.scalar(select(HireFlowEntry).where(HireFlowEntry.invitation_id == invitation.id)) or \
        entry_for_selection(db, invitation.selection_id)
    if entry is None:
        return None
    if entry.person_id is None and invitation.person_id:
        entry.person_id = invitation.person_id      # direct invitation: the person exists from activation
        from .training import enrollment as enroll
        enroll.mark_trainee(db, entry.person_id)
        if entry.employee_id is not None and card_for_person(db, entry.person_id) is None:
            directory.link_context(db, employee_id=entry.employee_id, kind="CANDIDATE", target_id=entry.person_id,
                                   account_id=invitation.created_by_id)
    if entry.employee_id is None:
        return None
    if card_for_account(db, account_id) is None:
        link_account_to_card(db, account_id=account_id, employee_id=entry.employee_id, actor_id=invitation.created_by_id)
    return entry


# ---------------------------------------------------------------------------
# Invitation (one per entry; a failed delivery is resumed alone)
# ---------------------------------------------------------------------------

def invitation_needed(db, entry):
    from .training import enrollment as enroll
    if entry.status == S_IDENTITY or entry.invite_state == DONE:
        return False
    invitation = db.get(enroll.EnrollmentInvitation, entry.invitation_id) if entry.invitation_id else None
    if invitation is not None and invitation.consumed_at:
        return False
    return True


def issue_invitation(db, entry, *, issuer_id):
    """Create the invitation (revoking an undelivered one of the same entry). Returns the token.
    The caller emails it after commit and records the delivery with `record_delivery`."""
    from .training import enrollment as enroll
    if not invitation_needed(db, entry):
        raise ValueError(_t("This person already has a Training invitation.", "Questa persona ha già un invito al Training."))
    if not entry.email:
        raise ValueError(_t("No email on the application: add it to the candidate before inviting.",
                            "Nessuna email nella candidatura: aggiungila al candidato prima dell'invito."))
    hirer = db.get(m.RFOneAccount, entry.created_by_id)
    invitation, token = enroll.issue(db, actor=hirer, email=entry.email, selection_id=entry.selection_id)
    invitation.created_by_id = issuer_id
    entry.invitation_id, entry.invite_state, entry.invite_message, entry.updated_at = invitation.id, WORKING, "", now()
    db.flush()
    return invitation, token


def record_delivery(db, entry, sent, message=""):
    entry.invite_state = DONE if sent else FAILED
    entry.invite_message = message
    entry.updated_at = now()
    _event(db, "HIRE_FLOW_INVITE_" + ("SENT" if sent else "FAILED"), entry.employee_id, None, entry_id=entry.id,
           invitation_id=entry.invitation_id, message=message)
    db.flush()


# ---------------------------------------------------------------------------
# Clover
# ---------------------------------------------------------------------------

def _store_clover_id(db, entry, the_site, employee_id, actor_id, how):
    link = db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.merchant_id == the_site.merchant_id,
                                                        m.EmployeeCloverLink.external_employee_id == employee_id))
    if link is None:
        link = m.EmployeeCloverLink(employee_id=entry.employee_id, location_id=the_site.location_id,
                                    merchant_id=the_site.merchant_id, external_employee_id=employee_id,
                                    snapshot={"id": employee_id, "source": "RF1_HIRE_FLOW"}, last_seen_at=now(), state="PRESENT")
        db.add(link)
    elif link.employee_id is None:
        link.employee_id = entry.employee_id
    elif link.employee_id != entry.employee_id:
        raise ValueError(_t("This Clover employee belongs to another card.", "Questo dipendente Clover appartiene a un'altra scheda."))
    entry.clover_employee_id = employee_id
    db.flush()
    _event(db, "HIRE_FLOW_CLOVER_ID", entry.employee_id, actor_id, entry_id=entry.id, merchant_id=the_site.merchant_id,
           clover_employee_id=employee_id, how=how)


def _writer_for(the_site, writer_factory):
    if the_site is None or not the_site.merchant_id:
        raise clover.WriterNotAvailable(_t("This site has no Clover merchant.", "Questa sede non ha un merchant Clover."))
    return (writer_factory or clover.get_writer)(the_site.merchant_id)


def _set(entry, phase, state, message, roles=None):
    setattr(entry, f"clover_{phase}_state", state)
    setattr(entry, f"clover_{phase}_message", message)
    if phase == "entry":
        entry.clover_entry_roles = roles
    entry.updated_at = now()


def custom_id(entry):
    return f"RF1-{entry.employee_id}"


def _sync(db, entry, phase, writer, the_site, employee_id, actor_id):
    """Clover roles of the entry's card at its site := its Registry roles there (Registry is the source of
    roles, Product Owner 2026-12-03), on the same Clover employee ID."""
    from . import clover_role_sync as sync
    state, detail = sync.sync_person(db, entry.employee_id, the_site, writer, employee_id=employee_id)
    reason = detail.get("reason", "")
    if state in ("DONE", "UNCHANGED"):
        _set(entry, phase, DONE, "", roles=detail.get("before") if phase == "entry" else None)
        _event(db, f"HIRE_FLOW_CLOVER_{phase.upper()}_ROLES", entry.employee_id, actor_id, entry_id=entry.id,
               clover_employee_id=employee_id, before=detail.get("before"), after=detail.get("after"))
        return DONE
    if state in ("UNKNOWN", "PARTIAL"):
        _set(entry, phase, UNCERTAIN, reason + _t(" Try again: RF-One reads Clover first.", " Riprova: RF-One legge prima Clover."))
        return UNCERTAIN
    if state == "MISSING_ROLE":
        _set(entry, phase, BLOCKED, _t("Role missing in Registry for this site: nothing was written to Clover.",
                                       "Ruolo mancante in Registry per questa sede: su Clover non è stato scritto nulla."))
        return BLOCKED
    if state == "KEPT":                                      # a 2026-12-17 rule keeps the current Clover role
        _set(entry, phase, DONE, reason, roles=detail.get("before") if phase == "entry" else None)
        _event(db, f"HIRE_FLOW_CLOVER_{phase.upper()}_ROLES", entry.employee_id, actor_id, entry_id=entry.id,
               clover_employee_id=employee_id, before=detail.get("before"), after=detail.get("after"), rule=detail.get("rule"))
        return DONE
    if state == "CHOOSE_ROLE":
        _set(entry, phase, BLOCKED, reason)
        return BLOCKED
    if state == "VERIFY":
        _set(entry, phase, BLOCKED, _t(f"To verify: {detail.get('name')} ({reason}).", f"Da verificare: {detail.get('name')} ({reason})."))
        return BLOCKED
    _set(entry, phase, FAILED, _t(f"Clover: {reason}. Try again.", f"Clover: {reason}. Riprova."))
    return FAILED


def clover_entry(db, entry, *, actor_id, writer_factory=None, commit=None):
    """HIRE_FLOW_001 §3, as changed on 2026-12-03: in the site's merchant the card's existing Clover employee
    keeps its ID and gets its Registry roles for the site plus Trainee; when the card has none there, one is
    created with those roles, unless an unlinked Clover employee with the same name or email makes the link
    uncertain (reported, nothing created). `commit` is called before a creation is sent."""
    from . import clover_role_sync as sync
    if entry.status != S_TRAINEE:
        raise ValueError(_t("Clover at entry needs a Trainee with a card.", "Clover all'ingresso richiede un Trainee con scheda."))
    if entry.clover_entry_state == DONE:
        return DONE
    the_site = site(db, entry.restaurant_id)
    try:
        writer = _writer_for(the_site, writer_factory)
    except clover.WriterNotAvailable as exc:
        _set(entry, "entry", BLOCKED, str(exc)); return BLOCKED
    links = sync.site_links(db, entry.employee_id, the_site.location_id)
    if len(links) > 1:
        _set(entry, "entry", BLOCKED, _t("To verify: the card has more than one Clover employee at this site.",
                                         "Da verificare: la scheda ha più di un dipendente Clover in questa sede."))
        return BLOCKED
    employee_id = links[0].external_employee_id if links else entry.clover_employee_id
    if employee_id is None and entry.clover_entry_state in (UNCERTAIN, WORKING):
        found = writer.find_by_custom_id(custom_id(entry))
        if not found.ok:
            _set(entry, "entry", UNCERTAIN, _t("Clover did not confirm the creation and cannot be read now. Try again later.",
                                               "Clover non ha confermato la creazione e ora non si può verificare. Riprova più tardi."))
            return UNCERTAIN
        if len(found.employee_ids) > 1:
            _set(entry, "entry", BLOCKED, _t("Clover has more than one employee with this RF-One code: check Clover.",
                                             "Su Clover ci sono più dipendenti con questo codice RF-One: controlla Clover."))
            return BLOCKED
        if found.employee_ids:
            employee_id = found.employee_ids[0]
            _store_clover_id(db, entry, the_site, employee_id, actor_id, "RECOVERED_AFTER_TIMEOUT")
    if employee_id is not None:
        if entry.clover_employee_id != employee_id:
            entry.clover_employee_id = employee_id
        return _sync(db, entry, "entry", writer, the_site, employee_id, actor_id)

    uncertain = sync.uncertain_clover_match(db, writer, entry.employee_id, the_site)
    if uncertain is None:
        _set(entry, "entry", FAILED, _t("Clover could not be read. Try again.", "Clover non risponde. Riprova.")); return FAILED
    if uncertain:
        names = ", ".join(uncertain)
        _set(entry, "entry", BLOCKED, _t(f"To verify: on Clover there is already {names}, not linked to any card. Link it to this "
                                         "card in the Registry if it is the same person; nothing was created.",
                                         f"Da verificare: su Clover c'è già {names}, non collegato a nessuna scheda. Se è la stessa "
                                         "persona collegalo a questa scheda in Anagrafica; non è stato creato nulla."))
        return BLOCKED
    try:
        ids = sync.align_roles(writer, sync.desired_roles(db, entry.employee_id, the_site))
    except sync.RolesNotAligned as exc:
        _set(entry, "entry", FAILED, str(exc)); return FAILED
    _set(entry, "entry", WORKING, "")
    if commit:
        commit()
    result = writer.create_employee(name=entry.name or db.get(m.Employee, entry.employee_id).display_name,
                                    custom_id=custom_id(entry), role_id=ids[sync.TRAINEE])
    if result.outcome == "CREATED":
        view = writer.get_employee(result.employee_id)
        if view is None or view.employee_id != result.employee_id or view.custom_id != custom_id(entry):
            _set(entry, "entry", UNCERTAIN, "Clover creation identity could not be confirmed; no link changed.")
            return UNCERTAIN
        _store_clover_id(db, entry, the_site, result.employee_id, actor_id, "CREATED")
        _event(db, "HIRE_FLOW_CLOVER_CREATED", entry.employee_id, actor_id, entry_id=entry.id, merchant_id=the_site.merchant_id,
               clover_employee_id=result.employee_id)
        return _sync(db, entry, "entry", writer, the_site, result.employee_id, actor_id)
    if result.outcome == "REFUSED":
        _set(entry, "entry", FAILED, _t(f"Clover refused the creation: {result.message}", f"Clover ha rifiutato la creazione: {result.message}"))
        return FAILED
    _set(entry, "entry", UNCERTAIN, _t("Clover did not answer in time. Before trying again RF-One checks whether the employee was created.",
                                       "Clover non ha risposto in tempo. Prima di riprovare RF-One verifica se il dipendente è stato creato."))
    return UNCERTAIN


# ---------------------------------------------------------------------------
# Confirm hire
# ---------------------------------------------------------------------------

def role_area(db, company_id, role_id):
    """The area of the role in the company (REGISTRY_ROLE_AREA_001). Uses the Registry rule when the running
    Registry code has it, else the single active catalog area of the role (same result while no company has
    chosen another area)."""
    if hasattr(profiles, "company_role_area"):
        return profiles.company_role_area(db, company_id, role_id)
    ids = [a for a, in db.execute(select(m.OperationalAreaRole.operational_area_id).where(
        m.OperationalAreaRole.restaurant_role_id == role_id))
           if (db.get(m.OperationalArea, a) is not None and db.get(m.OperationalArea, a).active is not False)]
    return ids[0] if len(ids) == 1 else None


def release_reason_label(code):
    en, it = RELEASE_REASONS.get(code, (code, code))
    return _t(en, it)


def release_not_hired(db, *, card_id, account_id, training_account_id, reason_code, note, do_not_rehire, actor):
    """Release from Training with outcome Archive (Pino, 14 Dec 2026). Records the reason; the open hire record
    (if any) becomes RELEASED; a Trainee-only site membership (no role) is closed, never deleted; Selection gets
    a Not selected decision with the reason in the note. Nothing on Clover is changed."""
    note = " ".join((note or "").split())[:500]
    if reason_code not in RELEASE_REASONS:
        raise ValueError(_t("Choose the reason.", "Scegli il motivo."))
    if reason_code == "OTHER" and len(note) < 5:
        raise ValueError(_t("Explain the reason in the note.", "Spiega il motivo nella nota."))
    entry = None
    if card_id is not None:
        entry = db.scalar(select(HireFlowEntry).where(HireFlowEntry.employee_id == card_id,
            HireFlowEntry.status.in_((S_IDENTITY, S_TRAINEE))).order_by(HireFlowEntry.id.desc()).limit(1))
    closed = None
    if entry is not None:
        entry.status, entry.updated_at = S_RELEASED, now()
        the_site = site(db, entry.restaurant_id)
        if the_site and the_site.company_id:
            member = db.scalar(select(profiles.CompanyMembership).where(profiles.CompanyMembership.employee_id == card_id,
                profiles.CompanyMembership.company_id == the_site.company_id, profiles.CompanyMembership.valid_to.is_(None)))
            has_role = member is not None and db.scalar(select(profiles.RoleProfileAssignment.id).where(
                profiles.RoleProfileAssignment.membership_id == member.id, profiles.RoleProfileAssignment.valid_to.is_(None)).limit(1))
            if member is not None and not has_role:
                member.valid_to, closed = now(), member.id
        if entry.selection_id:
            from . import rfone_web_session as shared
            label = RELEASE_REASONS[reason_code][0]
            db.add(selection.WorkspaceDecision(position_candidate_id=entry.selection_id, decision=selection.D_NOT_SELECTED,
                reason_code="OTHER", note=f"Released from Training: {label}." + (f" {note}" if note else "")
                + (" Do not consider again." if do_not_rehire else ""),
                actor_account_id=actor.id, actor_name=shared.account_display_name(actor)))
    details = dict(reason=reason_code, note=note, do_not_rehire=bool(do_not_rehire), account_id=account_id,
                   training_account_id=training_account_id, entry_id=entry.id if entry else None,
                   trainee_membership_closed=closed)
    profiles.event(db, "TRAINING_RELEASED_NOT_HIRED", actor=actor.id, employee_id=card_id, **details)
    if card_id is not None:
        _event(db, "TRAINING_RELEASED", card_id, actor.id, **details)
    db.flush()
    return entry


def confirm_hire(db, entry, *, actor):
    """HIRE_FLOW_001 §4 (Registry and Selection part): the same card becomes Employee at the site with the
    planned role (area from the role in that company), and Selection records Hired. Clover follows apart."""
    if entry.status != S_TRAINEE:
        raise ValueError(_t("Only a Trainee with a card can be confirmed.", "Si può confermare solo un Trainee con scheda."))
    the_site = site(db, entry.restaurant_id)
    area_id = role_area(db, the_site.company_id, entry.planned_role_id)
    if area_id is None:
        raise ValueError(_t("The planned role has no area in this company: choose it in Roles & Areas.",
                            "Il ruolo previsto non ha un'area in questa azienda: sceglila in Ruoli e aree."))
    member = profiles.membership(db, f"employee:{entry.employee_id}", the_site.company_id, actor.id)
    profiles.assign_role(db, membership_id=member.id, role_id=entry.planned_role_id, area_id=area_id, actor=actor.id)
    # PR #50 rule 3 (Product Owner, 2026-12-17): at hire the planned role is the one synchronized to Clover
    # for this site, also when the person holds other roles here.
    if member.clover_role_id != entry.planned_role_id:
        profiles.event(db, "CLOVER_ROLE_CHOICE", actor.id, membership_id=member.id, employee_id=entry.employee_id,
                       company_id=the_site.company_id, before_role_id=member.clover_role_id,
                       role_id=entry.planned_role_id, source="confirm_hire")
        member.clover_role_id = entry.planned_role_id
    entry.status, entry.hired_at, entry.hired_by_id, entry.updated_at = S_EMPLOYEE, now(), actor.id, now()
    if entry.selection_id:
        from . import rfone_web_session as shared
        db.add(selection.WorkspaceDecision(position_candidate_id=entry.selection_id, decision=selection.D_HIRED,
            note="Confirm hire in Training", actor_account_id=actor.id, actor_name=shared.account_display_name(actor)))
    _event(db, "HIRE_FLOW_HIRED", entry.employee_id, actor.id, entry_id=entry.id, company_id=the_site.company_id,
           role_id=entry.planned_role_id)
    db.flush()


def clover_hire(db, entry, *, actor_id, writer_factory=None):
    """HIRE_FLOW_001 §4, as changed on 2026-12-03 and 2026-12-17: after the planned role is assigned in Registry,
    the same Clover employee of the site gets that one role (the planned role is the role chosen for Clover at
    the site), under the rules of clover_role_sync.decide. Other merchants untouched."""
    from . import clover_role_sync as sync
    if entry.status != S_EMPLOYEE:
        raise ValueError(_t("Confirm the hire first.", "Conferma prima l'assunzione."))
    if entry.clover_hire_state == DONE:
        return DONE
    the_site = site(db, entry.restaurant_id)
    links = sync.site_links(db, entry.employee_id, the_site.location_id) if the_site else []
    employee_id = entry.clover_employee_id or (links[0].external_employee_id if len(links) == 1 else None)
    if employee_id is None:
        _set(entry, "hire", BLOCKED, _t("No Clover employee for this site yet: complete Clover at entry first.",
                                        "Ancora nessun dipendente Clover per questa sede: completa prima Clover all'ingresso."))
        return BLOCKED
    try:
        writer = _writer_for(the_site, writer_factory)
    except clover.WriterNotAvailable as exc:
        _set(entry, "hire", BLOCKED, str(exc)); return BLOCKED
    return _sync(db, entry, "hire", writer, the_site, employee_id, actor_id)
