"""Create in Clover the person RF-One hires (REGISTRY_CLOVER_CREATE_001).

Pino's «Crea in Clover» engine (feature/registry-multisite, 2026-11-22), brought to main's Registry model:
company memberships and shared roles instead of site assignments. The rules are unchanged:

1. Preflight (no write, no network): the company has one restaurant with a Clover merchant, creation is enabled
   with that merchant's credentials, and the person has exactly one current Registry role in the company.
2. Role: only the Clover role with the same name as the Registry role, read from the merchant's own catalogue.
   None or more than one: nothing is sent and no other role is chosen. RF-One sends no system level or PIN and
   never creates or changes roles or permissions.
3. Claim: an attempt (event CLOVER_CREATE_REQUESTED) is committed before Clover is called. Only the oldest open
   attempt of a (person, restaurant) may send.
4. Create with the RF-One custom ID `RF1-<employee id>`, read back the role, save the Clover ID as the person's
   EmployeeCloverLink.
5. An uncertain answer keeps the attempt open: later requests only search by custom ID. Only finding the employee
   or a definite refusal closes it; no second creation while the first may exist.

Added here, because managers add people in Clover by hand today:
6. A person who may already be in that Clover (same or similar name, or same email, and not linked to somebody
   else in RF-One) is never created again: nothing is sent, and the message says to confirm the Clover employee
   in the Registry.

`create_for_account` is the automatic step of Confirm hire. A failure never undoes the hire.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import access_profiles as profiles
from . import employee_directory as directory
from . import models as m
from .technical.connectors.clover import employee_writer

REQUESTED, DONE, REFUSED, UNCERTAIN, RECOVERED, SUPERSEDED, BLOCKED = (
    "CLOVER_CREATE_REQUESTED", "CLOVER_CREATE_DONE", "CLOVER_CREATE_REFUSED", "CLOVER_CREATE_UNCERTAIN",
    "CLOVER_CREATE_RECOVERED", "CLOVER_CREATE_SUPERSEDED", "CLOVER_CREATE_BLOCKED")
TERMINAL = {DONE, REFUSED, RECOVERED, SUPERSEDED}
ACTIONS = {REQUESTED, DONE, REFUSED, UNCERTAIN, RECOVERED, SUPERSEDED, BLOCKED}
CUSTOM_ID_PREFIX = "RF1-"


def _l(en: str, it: str) -> str:
    """Local development UI is Italian, shared/release English (UI_DEVELOPMENT_LANGUAGE_001)."""
    return it if os.environ.get("RFONE_UI_LANGUAGE") == "it" else en


def custom_id(employee_id: int) -> str:
    return f"{CUSTOM_ID_PREFIX}{employee_id}"


@dataclass
class Plan:
    employee_id: int
    restaurant_id: int
    merchant_id: str | None = None
    location_id: int | None = None
    restaurant_role_id: int | None = None
    role_name: str | None = None
    missing: list[str] = field(default_factory=list)


@dataclass
class Outcome:
    level: str            # info | error
    message: str


def _account_ids(db, employee_id):
    return [i for i in db.scalars(select(m.RFOneAccount.id))
            if directory.context_person_id(db, "RFONE_ACCOUNT", i) == employee_id]


def _current_membership(condition):
    C = profiles.CompanyMembership
    return select(C).join(profiles.CompanyContext, profiles.CompanyContext.id == C.company_id).where(
        condition, C.valid_to.is_(None), profiles.CompanyContext.active.is_(True))


def company_restaurants(db, company_id):
    """The restaurants of a company (same legal entity)."""
    company = db.get(profiles.CompanyContext, company_id)
    if company is None or company.legal_entity_id is None:
        return []
    return list(db.scalars(select(m.Restaurant.id).where(m.Restaurant.legal_entity_id == company.legal_entity_id)))


def restaurants_for(db, condition):
    """{restaurant_id: [membership ids]} of the current company memberships."""
    out = {}
    for row in db.scalars(_current_membership(condition)):
        for restaurant_id in company_restaurants(db, row.company_id):
            out.setdefault(restaurant_id, []).append(row.id)
    return out


def site_clover_location(db, restaurant_id):
    """The restaurant's current Clover location, or None when there is not exactly one."""
    rows = list(db.scalars(select(m.Location).join(m.RestaurantLocation, m.RestaurantLocation.location_id == m.Location.id)
        .join(m.SourceSystem, m.SourceSystem.id == m.Location.source_system_id)
        .where(m.RestaurantLocation.restaurant_id == restaurant_id, m.RestaurantLocation.valid_to.is_(None),
               m.SourceSystem.code == "CLOVER", m.Location.source_location_id.is_not(None))))
    return rows[0] if len({r.id for r in rows}) == 1 else None


def clover_link(db, employee_id, location_id):
    return db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.employee_id == employee_id,
        m.EmployeeCloverLink.location_id == location_id, m.EmployeeCloverLink.state.in_(("PRESENT", "UNVERIFIED"))))


def current_roles(db, membership_ids):
    A = profiles.RoleProfileAssignment
    return [tuple(r) for r in db.execute(select(A.role_id, m.RestaurantRole.name).join(
        m.RestaurantRole, m.RestaurantRole.id == A.role_id).where(A.membership_id.in_(membership_ids),
        A.valid_to.is_(None), m.RestaurantRole.active.is_not(False)))]


def preflight(db, employee_id, restaurant_id, membership_ids, *, writer_available=employee_writer.availability) -> Plan:
    """Everything that can be checked without writing and without calling Clover."""
    plan = Plan(employee_id=employee_id, restaurant_id=restaurant_id)
    location = site_clover_location(db, restaurant_id)
    if location is None:
        plan.missing.append(_l("This restaurant has no Clover connection (no Clover merchant is configured for it).",
                               "La sede non ha un collegamento Clover (nessun merchant Clover configurato)."))
    else:
        plan.merchant_id, plan.location_id = location.source_location_id, location.id
        reason = writer_available(plan.merchant_id)
        if reason:
            plan.missing.append(reason)
    roles = current_roles(db, membership_ids)
    if not roles:
        plan.missing.append(_l("The person has no current Registry role at this restaurant.",
                               "La persona non ha un ruolo Registry in questa sede."))
    elif len({r[0] for r in roles}) > 1:
        plan.missing.append(_l("The person has more than one current Registry role at this restaurant.",
                               "La persona ha più di un ruolo Registry in questa sede."))
    else:
        plan.restaurant_role_id, plan.role_name = roles[0]
    return plan


# --- attempts (append-only events on the card) ---------------------------------------------------------------
def _events(db, employee_id, restaurant_id):
    rows = db.scalars(select(m.EmployeeDirectoryEvent).where(
        m.EmployeeDirectoryEvent.employee_id == employee_id,
        m.EmployeeDirectoryEvent.action.in_(ACTIONS)).order_by(m.EmployeeDirectoryEvent.id))
    return [e for e in rows if (e.details or {}).get("restaurant_id") == restaurant_id]


def open_attempts(db, employee_id, restaurant_id):
    events = _events(db, employee_id, restaurant_id)
    closed = {(e.details or {}).get("attempt_id") for e in events if e.action in TERMINAL}
    return [e for e in events if e.action == REQUESTED and e.id not in closed]


def status(db, employee_id, restaurant_id):
    """What the card shows for this restaurant: the last outcome and the open attempt, if any."""
    events = _events(db, employee_id, restaurant_id)
    opened = open_attempts(db, employee_id, restaurant_id)
    last = next((e for e in reversed(events) if e.action not in (REQUESTED, SUPERSEDED)), None)
    return {"open": opened[0] if opened else None, "last": last}


def _event(db, action, plan, *, account_id, **details):
    event = m.EmployeeDirectoryEvent(employee_id=plan.employee_id, account_id=account_id, action=action,
                                     details={"restaurant_id": plan.restaurant_id, "merchant_id": plan.merchant_id,
                                              **details})
    db.add(event)
    db.flush()
    return event


def _save(db, plan, clover_employee_id, *, account_id, attempt_id, action, raw=None, extra=None):
    """Save the Clover ID as this person's link. A row the Clover reader already saw is confirmed, never duplicated."""
    link = db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.merchant_id == plan.merchant_id,
        m.EmployeeCloverLink.external_employee_id == clover_employee_id))
    if link is None:
        snapshot = directory.safe_snapshot({"id": clover_employee_id, "customId": custom_id(plan.employee_id), **(raw or {})})
        link = m.EmployeeCloverLink(employee_id=plan.employee_id, location_id=plan.location_id,
            merchant_id=plan.merchant_id, external_employee_id=clover_employee_id, state="PRESENT", snapshot=snapshot)
        db.add(link)
        db.flush()
        directory._event(db, "LINK", employee_id=plan.employee_id, link=link, account_id=account_id,
                         details={"create_new": False, "created_in_clover": True})
    elif link.employee_id is None:
        directory.attach_link(db, link_id=link.id, employee_id=plan.employee_id, account_id=account_id)
    elif link.employee_id != plan.employee_id:
        raise ValueError("this Clover employee is already linked to another person in RF-One.")
    _event(db, action, plan, account_id=account_id, attempt_id=attempt_id, pos_id=clover_employee_id, **(extra or {}))


def same_person_in_clover(db, plan, name, email, staff):
    """Clover employees that may already be this person, except those RF-One linked to somebody else."""
    others = set(db.scalars(select(m.EmployeeCloverLink.external_employee_id).where(
        m.EmployeeCloverLink.merchant_id == plan.merchant_id, m.EmployeeCloverLink.employee_id.is_not(None),
        m.EmployeeCloverLink.employee_id != plan.employee_id)))
    wanted, wanted_email = directory._normalized(name), (email or "").strip().casefold()
    words, out = set(wanted.split()), []
    for person in staff:
        if person["id"] in others:
            continue
        other = directory._normalized(person.get("name"))
        other_words = set(other.split())
        similar = bool(other) and (other_words <= words or words <= other_words or max(
            SequenceMatcher(None, wanted, other).ratio(),
            SequenceMatcher(None, " ".join(sorted(words)), " ".join(sorted(other_words))).ratio()) >= 0.80)
        if similar or (wanted_email and (person.get("email") or "").strip().casefold() == wanted_email):
            out.append(person)
    return out


def _record_uncertain(SessionFactory, plan, attempt_id, account_id, **details):
    with SessionFactory() as db:
        _event(db, UNCERTAIN, plan, account_id=account_id, attempt_id=attempt_id, **details)
        db.commit()


def _recover(SessionFactory, plan, attempt_id, writer, account_id) -> Outcome:
    """The only way an open attempt ends: its employee is found in Clover by the RF-One custom ID."""
    found = writer.find_by_custom_id(custom_id(plan.employee_id))
    if not found.ok:
        _record_uncertain(SessionFactory, plan, attempt_id, account_id, reason=f"Clover could not be searched: {found.error}")
        return Outcome("error", _l("The previous request to Clover is still uncertain and Clover could not be searched "
                                   "now. No new employee was sent; try again later.",
                                   "La richiesta precedente a Clover ha ancora un esito incerto e ora Clover non si può "
                                   "consultare. Non è stato inviato nessun nuovo dipendente: riprova più tardi."))
    if len(found.employee_ids) > 1:
        _record_uncertain(SessionFactory, plan, attempt_id, account_id,
                          reason="more than one Clover employee carries the RF-One custom ID", found=found.employee_ids)
        return Outcome("error", _l(f"Clover has {len(found.employee_ids)} employees with the RF-One custom ID "
                                   f"{custom_id(plan.employee_id)} ({', '.join(found.employee_ids)}). Nothing was saved: "
                                   "check them in Clover and confirm the right one in the Registry.",
                                   f"In Clover ci sono {len(found.employee_ids)} dipendenti con il custom ID RF-One "
                                   f"{custom_id(plan.employee_id)} ({', '.join(found.employee_ids)}). Non è stato salvato "
                                   "nulla: verificali in Clover e inserisci a mano il POS ID giusto."))
    if not found.employee_ids:
        return Outcome("error", _l("The previous request to Clover has an uncertain outcome and Clover does not show the "
                                   "employee yet. No second employee is sent while the first one may exist: check again "
                                   "later. If the person is in Clover with another custom ID, confirm that Clover employee in the Registry.",
                                   "La richiesta precedente a Clover ha un esito incerto e Clover non mostra ancora il "
                                   "dipendente. Nessun secondo inserimento finché il primo può esistere: ricontrolla più "
                                   "tardi. Se la persona è in Clover con un altro custom ID, inserisci il POS ID a mano."))
    clover_id = found.employee_ids[0]
    with SessionFactory() as db:
        try:
            _save(db, plan, clover_id, account_id=account_id, attempt_id=attempt_id, action=RECOVERED)
            db.commit()
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            _record_uncertain(SessionFactory, plan, attempt_id, account_id, reason=f"found {clover_id} but not saved: {exc}")
            return Outcome("error", _l(f"Clover employee {clover_id} was found but not saved: {exc}",
                                       f"Il dipendente Clover {clover_id} è stato trovato ma non salvato: {exc}"))
    return Outcome("info", _l(f"Link recovered: the Clover employee created earlier ({clover_id}) is now linked to "
                              "this person.",
                              f"Collegamento recuperato: il dipendente Clover creato prima ({clover_id}) è ora il POS ID "
                              "di questa sede."))


def create_in_clover(SessionFactory, *, employee_id, restaurant_id, account_id,
                     writer_factory=employee_writer.get_writer,
                     writer_available=employee_writer.availability) -> Outcome:
    not_sent = _l("Not sent to Clover: ", "Non inviato a Clover: ")
    with SessionFactory() as db:
        person = db.get(m.Employee, employee_id)
        if person is None:
            return Outcome("error", _l("Person not found.", "Persona non trovata."))
        condition = profiles.membership_target_condition(db, employee_id)
        memberships = restaurants_for(db, condition).get(restaurant_id)
        if not memberships:
            return Outcome("error", _l("The person is not assigned to this restaurant.",
                                       "La persona non è assegnata a questa sede."))
        plan = preflight(db, employee_id, restaurant_id, memberships, writer_available=writer_available)
        link = clover_link(db, employee_id, plan.location_id) if plan.location_id else None
        if link is not None:
            return Outcome("info", _l("Already in Clover at this restaurant: nothing was sent.",
                                      "Già in Clover in questa sede: non è stato inviato nulla."))
        name, email = (person.display_name or "").strip(), person.email
        if not name:
            plan.missing.append(_l("The person has no name to send to Clover.", "La persona non ha un nome da inviare a Clover."))
        opened = open_attempts(db, employee_id, restaurant_id)
    if plan.merchant_id is None or (plan.missing and not opened):
        return Outcome("error", not_sent + " ".join(plan.missing))
    try:
        writer = writer_factory(plan.merchant_id)
    except employee_writer.WriterNotAvailable as exc:
        return Outcome("error", not_sent + str(exc))
    if opened:                                    # recover first, never a second creation while uncertain
        return _recover(SessionFactory, plan, opened[0].id, writer, account_id)

    # The API needs a role ID: only the role with the same name as the Registry role, in this merchant.
    lookup = writer.find_roles_by_name(plan.role_name)
    reason = None
    if not lookup.ok:
        reason = _l(f"Clover could not be read to find the role «{plan.role_name}» ({lookup.error}).",
                    f"Non è stato possibile leggere Clover per trovare il ruolo «{plan.role_name}» ({lookup.error}).")
    elif not lookup.role_ids:
        reason = _l(f"No Clover role named «{plan.role_name}» exists in this merchant.",
                    f"Nel Clover di questa sede non esiste un ruolo chiamato «{plan.role_name}».")
    elif len(lookup.role_ids) > 1:
        reason = _l(f"This merchant has {len(lookup.role_ids)} Clover roles named «{plan.role_name}» "
                    f"({', '.join(lookup.role_ids)}): the role cannot be identified uniquely.",
                    f"Nel Clover di questa sede ci sono {len(lookup.role_ids)} ruoli chiamati «{plan.role_name}» "
                    f"({', '.join(lookup.role_ids)}): il ruolo non è identificabile in modo univoco.")
    if not reason:                                # the person may have been added in Clover by hand
        staff = writer.staff()
        if not staff.ok:
            reason = _l(f"Clover could not be read to check whether the person is already there ({staff.error}).",
                        f"Non è stato possibile leggere Clover per verificare se la persona c'è già ({staff.error}).")
        else:
            with SessionFactory() as db:
                same = same_person_in_clover(db, plan, name, email, staff.people)
            if same:
                names = ", ".join(str(p.get("name") or p["id"]) for p in same)
                reason = _l(f"Clover already has somebody who may be this person ({names}). Confirm that Clover employee "
                            "in the Registry instead.",
                            f"In Clover c'è già qualcuno che può essere questa persona ({names}). Conferma quel "
                            "dipendente Clover nel Registry.")
    if reason:
        with SessionFactory() as db:
            _event(db, BLOCKED, plan, account_id=account_id, reason=reason)
            db.commit()
        return Outcome("error", not_sent + reason)
    role_id = lookup.role_ids[0]

    with SessionFactory() as db:                  # claim, committed before Clover is called
        attempt = _event(db, REQUESTED, plan, account_id=account_id, custom_id=custom_id(employee_id),
                         clover_role_id=role_id, role_name=plan.role_name, restaurant_role_id=plan.restaurant_role_id)
        db.commit()
        attempt_id = attempt.id
    with SessionFactory() as db:
        first = open_attempts(db, employee_id, restaurant_id)
        if first and first[0].id != attempt_id:
            _event(db, SUPERSEDED, plan, account_id=account_id, attempt_id=attempt_id, by=first[0].id)
            db.commit()
            return Outcome("error", _l("Another «Crea in Clover» request for this restaurant is already in progress: nothing "
                                       "more was sent.",
                                       "Un’altra richiesta «Crea in Clover» per questa sede è già in corso: non è stato "
                                       "inviato altro."))

    result = writer.create_employee(name=name, custom_id=custom_id(employee_id), role_id=role_id)
    if result.outcome == "REFUSED":
        with SessionFactory() as db:
            _event(db, REFUSED, plan, account_id=account_id, attempt_id=attempt_id, status_code=result.status_code,
                   reason=result.message)
            db.commit()
        return Outcome("error", _l(f"Clover refused the creation (HTTP {result.status_code}): {result.message}. No "
                                   "employee was created.",
                                   f"Clover ha rifiutato la creazione (HTTP {result.status_code}): {result.message}. "
                                   "Nessun dipendente creato."))
    if result.outcome != "CREATED":
        _record_uncertain(SessionFactory, plan, attempt_id, account_id, reason=result.message)
        return Outcome("error", _l(f"Clover's answer is uncertain ({result.message}). RF-One will look for the employee "
                                   "by its RF-One custom ID; no new creation is sent until it is found.",
                                   f"La risposta di Clover è incerta ({result.message}). RF-One cercherà il dipendente con "
                                   "il suo custom ID RF-One; nessun nuovo inserimento finché non viene trovato."))
    roles = writer.employee_role_ids(result.employee_id)
    role_confirmed = roles is not None and role_id in roles
    with SessionFactory() as db:
        try:
            _save(db, plan, result.employee_id, account_id=account_id, attempt_id=attempt_id, action=DONE,
                  raw={"name": name, "roles": {"elements": [{"id": role_id, "name": plan.role_name}]}},
                  extra={"role_confirmed": role_confirmed, "clover_role_id": role_id, "role_name": plan.role_name})
            db.commit()
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            _record_uncertain(SessionFactory, plan, attempt_id, account_id, clover_employee_id=result.employee_id,
                              reason=f"created {result.employee_id} in Clover but not saved: {exc}")
            return Outcome("error", _l(f"Clover created the employee {result.employee_id}, but RF-One could not save it: {exc}",
                                       f"Clover ha creato il dipendente {result.employee_id}, ma RF-One non ha potuto "
                                       f"salvarlo: {exc}"))
    suffix = "" if role_confirmed else _l(" Clover did not confirm the role on read-back: check it in Clover.",
                                          " Clover non ha confermato il ruolo alla rilettura: verificalo in Clover.")
    return Outcome("info", _l(f"Created in Clover with the role «{plan.role_name}»: the manager sets "
                              f"the PIN in Clover.{suffix}",
                              f"Creato in Clover con il ruolo «{plan.role_name}»: il manager imposta "
                              f"il PIN in Clover.{suffix}"))


# --- automatic step of Confirm hire -------------------------------------------------------------------------
def ensure_employee(db, account_id, *, actor_id):
    """The Employee record of a hired RF-One account, created and linked once (the account row is the lock)."""
    account = db.scalar(select(m.RFOneAccount).where(m.RFOneAccount.id == account_id).with_for_update())
    if account is None:
        raise ValueError("Account not found.")
    employee_id = directory.context_person_id(db, "RFONE_ACCOUNT", account_id)
    if employee_id is None:
        employee = directory.create_person(db, display_name=account.display_name, email=account.email,
                                           account_id=actor_id)
        employee_id = employee.id
        directory.link_context(db, employee_id=employee_id, kind="RFONE_ACCOUNT", target_id=account_id,
                               account_id=actor_id)
    for row in db.scalars(select(profiles.CompanyMembership).where(profiles.CompanyMembership.account_id == account_id,
                                                                   profiles.CompanyMembership.valid_to.is_(None))):
        profiles.membership(db, f"employee:{employee_id}", row.company_id, actor_id)
    return employee_id


def create_for_account(SessionFactory, *, account_id, actor_id, writer_factory=employee_writer.get_writer,
                       writer_available=employee_writer.availability) -> list[Outcome]:
    """For every restaurant of the hired person. Nothing is written when creation is off or nothing can be sent."""
    with SessionFactory() as db:
        employee_id = directory.context_person_id(db, "RFONE_ACCOUNT", account_id)
        condition = (profiles.CompanyMembership.account_id == account_id if employee_id is None
                     else profiles.membership_target_condition(db, employee_id))
        sites = restaurants_for(db, condition)
        if not sites:
            return [Outcome("error", "Not sent to Clover: the person has no company with a restaurant in the Registry.")]
        plans = {r: preflight(db, employee_id, r, ids, writer_available=writer_available) for r, ids in sites.items()}
        names = {r: db.get(m.Restaurant, r).name for r in sites}
    ready = [r for r, plan in plans.items() if not plan.missing]
    out = [Outcome("error", f"{names[r]}: not sent to Clover. " + " ".join(plans[r].missing))
           for r in sorted(sites) if r not in ready]
    if ready:
        with SessionFactory() as db:
            employee_id = ensure_employee(db, account_id, actor_id=actor_id)
            db.commit()
        for r in sorted(ready):
            o = create_in_clover(SessionFactory, employee_id=employee_id, restaurant_id=r, account_id=actor_id,
                                 writer_factory=writer_factory, writer_available=writer_available)
            out.append(Outcome(o.level, f"{names[r]}: {o.message}"))
    return out
