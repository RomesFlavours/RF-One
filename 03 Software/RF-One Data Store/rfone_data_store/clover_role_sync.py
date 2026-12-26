"""Registry -> Clover roles, one site at a time (HIRE_FLOW_001, Product Owner 2026-12-03).

Registry is the official source of roles. For one site (one Clover merchant):

1. Role names: every active role of the Registry catalog exists on Clover with the same name. A Clover role
   that exists with a different name is renamed (the pairs in ROLE_ALIASES, from the 2026-12-03 diagnosis);
   a missing one is created (Clover tier EMPLOYEE). Clover roles outside the catalog (Admin, Employee, ...) are
   left as they are. "Trainee", used while a person is in Training, is aligned the same way. A Registry role
   in ROLE_MAP uses the existing Clover role named there (General Manager -> Admin) and is never created.
2. People (per person and per site, Product Owner 2026-12-03): for a card linked with certainty to one Clover
   employee at the site, when Registry has one or more roles there, the Clover-managed operational assignments become that list
   (plus Trainee while the card is a Trainee there); the explicit Registry role is projected on the same Clover employee ID. When Registry has no role
   there (no assignment, or no presence at the site) nothing is written: the person is reported as
   "Role missing in Registry". An explicit Registry correction to Trainee overrides an existing operational role.
3. "Link to verify" only when the identity is uncertain, and nothing is created: a card with more than one
   Clover employee at the site, a Clover employee linked to no card, a linked Clover employee that Clover does
   not find at the site (HTTP 404: "Clover employee not found at this site"; the person is skipped, the others
   go on). A rate limit or a network error is not a 404: the person is reported as failed, to try again.

`plan` reads only; `apply` writes. No other merchant is ever read or written for the site.

ONE ROLE PER CLOVER EMPLOYEE (production test C1, 2026-12-17). Clover keeps one role per employee: an update
with several role IDs answers 200 and keeps only the FIRST ID sent, silently dropping the others (verified on
merchant WP3NHX517C0M1 with the test employee RF1-TEST-PR50 only; every real WP/MD employee has one role).
Clover's documentation offers no per-employee endpoint to add or remove a single role (only the employee
update, or `employeesRef` on a role, which rewrites the role for the whole staff and is not used). So RF-One
sends exactly one role, chosen by the four rules approved by the Product Owner on 2026-12-17 (`decide`):
1. An explicitly assigned/selected Registry role determines the Clover role. Native or custom Clover roles
   do not override it. No role is written when the Registry role is absent or the choice is ambiguous.
2. Registry may hold several roles per person and site; with more than one, the role synchronized is the
   one chosen in Registry for that site (`CompanyMembership.clover_role_id`); RF-One never picks one
   (CHOOSE_ROLE until a choice is made).
3. In Training a new Clover employee gets Trainee; a Clover employee that already has an operational role
   keeps it during Training (KEPT) unless Registry explicitly corrects it to Trainee; at hire the planned role is synchronized under the other rules.
4. The generic Clover role Employee is not protected: the Registry role replaces it.
When no role is written the name is still updated, sent with the employee's one current role.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, select, update
from sqlalchemy.exc import IntegrityError

from . import models as m
from . import access_profiles as profiles, registry_trainee
from . import employee_directory as directory
from .technical.connectors.clover import employee_writer as clover
from .technical.connectors.clover.employee_writer import same_name_key

TRAINEE = "Trainee"
# Clover roles that already exist with another name (2026-12-03 read of both merchants).
ROLE_ALIASES = {"Cook": ("Line Cook",), "Dishwasher": ("Dishwashers",), "Team Leader": ("Team Leade",),
                "Server Assistant": ("Server Help",),
                # Mount Dora's Clover spells it "Tainee" (Shelbi, 14 Dec 2026: "Trainee" everywhere).
                TRAINEE: ("Tainee",)}
# Registry roles carried by an existing Clover role of another name, never created or renamed on Clover
# (Product Owner 2026-12-03): the role with that name in the merchant of the site is used.
ROLE_MAP = {"General Manager": "Admin"}
# Native Clover tiers are not used as a second source of operational role assignments.
PROTECTED_CLOVER_ROLES = {"Admin", "Manager", "Owner"}
NEW_ROLE_TIER = "EMPLOYEE"          # least privilege; the tier of a role is changed only on Clover
INACTIVE_LINK_STATES = ("CORRECTED", "MISSING_REVIEW")
KEPT = "KEPT"                         # a rule keeps the current Clover role (protected, Clover-only, Training)
CHOOSE_ROLE = "CHOOSE_ROLE"           # several Registry roles at the site and no role chosen for Clover
EMPLOYEE_ROLE = "Employee"            # Clover's generic role: not protected (rule 4)


def _t(en, it):
    import os
    return it if os.environ.get("RFONE_UI_LANGUAGE") == "it" else en


class RolesNotAligned(ValueError):
    pass


@dataclass
class RoleAction:
    kind: str                         # OK | RENAME | CREATE | AMBIGUOUS
    name: str                         # the Registry name
    role_id: str | None = None
    clover_name: str | None = None    # the current Clover name (RENAME)
    system_role: str | None = None    # the Clover tier read from Clover, sent back unchanged on a rename


@dataclass
class SiteReport:
    site: str
    merchant: str
    roles: list[RoleAction] = field(default_factory=list)
    people: list[dict] = field(default_factory=list)      # card, name, clover_id, before, after, state
    to_verify: list[dict] = field(default_factory=list)   # name, reason
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def catalog_names(db):
    return [r.name for r in db.scalars(select(m.RestaurantRole).where(m.RestaurantRole.active.is_not(False))
                                       .order_by(m.RestaurantRole.name))]


def plan_roles(clover_roles, names):
    """What aligning `names` on this merchant needs, from its role list. Reads nothing itself."""
    catalog_keys = {same_name_key(n) for n in names}
    actions = []
    for name in names:
        if name in ROLE_MAP:
            target = [r for r in clover_roles if same_name_key(r["name"]) == same_name_key(ROLE_MAP[name])]
            actions.append(RoleAction("MAPPED", name, target[0]["id"], target[0]["name"]) if len(target) == 1
                           else RoleAction("AMBIGUOUS", name, None, ROLE_MAP[name]))
            continue
        same = [r for r in clover_roles if same_name_key(r["name"]) == same_name_key(name)]
        if len(same) == 1:
            actions.append(RoleAction("OK", name, same[0]["id"], same[0]["name"]))
            continue
        if len(same) > 1:
            actions.append(RoleAction("AMBIGUOUS", name)); continue
        aliases = [r for r in clover_roles if same_name_key(r["name"]) in {same_name_key(a) for a in ROLE_ALIASES.get(name, ())}
                   and same_name_key(r["name"]) not in catalog_keys]
        if len(aliases) == 1:
            actions.append(RoleAction("RENAME", name, aliases[0]["id"], aliases[0]["name"], aliases[0].get("systemRole")))
        elif len(aliases) > 1:
            actions.append(RoleAction("AMBIGUOUS", name))
        else:
            actions.append(RoleAction("CREATE", name))
    return actions


def align_roles(writer, names):
    """Rename or create what is missing; returns {Registry name: Clover role id}. Raises RolesNotAligned."""
    roles = writer.list_roles()
    if roles is None:
        raise RolesNotAligned("Clover roles could not be read.")
    ids = {}
    for action in plan_roles(roles, names):
        if action.kind == "AMBIGUOUS":
            if action.name in ROLE_MAP:
                raise RolesNotAligned(f"«{action.name}» uses the Clover role «{ROLE_MAP[action.name]}», which is missing or not unique on Clover.")
            raise RolesNotAligned(f"Clover has more than one role that could be «{action.name}»: fix it on Clover.")
        if action.kind == "RENAME":
            if not action.system_role:
                raise RolesNotAligned(f"Clover did not return the tier of «{action.clover_name}»; nothing was renamed.")
            result = writer.rename_role(action.role_id, action.name, action.system_role)
            if result.outcome == "REFUSED":
                raise RolesNotAligned(f"Clover refused to rename «{action.clover_name}» to «{action.name}»: {result.message}")
        elif action.kind == "CREATE":
            result = writer.create_role(action.name, NEW_ROLE_TIER)
            if result.outcome == "REFUSED":
                raise RolesNotAligned(f"Clover refused to create the role «{action.name}»: {result.message}")
        if action.kind not in ("OK", "MAPPED"):
            # Read back (also after an uncertain answer): the role must now exist once with the Registry name.
            found = [r for r in (writer.list_roles() or []) if same_name_key(r["name"]) == same_name_key(action.name)]
            if len(found) != 1:
                raise RolesNotAligned(f"Clover did not confirm the role «{action.name}». Try again.")
            ids[action.name] = found[0]["id"]
        else:
            ids[action.name] = action.role_id
    return ids


def site_links(db, card_id, location_id):
    return list(db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.employee_id == card_id,
        m.EmployeeCloverLink.location_id == location_id, m.EmployeeCloverLink.state.not_in(INACTIVE_LINK_STATES))
        .order_by(m.EmployeeCloverLink.id)))


def registry_roles(db, card_id, company_id):
    """The roles assigned in Registry to the card at the site (open assignments of its company membership)."""
    return sorted({name for name, in db.execute(select(m.RestaurantRole.name)
        .join(profiles.RoleProfileAssignment, profiles.RoleProfileAssignment.role_id == m.RestaurantRole.id)
        .join(profiles.CompanyMembership, profiles.CompanyMembership.id == profiles.RoleProfileAssignment.membership_id)
        .where(profiles.CompanyMembership.employee_id == card_id, profiles.CompanyMembership.company_id == company_id,
               profiles.CompanyMembership.valid_to.is_(None), profiles.RoleProfileAssignment.valid_to.is_(None)))})


def is_trainee(db, card_id, site):
    from .hire_flow import HireFlowEntry, S_TRAINEE
    return db.scalar(select(HireFlowEntry.id).where(HireFlowEntry.employee_id == card_id,
        HireFlowEntry.restaurant_id == site.restaurant_id, HireFlowEntry.status == S_TRAINEE).limit(1)) is not None


def desired_roles(db, card_id, site):
    """Registry roles at the site, plus Trainee while in Training (used for a new Clover employee)."""
    names = registry_roles(db, card_id, site.company_id)
    return names + [TRAINEE] if is_trainee(db, card_id, site) else names


def _managed_keys(db, registry):
    """Name keys of the roles Registry manages on Clover: its catalog, the person's roles, Trainee and the
    known aliases. ROLE_MAP targets (Admin) are not managed: they are protected."""
    managed = set(catalog_names(db)) | set(registry) | {TRAINEE}
    keys = {same_name_key(n) for n in managed if n not in ROLE_MAP}
    return keys | {same_name_key(a) for n in managed for a in ROLE_ALIASES.get(n, ())}


def clover_role_choice(db, card_id, company_id):
    """The role chosen in Registry for Clover at this company (= site), as a role name, or None."""
    return db.scalar(select(m.RestaurantRole.name)
        .join(profiles.CompanyMembership, profiles.CompanyMembership.clover_role_id == m.RestaurantRole.id)
        .where(profiles.CompanyMembership.employee_id == card_id, profiles.CompanyMembership.company_id == company_id,
               profiles.CompanyMembership.valid_to.is_(None)))


@dataclass
class Decision:
    """The one Clover role of a person at a site (rules of 2026-12-17). `role` is a Registry role name
    (ROLE_MAP applies) or None when no role is written; `state` is then KEPT, CHOOSE_ROLE or MISSING_ROLE."""
    role: str | None
    state: str | None
    rule: str                              # MISSING | PROTECTED | CLOVER_ONLY | TRAINING | TRAINEE | SINGLE | CHOSEN | CHOOSE
    kept: list = field(default_factory=list)
    registry: list = field(default_factory=list)


def decide(db, card_id, site, current_roles, registry, trainee):
    """Which single role goes to Clover for this person at this site. Reads RF-One only, never Clover."""
    if not registry and not trainee:
        return Decision(None, "MISSING_ROLE", "MISSING", registry=registry)            # nothing is written
    # Registry is authoritative; Clover's current native or custom role does not
    # silently override an explicitly selected operational role in Registry.
    key = lambda r: same_name_key(r["name"])
    managed = _managed_keys(db, registry)
    if trainee:                                                                      # rule 3
        operational = [r for r in current_roles if key(r) in managed and key(r) != same_name_key(TRAINEE)]
        if operational and not registry_trainee.correction(db, card_id, site):
            return Decision(None, KEPT, "TRAINING", operational, registry)
        return Decision(TRAINEE, None, "TRAINEE", registry=registry)
    if len(registry) == 1:
        return Decision(registry[0], None, "SINGLE", registry=registry)
    chosen = clover_role_choice(db, card_id, site.company_id)                        # rule 2
    if chosen in registry:
        return Decision(chosen, None, "CHOSEN", registry=registry)
    return Decision(None, CHOOSE_ROLE, "CHOOSE", registry=registry)


def _kept_reason(decision):
    kept = ", ".join(sorted(r["name"] for r in decision.kept))
    roles = ", ".join(decision.registry)
    return {
        "PROTECTED": _t(f"Protected Clover role {kept} kept: Registry roles are not sent to Clover for this employee.",
                        f"Ruolo Clover protetto {kept} conservato: i ruoli di Registry non vengono inviati a Clover per questo dipendente."),
        "CLOVER_ONLY": _t(f"Clover-only role {kept} kept: it is not managed by Registry.",
                          f"Ruolo esclusivo Clover {kept} conservato: non è gestito da Registry."),
        "TRAINING": _t(f"In Training: the operational role {kept} stays on Clover until the hire is confirmed.",
                       f"In Training: il ruolo operativo {kept} resta su Clover fino alla conferma dell'assunzione."),
        "CHOOSE": _t(f"More than one role in Registry at this site ({roles}): choose in Registry which one goes to Clover.",
                     f"Più ruoli in Registry in questa sede ({roles}): scegli in Registry quale va su Clover."),
    }[decision.rule]


def _role_delta(before_roles, after_roles, protected_roles):
    """Actual (or explicitly previewed) changes by role ID, not by display name."""
    before = {r["id"]: r["name"] for r in before_roles}
    after = {r["id"]: r["name"] for r in after_roles}
    return dict(added=sorted(after[i] for i in after.keys() - before.keys()),
                removed=sorted(before[i] for i in before.keys() - after.keys()),
                preserved=sorted(after[r["id"]] for r in protected_roles if r["id"] in after))


def _missing(name, employee_id, before):
    return "MISSING_ROLE", dict(name=name, clover_id=employee_id, before=before, after=before, removed=[], added=[], preserved=before,
                                reason=_t("Role missing in Registry", "Ruolo mancante in Registry"))


NOT_FOUND_AT_SITE = ("Clover employee not found at this site", "Scheda Clover non trovata in questa sede")


def _read_employee(writer, employee_id, name):
    """(view, None) or (None, (state, detail)): a 404 is a link to verify (nothing is written), a rate limit or a
    network error is a failure to try again, kept distinct in the reason shown."""
    if hasattr(writer, "read_employee"):
        read = writer.read_employee(employee_id)
    else:                                                   # a writer without classified reads
        read = clover.EmployeeRead(writer.get_employee(employee_id), clover.READ_UNAVAILABLE)
    if read.view is not None and read.view.employee_id == employee_id:
        return read.view, None
    if read.view is not None or read.problem == clover.READ_ID_MISMATCH:
        return None, ("VERIFY", dict(name=name, clover_id=employee_id,
            reason=_t("Clover returned a different employee ID; no link was changed.",
                      "Clover ha restituito un ID dipendente diverso; nessun collegamento modificato.")))
    if read.problem == clover.READ_NOT_FOUND:
        return None, ("VERIFY", dict(name=name, clover_id=employee_id, reason=_t(*NOT_FOUND_AT_SITE)))
    if read.problem == clover.READ_RATE_LIMITED:
        reason = _t("Clover rate limit reached: try again in a minute", "Limite di richieste Clover raggiunto: riprova tra un minuto")
    elif read.problem == clover.READ_NETWORK:
        reason = _t("Clover not reachable (network error): try again", "Clover non raggiungibile (errore di rete): riprova")
    else:
        code = f" (HTTP {read.status_code})" if read.status_code else ""
        reason = _t(f"Clover could not be read{code}", f"Clover non risponde{code}")
    return None, ("FAILED", dict(name=name, clover_id=employee_id, reason=reason))


def sync_person(db, card_id, site, writer, *, employee_id=None, sync_name=False, actor_id=None):
    """The one Clover role of a card at one site, by the rules in `decide`, on the same Clover employee ID.
    Returns (state, detail dict). state: DONE | UNCHANGED | KEPT | CHOOSE_ROLE | MISSING_ROLE | VERIFY |
    NOT_ON_CLOVER | REFUSED | FAILED | PARTIAL | UNKNOWN. `detail["rule"]` names the rule applied."""
    card = db.get(m.Employee, card_id)
    name = card.display_name if card else str(card_id)
    links = site_links(db, card_id, site.location_id)
    if any(link.merchant_id != site.merchant_id for link in links) or len(links) > 1:
        return "VERIFY", dict(name=name, reason="Ambiguous or wrong-merchant Clover link.")
    if employee_id is not None and (not links or links[0].external_employee_id != employee_id):
        return "VERIFY", dict(name=name, clover_id=employee_id, reason="Employee ID is not linked to this card at this merchant.")
    if employee_id is None:
        if len(links) > 1:
            return "VERIFY", dict(name=name, reason=_t("more than one Clover employee at this site", "più di un dipendente Clover in questa sede"))
        if not links:
            return "NOT_ON_CLOVER", dict(name=name)
        employee_id = links[0].external_employee_id
    registry = registry_roles(db, card_id, site.company_id)
    trainee = is_trainee(db, card_id, site)
    if trainee and not registry_trainee.matches(db, card_id, site, links, employee_id):
        return "VERIFY", dict(name=name, reason="Verify the original Trainee link at this site.")
    view, problem = _read_employee(writer, employee_id, name)
    if view is None:
        return problem
    before = sorted(r["name"] for r in view.roles)
    decision = decide(db, card_id, site, view.roles, registry, trainee)
    if decision.state == "MISSING_ROLE":
        return _missing(name, employee_id, before)          # nothing is written
    target_name = name if sync_name else view.name
    if decision.role is None:
        return _keep_role(db, card_id, site, writer, employee_id, name, view, target_name, before, decision, actor_id)
    try:
        ids = align_roles(writer, [decision.role])
    except RolesNotAligned as exc:
        return "FAILED", dict(name=name, clover_id=employee_id, reason=str(exc), rule=decision.rule)
    target = [ids[decision.role]]
    requested = [ROLE_MAP.get(decision.role, decision.role)]
    if sorted(r["id"] for r in view.roles) == target and view.name == target_name:
        return "UNCHANGED", dict(name=name, clover_id=employee_id, before=before, after=before, rule=decision.rule,
                                 **_role_delta(view.roles, view.roles, []))
    result = writer.set_roles(employee_id, target, name=target_name)
    if result.outcome == "ID_MISMATCH" or (result.employee_id is not None and result.employee_id != employee_id):
        return "VERIFY", dict(name=name, clover_id=employee_id, reason="Clover update returned a different employee ID; no link changed.")
    if result.outcome == "REFUSED":
        return "REFUSED", dict(name=name, clover_id=employee_id, before=before, rule=decision.rule,
                               reason=_t("Clover refused the roles", "Clover ha rifiutato i ruoli") + (f": {result.message}" if result.message else ""))
    after_view, read_problem = _read_employee(writer, employee_id, name)
    if read_problem is not None and read_problem[0] == "VERIFY":
        return read_problem
    if after_view is None:
        return "UNKNOWN", dict(name=name, clover_id=employee_id, before=before, requested=requested, rule=decision.rule,
                               reason=_t("Outcome unknown: Clover could not be read back after the update.",
                                         "Esito sconosciuto: dopo l'aggiornamento Clover non si è potuto rileggere."))
    after = sorted(r["name"] for r in after_view.roles)
    delta = _role_delta(view.roles, after_view.roles, [])
    detail = dict(name=name, clover_id=employee_id, before=before, after=after, rule=decision.rule, **delta)
    if sorted(r["id"] for r in after_view.roles) == target and after_view.name == target_name:
        directory._event(db, "CLOVER_ROLES_FROM_REGISTRY", employee_id=card_id, account_id=actor_id, details={
            "merchant_id": site.merchant_id, "clover_employee_id": employee_id, "before": before, "after": after,
            "name_updated": view.name != target_name, "rule": decision.rule, **delta})
        return "DONE", detail
    if after_view.name != target_name:
        return "PARTIAL", dict(detail, requested=requested,
                               reason=_t("Clover did not confirm the requested name.", "Clover non ha confermato il nome richiesto."))
    return "PARTIAL", dict(detail, requested=requested,
                           reason=_t(f"Partial update: requested {', '.join(requested) or '-'}; read back {', '.join(after) or '-'}.",
                                     f"Aggiornamento parziale: richiesti {', '.join(requested) or '-'}; riletti {', '.join(after) or '-'}."))


def _keep_role(db, card_id, site, writer, employee_id, name, view, target_name, before, decision, actor_id):
    """No role is written (KEPT or CHOOSE_ROLE). A changed name is still sent, together with the employee's
    one current role (so the role does not change), and read back."""
    kept = sorted(r["name"] for r in decision.kept)
    detail = dict(name=name, clover_id=employee_id, before=before, after=before, added=[], removed=[],
                  preserved=kept, rule=decision.rule, reason=_kept_reason(decision))
    if decision.state == CHOOSE_ROLE:
        detail["requested"] = [ROLE_MAP.get(r, r) for r in decision.registry]
    if view.name == target_name:
        return decision.state, detail
    if len(view.roles) != 1:
        detail["reason"] += _t(" The name was not sent: Clover shows more or fewer than one role.",
                               " Il nome non è stato inviato: Clover mostra più o meno di un ruolo.")
        return "PARTIAL", detail
    result = writer.set_roles(employee_id, [view.roles[0]["id"]], name=target_name)
    if result.outcome == "ID_MISMATCH" or (result.employee_id is not None and result.employee_id != employee_id):
        return "VERIFY", dict(detail, reason="Clover update returned a different employee ID; no link changed.")
    after_view, read_problem = _read_employee(writer, employee_id, name) if result.outcome != "REFUSED" else (None, None)
    if read_problem is not None and read_problem[0] == "VERIFY":
        return read_problem
    if (after_view is not None and after_view.name == target_name
            and [r["id"] for r in after_view.roles] == [view.roles[0]["id"]]):
        directory._event(db, "CLOVER_ROLES_FROM_REGISTRY", employee_id=card_id, account_id=actor_id, details={
            "merchant_id": site.merchant_id, "clover_employee_id": employee_id, "before": before, "after": before,
            "name_updated": True, "rule": decision.rule, "added": [], "removed": [], "preserved": kept})
        detail["reason"] += _t(" Name updated.", " Nome aggiornato.")
    else:
        detail["reason"] += _t(" Clover did not confirm the new name.", " Clover non ha confermato il nuovo nome.")
        return "PARTIAL", detail
    return decision.state, detail


def site_report(db, site, writer, *, apply=False):
    """Plan (apply=False, reads only) or apply the Registry -> Clover alignment of one site."""
    report = SiteReport(site=site.name, merchant=site.merchant_id or "")
    roles = writer.list_roles()
    if roles is None:
        report.errors.append("Clover roles could not be read."); return report
    names = catalog_names(db) + [TRAINEE]
    report.roles = plan_roles(roles, names)
    preview = _preview_catalog(roles, report.roles) if not apply else None
    if apply:
        try:
            align_roles(writer, names)
        except RolesNotAligned as exc:
            report.errors.append(str(exc)); return report
    linked_ids = set()
    cards = sorted({l.employee_id for l in db.scalars(select(m.EmployeeCloverLink).where(
        m.EmployeeCloverLink.location_id == site.location_id, m.EmployeeCloverLink.employee_id.is_not(None),
        m.EmployeeCloverLink.state.not_in(INACTIVE_LINK_STATES)))})
    for card_id in cards:
        canonical = directory.resolve_employee_id(db, card_id)
        links = site_links(db, card_id, site.location_id)
        linked_ids |= {l.external_employee_id for l in links}
        if apply:
            state, detail = sync_person(db, canonical, site, writer, employee_id=links[0].external_employee_id if len(links) == 1 else None)
        else:
            state, detail = _plan_person(db, canonical, site, writer, links, preview)
        if state == "VERIFY":
            report.to_verify.append(detail)
        else:
            if "removed" not in detail and detail.get("before") is not None and detail.get("after") is not None:
                detail = dict(detail, removed=sorted(set(detail["before"]) - set(detail["after"])),
                              added=sorted(set(detail["after"]) - set(detail["before"])))
            report.people.append(dict(detail, card=canonical, state=state, site=site.name))
    employees = writer.list_employees()
    if employees is None:
        report.warnings.append(_t("Link check incomplete: Clover did not return the list of employees.",
                                  "Verifica collegamenti incompleta: Clover non ha restituito l'elenco dei dipendenti."))
    # Pino, 14 Dec 2026: a person entered directly in Registry with a role at the site gets a Clover employee.
    for card_id in cards_without_clover(db, site):
        state, detail = _create_person(db, card_id, site, writer, employees, apply=apply, preview=preview)
        if state == "VERIFY":
            report.to_verify.append(detail)
        else:
            report.people.append(dict(detail, card=card_id, state=state, site=site.name))
        if detail.get("clover_id"):
            linked_ids.add(detail["clover_id"])
    for employee in employees or []:
        if employee["id"] not in linked_ids:
            link = db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.merchant_id == site.merchant_id,
                                                                m.EmployeeCloverLink.external_employee_id == employee["id"]))
            if link is None or link.employee_id is None:
                report.to_verify.append(dict(name=employee["name"], clover_id=employee["id"], reason=_t("Clover employee linked to no card", "dipendente Clover non collegato a nessuna scheda")))
    return report


def cards_without_clover(db, site):
    """Cards with an open Registry role at the site's company and no Clover employee linked at the site
    (people entered directly in Registry, never through the hire flow). Merged and dismissed cards are left out."""
    if not site.company_id:
        return []
    cards = set(db.scalars(select(profiles.CompanyMembership.employee_id)
        .join(profiles.RoleProfileAssignment, profiles.RoleProfileAssignment.membership_id == profiles.CompanyMembership.id)
        .where(profiles.CompanyMembership.company_id == site.company_id, profiles.CompanyMembership.employee_id.is_not(None),
               profiles.CompanyMembership.valid_to.is_(None), profiles.RoleProfileAssignment.valid_to.is_(None))))
    linked = set(db.scalars(select(m.EmployeeCloverLink.employee_id).where(
        m.EmployeeCloverLink.location_id == site.location_id, m.EmployeeCloverLink.employee_id.is_not(None))))
    out = []
    for card_id in sorted(cards - linked):
        card = db.get(m.Employee, card_id)
        if card is None or card.active is False or getattr(card, "dismissed_at", None) is not None:
            continue                                         # dismissed in Registry: never created on Clover
        if directory.resolve_employee_id(db, card_id) == card_id:
            out.append(card_id)
    return out


# ---------------------------------------------------------------------------
# REGISTRY_CLOVER_DUPLICATION_FIX_001 (Product Owner, 2026-12-18): one Clover employee per Registry card and
# merchant, whatever path asks for it (Add person, Edit person > Save, the immediate sync after a save,
# «Apply to Clover», a retry after an error or a timeout).
#
# Every creation goes through one row per (card, merchant) in `registry_clover_creations`:
# 1. The row is switched to WORKING by a single conditional UPDATE (compare-and-set) and committed BEFORE Clover
#    is asked anything: a second request, from any process or worker, finds WORKING and never creates. No lock
#    is held while Clover answers.
# 2. Under that claim the links are read again, then the RF-One code RF1-<card>, then the complete list of the
#    site's Clover employees, including those already linked to other cards (cases A-E below).
# 3. Clover is asked to create only when every check passed. CREATED is committed with the Clover ID as soon as
#    Clover answers, before the Registry link: a crash or a failed commit afterwards is recovered from that row.
#    An answer that never arrived (timeout, lost answer) leaves UNCERTAIN; a crash leaves WORKING.
# 4. WORKING, UNCERTAIN and CREATED without a link block any new creation. The next save, «Apply to Clover» or
#    «Check Clover again» reconciles: the RF-One code found once on Clover is linked; found more than once is a
#    case to verify; not found keeps the creation to verify (Clover may show a new employee late). Only an
#    explicit «Not on Clover» by a Registry administrator, refused while Clover shows the code, allows a new
#    creation. Nothing is ever declared created without Clover's confirmation.
#
# Matching Clover employees of the site (same name with word order, case and spacing ignored, or same email):
#   A  linked to this card (also through a merged card): reused, nothing is created;
#   B  linked to no card: possible same person, nothing is created (link it, or confirm a different person);
#   C  linked to another card: possible duplicate, nothing is created; the card, site, Clover ID, Registry ID
#      and the reason are shown, with the existing card to open;
#   D  more than one match: nothing is created until verified;
#   E  a real namesake: created only after a Registry administrator's explicit "different person", recorded
#      with the identities examined and the card's name, email and phone. The answer stops applying when those
#      change or when a match not examined appears. "Create anyway - Different person" in Add person covers
#      the Clover employees linked to the cards it listed.
# Nothing is merged, moved, deleted or written on other employees here.
# `uncertain_clover_match` (below) is kept unchanged for the hire flow, which does not use this path.
# ---------------------------------------------------------------------------
C_CLEAR, C_WORKING, C_UNCERTAIN, C_CREATED, C_REVIEW = "CLEAR", "WORKING", "UNCERTAIN", "CREATED", "REVIEW"
CREATION_BLOCKING = (C_WORKING, C_UNCERTAIN, C_CREATED)
WORKING_LEASE_SECONDS = 120          # after this a WORKING row with nothing on Clover is shown as "to verify"
SAME_CARD, NO_CARD, OTHER_CARD, LINK_TO_VERIFY, PENDING = "SAME_CARD", "NO_CARD", "OTHER_CARD", "LINK_TO_VERIFY", "PENDING"
CONFIRMABLE_CASES = (NO_CARD, OTHER_CARD)


def _now():
    return datetime.now(timezone.utc)


def _aware(instant):
    return instant if instant is None or instant.tzinfo else instant.replace(tzinfo=timezone.utc)


class RegistryCloverCreation(m.Base):
    """The Clover creation of one Registry card at one merchant (migration r1b120261218)."""
    __tablename__ = "registry_clover_creations"
    __table_args__ = (UniqueConstraint("employee_id", "merchant_id", name="uq_registry_clover_creation"),)
    id = Column(Integer, primary_key=True)
    employee_id = Column(ForeignKey("employees.id"), nullable=False)
    merchant_id = Column(String(64), nullable=False)
    state = Column(String(16), nullable=False, default=C_CLEAR)
    custom_id = Column(String(64))
    clover_employee_id = Column(String(64))
    started_at = Column(DateTime(timezone=True))
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    account_id = Column(ForeignKey("rfone_accounts.id"))
    reason = Column(String(1000))
    matches = Column(JSON)               # REVIEW: the possible duplicates found at the last check
    confirmed = Column(JSON)             # case E: the explicit "different person" answer and what it covered


def _creation_row(db, card_id, merchant_id):
    query = select(RegistryCloverCreation).where(RegistryCloverCreation.employee_id == card_id,
        RegistryCloverCreation.merchant_id == merchant_id).execution_options(populate_existing=True)
    row = db.scalar(query)
    if row is None:
        try:
            with db.begin_nested():
                db.add(RegistryCloverCreation(employee_id=card_id, merchant_id=merchant_id, state=C_CLEAR, updated_at=_now()))
        except IntegrityError:
            pass                                             # a simultaneous request inserted it first
        row = db.scalar(query)
    return row


def _set_creation(db, row_id, state, **values):
    """Durable at once: the state of a creation must survive whatever happens next in this request."""
    if values.get("reason"):
        values["reason"] = values["reason"][:1000]
    db.execute(update(RegistryCloverCreation).where(RegistryCloverCreation.id == row_id)
               .values(state=state, updated_at=_now(), **values).execution_options(synchronize_session=False))
    db.commit()


def _claim_creation(db, card_id, site, code, actor_id):
    """(claimed, row). Only one request can move the row to WORKING; the others see why it is taken."""
    row = _creation_row(db, card_id, site.merchant_id)
    now = _now()
    claimed = db.execute(update(RegistryCloverCreation).where(RegistryCloverCreation.id == row.id,
        RegistryCloverCreation.state.not_in(CREATION_BLOCKING)).values(
        state=C_WORKING, custom_id=code, clover_employee_id=None, started_at=now, updated_at=now, account_id=actor_id,
        reason=None, matches=None).execution_options(synchronize_session=False)).rowcount == 1
    db.commit()
    row = db.scalar(select(RegistryCloverCreation).where(RegistryCloverCreation.id == row.id)
                    .execution_options(populate_existing=True))
    return claimed, row


def _matched_words(matched):
    return ", ".join({"name": _t("name", "nome"), "email": "email"}.get(w, w) for w in matched)


def clover_identity_matches(db, employees, card, site):
    """Every Clover employee of the site that may be this card's person, linked to a card or not (cases A-D)."""
    key = directory._normalized(card.display_name)
    tokens = sorted(key.split())
    email = (card.email or "").strip().casefold()
    out = []
    # A linked employee can be absent from a delayed Clover listing. Check local evidence too.
    linked = {link.external_employee_id: link for link in db.scalars(select(m.EmployeeCloverLink).where(
        m.EmployeeCloverLink.merchant_id == site.merchant_id))}
    candidates = {entry["id"]: entry for entry in employees}
    for external_id, link in linked.items():
        if link.employee_id is not None and link.employee_id != card.id:
            candidates.setdefault(external_id, dict(link.snapshot or {}, id=external_id))
    for employee in candidates.values():
        matched = []
        if key and sorted(directory._normalized(employee.get("name")).split()) == tokens:
            matched.append("name")
        if email and (employee.get("email") or "").strip().casefold() == email:
            matched.append("email")
        link = linked.get(employee["id"])
        owner = directory.resolve_employee_id(db, link.employee_id) if link is not None and link.employee_id is not None else None
        other = db.get(m.Employee, owner) if owner is not None else None
        if other is not None and owner != card.id:
            common = set(profiles.identity_keys(card.display_name, card.email, card.phone)).intersection(
                profiles.identity_keys(other.display_name, other.email, other.phone))
            for field in ("name", "email", "phone"):
                if field not in matched and any(k.startswith(field + ":") for k in common):
                    matched.append(field)
        if not matched:
            continue
        if owner is None:
            case = NO_CARD
        elif owner == card.id:
            case = SAME_CARD if link.state not in INACTIVE_LINK_STATES else LINK_TO_VERIFY
        else:
            case = OTHER_CARD
        if owner != card.id and profiles.same_name_and_contact(matched):
            case = "CONTACT_CONFLICT"
        out.append(dict(case=case, clover_id=employee["id"], clover_name=employee.get("name") or "", site=site.name,
                        matched=matched, registry_id=owner, registry_name=(other.display_name if other is not None else None),
                        registry_dismissed=bool(other is not None and other.active is False)))
    return out


def _pending_namesakes(db, card, site):
    """Other cards with the same name or email whose creation at this merchant is under way or uncertain."""
    keys = set(profiles.identity_keys(card.display_name, card.email))
    out = []
    for row in db.scalars(select(RegistryCloverCreation).where(RegistryCloverCreation.merchant_id == site.merchant_id,
            RegistryCloverCreation.employee_id != card.id, RegistryCloverCreation.state.in_((C_WORKING, C_UNCERTAIN)))):
        other = db.get(m.Employee, row.employee_id)
        if other is not None and keys & set(profiles.identity_keys(other.display_name, other.email)):
            out.append(dict(case=PENDING, clover_id=None, clover_name="", site=site.name, matched=["name"],
                            registry_id=other.id, registry_name=other.display_name, registry_dismissed=other.active is False))
    return out


def namesake_answers(db, card, row):
    """(Clover IDs, Registry IDs) covered by an explicit "different person" answer still valid for this card."""
    fingerprint = profiles.identity_fingerprint(card)
    clover_ids, registry_ids = set(), set()
    confirmed = (row.confirmed if row is not None else None) or {}
    if confirmed.get("identity") == fingerprint:
        clover_ids |= set(confirmed.get("clover_ids") or [])
        registry_ids |= set(confirmed.get("registry_ids") or [])
    answer = db.scalar(select(m.EmployeeDirectoryEvent).where(m.EmployeeDirectoryEvent.employee_id == card.id,
        m.EmployeeDirectoryEvent.action == "REGISTRY_DUPLICATE_IDENTITY").order_by(m.EmployeeDirectoryEvent.id.desc()).limit(1))
    if answer is not None and (answer.details or {}).get("identity") == fingerprint:
        registry_ids |= set(answer.details.get("registry_ids") or [])
    return clover_ids, registry_ids


def _covered(match, clover_ids, registry_ids):
    if match["case"] not in CONFIRMABLE_CASES + (PENDING,):
        return False
    return (match["clover_id"] is not None and match["clover_id"] in clover_ids) or (
        match["case"] in (OTHER_CARD, PENDING) and match["registry_id"] in registry_ids)


def matches_digest(matches):
    """What the person in charge saw: an answer is accepted only for exactly these identities."""
    key = sorted((m_.get("case"), m_.get("clover_id") or "", m_.get("registry_id") or 0) for m_ in matches or [])
    return hashlib.sha256(json.dumps(key).encode("utf-8")).hexdigest()[:32]


def _match_line(match):
    card = (f"{match['registry_id']} {match['registry_name'] or ''}".strip() if match.get("registry_id") is not None else "")
    dismissed = _t(" (dismissed)", " (cessata)") if match.get("registry_dismissed") else ""
    if match["case"] == PENDING:
        return _t(f"Registry card {card}{dismissed} is being created on Clover at {match['site']}",
                  f"la scheda Registry {card}{dismissed} è in creazione su Clover a {match['site']}")
    clover = f"{match['clover_name']} (Clover ID {match['clover_id']})"
    if match["case"] == NO_CARD:
        return _t(f"{clover} at {match['site']}, with no Registry card, same {_matched_words(match['matched'])}",
                  f"{clover} a {match['site']}, senza scheda Registry, stesso {_matched_words(match['matched'])}")
    if match["case"] == LINK_TO_VERIFY:
        return _t(f"{clover} at {match['site']}: this card's link is to verify",
                  f"{clover} a {match['site']}: il collegamento di questa scheda è da verificare")
    return _t(f"{clover} at {match['site']}, already linked to Registry card {card}{dismissed}, same {_matched_words(match['matched'])}",
              f"{clover} a {match['site']}, già collegato alla scheda Registry {card}{dismissed}, stesso {_matched_words(match['matched'])}")


CLOVER_PROFILE_EXISTS = "CLOVER_PROFILE_EXISTS"


def existing_clover_profiles(db, card, site, registry_ids=()):
    """REGISTRY_DUPLICATE_CLOVER_ONLY_001 (18 Dec 2026): other Registry cards with the same name (word order, case
    and spacing ignored) or the same email (case ignored) that already have a Clover employee PRESENT at this
    merchant. The person already has a Clover profile there: no second one is created (Alexus Beyer, Isabelle Kopp,
    Giulia Pagliaro). Only an explicit, still valid "different person" answer for that card (`registry_ids`, case
    E) lets a namesake through. Read-only."""
    key = directory._normalized(card.display_name)
    tokens = sorted(key.split())
    email = (card.email or "").strip().casefold()
    if not tokens and not email:
        return []
    out = []
    for link in db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.merchant_id == site.merchant_id,
            m.EmployeeCloverLink.state == "PRESENT", m.EmployeeCloverLink.employee_id.is_not(None)).order_by(m.EmployeeCloverLink.id)):
        owner = directory.resolve_employee_id(db, link.employee_id)
        if owner == card.id or owner in registry_ids:
            continue
        other = db.get(m.Employee, owner)
        if other is None:
            continue
        matched = []
        if tokens and sorted(directory._normalized(other.display_name).split()) == tokens:
            matched.append("name")
        if email and (other.email or "").strip().casefold() == email:
            matched.append("email")
        if not matched:
            continue
        out.append(dict(case=CLOVER_PROFILE_EXISTS, clover_id=link.external_employee_id,
                        clover_name=(link.snapshot or {}).get("name") or other.display_name or "", site=site.name,
                        matched=matched, registry_id=owner, registry_name=other.display_name,
                        registry_dismissed=other.active is False))
    return out


def _existing_profile_reason(found):
    lines = "; ".join(
        f"{x['registry_id']} {x['registry_name'] or ''}".strip() + (_t(" (dismissed)", " (cessata)") if x["registry_dismissed"] else "")
        + f" (Clover ID {x['clover_id']})" for x in found)
    site = found[0]["site"]
    return _t(f"This person already has a Clover profile at {site}: Registry card {lines}. "
              "Open the existing card instead. No Clover employee was created.",
              f"Questa persona ha già un profilo Clover a {site}: scheda Registry {lines}. "
              "Apri la scheda esistente. Nessun dipendente creato su Clover.")


def _review_reason(blocking):
    for match in blocking:
        if match["case"] == "CONTACT_CONFLICT":
            ref = f"Registry #{match['registry_id']}" if match.get("registry_id") else f"Clover {match['clover_id']}"
            return _t(f"Name and contact match {ref}. Check the existing record. No Clover employee created.",
                      f"Nome e recapito coincidono con {ref}. Controlla il record esistente. Nessun dipendente creato su Clover.")
    lines = "; ".join(_match_line(b) for b in blocking)
    if len(blocking) > 1:
        return _t(f"More than one possible match on Clover: {lines}. Verify in Registry (Clover to verify); nothing was created.",
                  f"Più corrispondenze possibili su Clover: {lines}. Verifica in Registry (Clover da verificare); non è stato creato nulla.")
    if blocking[0]["case"] == PENDING:
        return _t(f"Possible duplicate: {lines}. Check again in a minute; nothing was created.",
                  f"Possibile doppione: {lines}. Ricontrolla tra un minuto; non è stato creato nulla.")
    if blocking[0]["case"] == NO_CARD:
        return _t(f"Possible same person on Clover: {lines}. If it is the same person, link it in Registry "
                  "(Clover identities to confirm); if not, confirm a different person (Clover to verify); nothing was created.",
                  f"Possibile stessa persona su Clover: {lines}. Se è la stessa persona collegala in Registry "
                  "(identità Clover da confermare); se no, conferma che è una persona diversa (Clover da verificare); non è stato creato nulla.")
    return _t(f"Possible duplicate on Clover: {lines}. Open the existing card, or confirm a different person "
              "in Registry (Clover to verify); nothing was created.",
              f"Possibile doppione su Clover: {lines}. Apri la scheda esistente, oppure conferma che è "
              "una persona diversa in Registry (Clover da verificare); non è stato creato nulla.")


def _link_or_verify(db, card_id, site, name, employee_id):
    """Link the card to the Clover employee found for it; never take one that belongs to another card."""
    link = db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.merchant_id == site.merchant_id,
                                                        m.EmployeeCloverLink.external_employee_id == employee_id))
    if link is None:
        db.add(m.EmployeeCloverLink(employee_id=card_id, location_id=site.location_id, merchant_id=site.merchant_id,
                                    external_employee_id=employee_id, snapshot={"id": employee_id, "name": name, "source": "RF1_REGISTRY"},
                                    last_seen_at=datetime.now(timezone.utc), state="PRESENT"))
    elif link.employee_id is None:
        link.employee_id = card_id
    elif directory.resolve_employee_id(db, link.employee_id) != card_id:
        return "VERIFY", dict(name=name, clover_id=employee_id, reason=_t("This Clover employee belongs to another card",
                                                                         "Questo dipendente Clover appartiene a un'altra scheda"))
    db.flush()
    return None


def _adopt(db, row_id, card_id, site, writer, name, code, employee_id, roles, *, newly_created, sync_name, actor_id):
    """Link the Clover employee created for this card (now or by an earlier attempt) and align its role."""
    view, identity_problem = _read_employee(writer, employee_id, name)
    if identity_problem is not None or view.custom_id != code:
        reason = "Clover creation identity or RF-One custom ID could not be confirmed; no link changed."
        _set_creation(db, row_id, C_UNCERTAIN, reason=reason)
        return "VERIFY", dict(name=name, clover_id=employee_id, reason=reason)
    problem = _link_or_verify(db, card_id, site, name, employee_id)
    if problem is not None:
        db.rollback()
        _set_creation(db, row_id, C_UNCERTAIN, clover_employee_id=employee_id, reason=problem[1]["reason"])
        return problem
    db.execute(update(RegistryCloverCreation).where(RegistryCloverCreation.id == row_id).values(
        state=C_CREATED, clover_employee_id=employee_id, updated_at=_now(), reason=None, matches=None)
        .execution_options(synchronize_session=False))
    directory._event(db, "CLOVER_EMPLOYEE_FROM_REGISTRY", employee_id=card_id, account_id=actor_id, details={
        "merchant_id": site.merchant_id, "clover_employee_id": employee_id, "custom_id": code, "roles": roles})
    state, detail = sync_person(db, card_id, site, writer, employee_id=employee_id, sync_name=sync_name, actor_id=actor_id)
    if newly_created and detail.get("after") is not None:
        detail = dict(detail, before=[], removed=[], added=detail["after"], preserved=[])
    if state in ("DONE", "UNCHANGED", KEPT):                 # KEPT: linked, its Clover role kept by a rule
        return ("CREATED" if newly_created else "LINKED"), detail
    return state, detail


def _uncertain_reason(code, sync_name, *, timeout=False):
    retry = (_t("save the same Registry card again or use «Check Clover again» in Registry",
                "salva di nuovo la stessa scheda Registry o usa «Ricontrolla Clover» in Registry")
             if sync_name else _t("apply again or use «Check Clover again» in Registry", "applica di nuovo o usa «Ricontrolla Clover» in Registry"))
    first = (_t("Clover did not answer in time: the creation is to verify.", "Clover non ha risposto in tempo: la creazione è da verificare.")
             if timeout else _t(f"Clover did not confirm the creation ({code} not found yet): to verify.",
                                f"Clover non ha confermato la creazione ({code} non ancora trovato): da verificare."))
    return first + _t(f" To reconcile, {retry}: RF-One checks its code {code} before another creation, and no second employee "
                      "is created until the first attempt is reconciled.",
                      f" Per riconciliare, {retry}: RF-One verifica il codice {code} prima di una nuova creazione, e nessun secondo "
                      "dipendente viene creato finché il primo tentativo non è riconciliato.")


def _reconcile(db, row, card_id, site, writer, name, code, roles, *, sync_name, actor_id):
    """A previous creation for this card and merchant is under way, uncertain or created without a link: find
    what it produced on Clover. Never creates."""
    if row.state == C_CREATED and row.clover_employee_id:
        found_ids = [row.clover_employee_id]
    else:
        found = writer.find_by_custom_id(code)
        if not found.ok:
            return "FAILED", dict(name=name, reason=_t(
                f"Clover could not be read: the previous creation ({code}) is still to verify. Nothing was created.",
                f"Clover non risponde: la creazione precedente ({code}) è ancora da verificare. Non è stato creato nulla."))
        found_ids = found.employee_ids
    if len(found_ids) > 1:
        reason = _t(f"Clover has more than one employee with the RF-One code {code}: verify on Clover. Nothing was created.",
                    f"Su Clover ci sono più dipendenti con il codice RF-One {code}: verifica su Clover. Non è stato creato nulla.")
        _set_creation(db, row.id, C_UNCERTAIN, reason=reason)
        return "VERIFY", dict(name=name, reason=reason)
    if found_ids:
        return _adopt(db, row.id, card_id, site, writer, name, code, found_ids[0], roles,
                      newly_created=False, sync_name=sync_name, actor_id=actor_id)
    started = _aware(row.started_at)
    if row.state == C_WORKING and started is not None and _now() - started < timedelta(seconds=WORKING_LEASE_SECONDS):
        return "UNKNOWN", dict(name=name, reason=_t(
            "A creation on Clover for this person is already in progress: check again in a minute. Nothing was created twice.",
            "Una creazione su Clover per questa persona è già in corso: ricontrolla tra un minuto. Non è stato creato nulla due volte."))
    reason = _uncertain_reason(code, sync_name)
    if row.state != C_UNCERTAIN or row.reason != reason:
        _set_creation(db, row.id, C_UNCERTAIN, reason=reason)
    return "UNKNOWN", dict(name=name, reason=reason)


def _create_now(db, card, site, writer, roles, code, *, sync_name, actor_id):
    """The one path that may ask Clover to create an employee for a Registry card (see the block comment above)."""
    card_id, name = card.id, card.display_name or str(card.id)
    claimed, row = _claim_creation(db, card_id, site, code, actor_id)
    if not claimed:
        return _reconcile(db, row, card_id, site, writer, name, code, roles, sync_name=sync_name, actor_id=actor_id)
    asked = False
    try:
        links = site_links(db, card_id, site.location_id)           # 2. read again under the claim
        if links or db.scalar(select(m.EmployeeCloverLink.id).where(m.EmployeeCloverLink.employee_id == card_id,
                m.EmployeeCloverLink.location_id == site.location_id).limit(1)):
            _set_creation(db, row.id, C_CLEAR)
            if len(links) == 1:
                return sync_person(db, card_id, site, writer, sync_name=sync_name, actor_id=actor_id)
            return "VERIFY", dict(name=name, reason=_t("An existing Clover link needs review.", "Un collegamento Clover esistente è da verificare."))
        failed = ("FAILED", dict(name=name, before=[], after=roles, reason=_t(
            "Clover could not be read: nothing was created, because a duplicate could not be excluded. Try again.",
            "Clover non risponde: non è stato creato nulla, perché non si può escludere un doppione. Riprova.")))
        found = writer.find_by_custom_id(code)                       # 3. the RF-One code of this card
        if not found.ok:
            _set_creation(db, row.id, C_CLEAR)
            return failed
        employees = writer.list_employees()                          # 4. the complete list, read under the claim
        if employees is None:
            _set_creation(db, row.id, C_CLEAR)
            return failed
        coded = sorted(set(found.employee_ids) | {e["id"] for e in employees if e.get("customId") == code})
        if len(coded) > 1:
            reason = _t(f"Clover has more than one employee with the RF-One code {code}: verify on Clover. Nothing was created.",
                        f"Su Clover ci sono più dipendenti con il codice RF-One {code}: verifica su Clover. Non è stato creato nulla.")
            _set_creation(db, row.id, C_UNCERTAIN, reason=reason)
            return "VERIFY", dict(name=name, reason=reason)
        if coded:                                                    # an earlier attempt of this card: reuse it
            return _adopt(db, row.id, card_id, site, writer, name, code, coded[0], roles,
                          newly_created=False, sync_name=sync_name, actor_id=actor_id)
        matches = clover_identity_matches(db, employees, card, site)
        same = [x for x in matches if x["case"] == SAME_CARD]
        if len(same) == 1:                                           # case A (also through a merged card)
            _set_creation(db, row.id, C_CLEAR)
            return sync_person(db, card_id, site, writer, employee_id=same[0]["clover_id"], sync_name=sync_name, actor_id=actor_id)
        clover_ids, registry_ids = namesake_answers(db, card, row)
        existing = existing_clover_profiles(db, card, site, registry_ids)
        if existing:                                                 # already on Clover: never a second one
            reason = _existing_profile_reason(existing)
            _set_creation(db, row.id, C_REVIEW, reason=reason, matches=existing)
            return "VERIFY", dict(name=name, reason=reason, matches=existing)
        considered = matches + _pending_namesakes(db, card, site)
        blocking = [x for x in considered if not _covered(x, clover_ids, registry_ids)]
        if blocking:                                                 # cases B, C, D: nothing is created
            reason = _review_reason(blocking)
            _set_creation(db, row.id, C_REVIEW, reason=reason, matches=blocking)
            return "VERIFY", dict(name=name, reason=reason, matches=blocking)
        try:
            ids = align_roles(writer, roles)
        except RolesNotAligned as exc:
            _set_creation(db, row.id, C_CLEAR)
            return "FAILED", dict(name=name, before=[], after=roles, reason=str(exc))
        if considered:                                               # case E: the explicit answer is used now
            directory._event(db, "REGISTRY_CLOVER_NAMESAKE_USED", employee_id=card_id, account_id=actor_id, details={
                "merchant_id": site.merchant_id, "covered": considered})
            db.commit()
        asked = True
        result = writer.create_employee(name=name, custom_id=code, role_id=ids[roles[0]])
    except Exception:
        if not asked:                                                # Clover was not asked to create anything
            db.rollback()
            _set_creation(db, row.id, C_CLEAR)
        raise                                                        # asked: WORKING stays, to reconcile
    if result.outcome == "REFUSED":
        _set_creation(db, row.id, C_CLEAR)
        return "REFUSED", dict(name=name, before=[], after=[], reason=_t("Clover refused the creation", "Clover ha rifiutato la creazione")
                               + (f": {result.message}" if result.message else ""))
    if result.outcome != "CREATED" or not result.employee_id:
        reason = _uncertain_reason(code, sync_name, timeout=True)
        _set_creation(db, row.id, C_UNCERTAIN, reason=reason)
        return "UNKNOWN", dict(name=name, before=[], requested=roles, reason=reason)
    _set_creation(db, row.id, C_CREATED, clover_employee_id=result.employee_id)   # durable before the link
    return _adopt(db, row.id, card_id, site, writer, name, code, result.employee_id, roles,
                  newly_created=True, sync_name=sync_name, actor_id=actor_id)


def _create_person(db, card_id, site, writer, employees, *, apply, sync_name=False, actor_id=None, preview=None):
    """Plan or create the Clover employee of a Registry person who has none at the site. Creating goes through
    `_create_now` only (REGISTRY_CLOVER_DUPLICATION_FIX_001); the plan applies the same checks, reading only."""
    card = (db.scalar(select(m.Employee).where(m.Employee.id == card_id).with_for_update().execution_options(populate_existing=True))
            if apply else db.get(m.Employee, card_id))
    if not card or not directory.employee_is_active(card, []) or directory.resolve_employee_id(db, card_id) != card_id:
        return "VERIFY", dict(name=str(card_id), reason=_t("Registry card is no longer active.", "Scheda Registry non più attiva."))
    name = card.display_name or str(card_id)
    if apply:
        links = site_links(db, card_id, site.location_id)
        if links:
            return sync_person(db, card_id, site, writer, sync_name=sync_name, actor_id=actor_id)
    if registry_trainee.correction(db, card_id, site):
        return "VERIFY", dict(name=name, reason="Verify the original Trainee link at this site.")
    decision = decide(db, card_id, site, [], registry_roles(db, card_id, site.company_id), is_trainee(db, card_id, site))
    if decision.state == "MISSING_ROLE":
        return _missing(name, None, [])
    if decision.state == CHOOSE_ROLE:                       # nothing is created until a role is chosen
        return CHOOSE_ROLE, dict(name=name, before=[], after=[], added=[], removed=[], preserved=[], rule=decision.rule,
                                 requested=[ROLE_MAP.get(r, r) for r in decision.registry], reason=_kept_reason(decision))
    roles = [decision.role]
    code = f"RF1-{card_id}"
    if apply:
        return _create_now(db, card, site, writer, roles, code, sync_name=sync_name, actor_id=actor_id)
    # Plan: read only, the same checks as `_create_now`.
    row = db.scalar(select(RegistryCloverCreation).where(RegistryCloverCreation.employee_id == card_id,
                                                         RegistryCloverCreation.merchant_id == site.merchant_id))
    if employees is None:
        return "FAILED", dict(name=name, before=[], after=roles, reason=_t(
            "Clover could not be read: nothing was created. Try again.", "Clover non risponde: non è stato creato nulla. Riprova."))
    found = writer.find_by_custom_id(code)
    if not found.ok:
        return "FAILED", dict(name=name, before=[], after=roles, reason=_t(
            "Clover could not be read: nothing was created. Try again.", "Clover non risponde: non è stato creato nulla. Riprova."))
    if len(found.employee_ids) > 1:
        return "VERIFY", dict(name=name, reason=_t(f"Clover has more than one employee with the RF-One code {code}",
                                                   f"Su Clover ci sono più dipendenti con il codice RF-One {code}"))
    existing = found.employee_ids[0] if found.employee_ids else None
    if existing is None and row is not None and row.state in CREATION_BLOCKING:
        return "VERIFY", dict(name=name, reason=row.reason or _uncertain_reason(code, False))
    if existing is None:
        matches = clover_identity_matches(db, employees, card, site)
        same = [x for x in matches if x["case"] == SAME_CARD]
        if len(same) == 1:
            existing = same[0]["clover_id"]
        else:
            clover_ids, registry_ids = namesake_answers(db, card, row)
            existing_profiles = existing_clover_profiles(db, card, site, registry_ids)
            if existing_profiles:
                return "VERIFY", dict(name=name, reason=_existing_profile_reason(existing_profiles), matches=existing_profiles)
            blocking = [x for x in matches + _pending_namesakes(db, card, site) if not _covered(x, clover_ids, registry_ids)]
            if blocking:
                return "VERIFY", dict(name=name, reason=_review_reason(blocking), matches=blocking)
    if existing is not None:
        link = db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.merchant_id == site.merchant_id,
                                                            m.EmployeeCloverLink.external_employee_id == existing))
        if link is not None and link.employee_id is not None and directory.resolve_employee_id(db, link.employee_id) != card_id:
            return "VERIFY", dict(name=name, clover_id=existing, reason=_t(
                "This Clover employee belongs to another card", "Questo dipendente Clover appartiene a un'altra scheda"))
        state, detail = _plan_person(db, card_id, site, writer, [], preview, employee_id=existing)
        if state in ("TO_UPDATE", "UNCHANGED"):
            return "TO_LINK", detail
        return state, detail
    try:
        targets = _preview_targets(preview, roles)
    except RolesNotAligned as exc:
        return "FAILED", dict(name=name, reason=str(exc))
    names = sorted(r["name"] for r in targets)
    return "TO_CREATE", dict(name=name, before=[], after=names, added=names, removed=[], preserved=[])


def clover_reviews(db):
    """Registry > People: the Clover creations that need a person (possible duplicates, uncertain outcomes)."""
    from .hire_flow import sites
    by_merchant = {s.merchant_id: s for s in sites(db) if s.merchant_id}
    out = []
    for row in db.scalars(select(RegistryCloverCreation).where(RegistryCloverCreation.state.in_((C_REVIEW, C_UNCERTAIN, C_WORKING)))
                          .order_by(RegistryCloverCreation.updated_at, RegistryCloverCreation.id)):
        card = db.get(m.Employee, row.employee_id)
        if card is None or card.active is False or directory.resolve_employee_id(db, card.id) != card.id:
            continue
        started = _aware(row.started_at)
        if row.state == C_WORKING and started is not None and _now() - started < timedelta(seconds=WORKING_LEASE_SECONDS):
            continue                                         # under way: nothing to decide yet
        site = by_merchant.get(row.merchant_id)
        if site is not None and site_links(db, card.id, site.location_id):
            continue                                         # linked since (for example from Clover identities)
        matches = row.matches or []
        out.append(dict(id=row.id, key=f"employee:{card.id}", card_id=card.id, name=card.display_name or "",
                        site=site.name if site else row.merchant_id, state=row.state, code=row.custom_id or f"RF1-{card.id}",
                        reason=row.reason or _uncertain_reason(row.custom_id or f"RF1-{card.id}", True), matches=matches,
                        digest=matches_digest(matches),
                        confirmable=row.state == C_REVIEW and bool(matches) and all(x.get("case") in CONFIRMABLE_CASES for x in matches),
                        releasable=row.state in (C_UNCERTAIN, C_WORKING) and not row.clover_employee_id))
    return out


def _review_row(db, creation_id):
    row = db.scalar(select(RegistryCloverCreation).where(RegistryCloverCreation.id == creation_id)
                    .with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise ValueError(_t("This Clover check no longer exists: reload the page.", "Questa verifica Clover non esiste più: ricarica la pagina."))
    return row


def creation_target(db, creation_id):
    """(card id, company id of the merchant's site) of a creation, for the sync that follows a decision."""
    from .hire_flow import sites
    row = db.get(RegistryCloverCreation, creation_id)
    if row is None:
        raise ValueError(_t("This Clover check no longer exists: reload the page.", "Questa verifica Clover non esiste più: ricarica la pagina."))
    company = next((s.company_id for s in sites(db) if s.merchant_id == row.merchant_id), None)
    return row.employee_id, ({company} if company else set()), row.merchant_id


def confirm_namesake(db, creation_id, digest, actor_id):
    """Case E: a Registry administrator states that the identities shown are other people. Recorded with exactly
    those identities and the card's current name, email and phone; refused when what is shown has changed."""
    row = _review_row(db, creation_id)
    matches = row.matches or []
    if (row.state != C_REVIEW or not matches or matches_digest(matches) != digest
            or not all(x.get("case") in CONFIRMABLE_CASES for x in matches)):
        raise ValueError(_t("The possible duplicates changed: review them again before confirming.",
                            "I possibili doppioni sono cambiati: riesaminali prima di confermare."))
    card = db.get(m.Employee, row.employee_id)
    previous = (row.confirmed or {}) if (row.confirmed or {}).get("identity") == profiles.identity_fingerprint(card) else {}
    row.confirmed = dict(identity=profiles.identity_fingerprint(card), account_id=actor_id, at=_now().isoformat(),
                         clover_ids=sorted(set(previous.get("clover_ids") or []) | {x["clover_id"] for x in matches if x.get("clover_id")}),
                         registry_ids=sorted(set(previous.get("registry_ids") or []) | {x["registry_id"] for x in matches if x.get("registry_id") is not None}))
    row.state, row.updated_at = C_CLEAR, _now()
    directory._event(db, "REGISTRY_CLOVER_NAMESAKE_OK", employee_id=row.employee_id, account_id=actor_id, details={
        "merchant_id": row.merchant_id, "examined": matches, "identity": row.confirmed["identity"]})
    db.flush()


def release_creation(db, creation_id, writer, actor_id):
    """«Not on Clover»: a Registry administrator states that an uncertain creation did not happen, after checking
    on Clover. Refused while Clover shows the card's RF-One code: then the next check links that employee.
    Returns True when released."""
    row = _review_row(db, creation_id)
    if row.state not in (C_UNCERTAIN, C_WORKING) or row.clover_employee_id:
        raise ValueError(_t("This creation is not uncertain any more: reload the page.", "Questa creazione non è più incerta: ricarica la pagina."))
    started = _aware(row.started_at)
    if row.state == C_WORKING and started is not None and _now() - started < timedelta(seconds=WORKING_LEASE_SECONDS):
        raise ValueError(_t("The creation is still in progress: check again in a minute.", "La creazione è ancora in corso: ricontrolla tra un minuto."))
    code = row.custom_id or f"RF1-{row.employee_id}"
    found = writer.find_by_custom_id(code)
    if not found.ok:
        raise ValueError(_t("Clover could not be read: nothing was changed. Try again.", "Clover non risponde: non è stato cambiato nulla. Riprova."))
    if found.employee_ids:
        return False
    row.state, row.updated_at, row.reason = C_CLEAR, _now(), None
    directory._event(db, "REGISTRY_CLOVER_RELEASED", employee_id=row.employee_id, account_id=actor_id, details={
        "merchant_id": row.merchant_id, "custom_id": code, "started_at": started.isoformat() if started else None})
    db.flush()
    return True


def registry_company_ids(db, card_id):
    """Current company membership of one canonical Registry card."""
    return set(db.scalars(select(profiles.CompanyMembership.company_id).where(
        profiles.membership_target_condition(db, employee_id=card_id),
        profiles.CompanyMembership.valid_to.is_(None))))


def sync_saved_person(db, card_id, company_ids, *, actor_id, writer_factory=None, location_id=None, after_download=False):
    """Immediately align ONLY the saved person's affected Clover sites.

    Called after the Registry transaction commits, so a remote failure never
    rolls back the authoritative card. Use the same per-person creation and
    role alignment as Apply to Clover, never the site-wide alignment.
    """
    from .hire_flow import sites
    card_id = directory.resolve_employee_id(db, card_id)
    card = db.scalar(select(m.Employee).where(m.Employee.id == card_id).with_for_update().execution_options(populate_existing=True))
    if not card or not directory.employee_is_active(card, []):
        return []
    outcomes = []
    for site in sites(db):
        if site.company_id not in company_ids or (location_id is not None and site.location_id != location_id):
            continue
        name = card.display_name
        links = site_links(db, card_id, site.location_id)
        roles = desired_roles(db, card_id, site)
        if not roles:
            # Existing approved invariant: a missing Registry role must not
            # erase a Clover employee or its roles, even on removal of a site.
            state, detail = _missing(name, None, [])
            if links:
                detail["reason"] = _t(
                    "Role missing in Registry; existing Clover employee retained (non-destructive deactivation not verified).",
                    "Ruolo mancante in Registry; dipendente Clover conservato (disattivazione non distruttiva non verificata).")
        elif any(link.merchant_id != site.merchant_id for link in links):
            state, detail = "VERIFY", dict(name=name, reason=_t(
                "Existing Clover link belongs to a different merchant.", "Il collegamento Clover appartiene a un merchant diverso."))
        elif len(links) > 1:
            state, detail = "VERIFY", dict(name=name, reason=_t(
                "More than one Clover employee at this site.", "Più di un dipendente Clover in questa sede."))
        elif not links and db.scalar(select(m.EmployeeCloverLink.id).where(
                m.EmployeeCloverLink.employee_id == card_id,
                m.EmployeeCloverLink.location_id == site.location_id).limit(1)):
            state, detail = "VERIFY", dict(name=name, reason=_t(
                "An existing Clover link needs review.", "Un collegamento Clover esistente è da verificare."))
        else:
            try:
                if not site.merchant_id:
                    raise clover.WriterNotAvailable(_t("This site has no Clover merchant.", "Questa sede non ha un merchant Clover."))
                writer = (writer_factory or clover.get_writer)(site.merchant_id)
                if links:
                    state, detail = sync_person(db, card_id, site, writer, sync_name=True, actor_id=actor_id)
                else:
                    # The Clover employee list is read inside the creation, after the claim (no earlier read).
                    state, detail = _create_person(db, card_id, site, writer, None,
                                                   apply=True, sync_name=True, actor_id=actor_id)
            except clover.WriterNotAvailable as exc:
                state, detail = "FAILED", dict(name=name, reason=str(exc))
        outcome = dict(detail, state=state, site=site.name, merchant_id=site.merchant_id)
        if not after_download or state not in ("UNCHANGED", "KEPT", "MISSING_ROLE"):
            directory._event(db, "CLOVER_AUTO_SYNC" if after_download else "CLOVER_REGISTRY_SAVE", employee_id=card_id, account_id=actor_id, details={
                "site": site.name, "merchant_id": site.merchant_id, "state": state,
                "clover_employee_id": detail.get("clover_id"), "reason": detail.get("reason"),
                **{key: detail[key] for key in ("added", "removed", "preserved", "rule") if key in detail}})
        outcomes.append(outcome)
    return outcomes


def align_after_download(db, location_id, merchant_id, *, writer_factory=None):
    """After a successful committed download: apply Registry to this one merchant.
    Keep download coverage independent of employee alignment and persist each outcome.
    No writes if the site's writer is disabled; never use another site's credentials.
    """
    import os
    from collections import Counter
    from .hire_flow import sites
    if writer_factory is None and (os.getenv("RFONE_STAGING_WORLD_MODE") or os.getenv("RFONE_STAGING_MODE")) and clover.enabled_mode() != "simulated":
        return "Registry alignment: external writes disabled in staging."
    candidates = [site for site in sites(db) if site.location_id == location_id and site.merchant_id == merchant_id]
    if len(candidates) != 1 or candidates[0].company_id is None:
        return "Registry alignment: site/company mapping unavailable."
    site = candidates[0]
    try:
        writer = (writer_factory or clover.get_writer)(merchant_id)
    except clover.WriterNotAvailable:
        return "Registry alignment: Clover writer unavailable; no writes."
    roster = list(db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.location_id == location_id)))
    linked = {link.employee_id for link in roster if link.employee_id is not None}
    cards = sorted({directory.resolve_employee_id(db, card) for card in linked} | set(cards_without_clover(db, site)))
    counts = Counter()
    pending = sum(link.employee_id is None for link in roster)
    if pending:
        counts["PENDING_LINK"] = pending
    for card_id in cards:
        try:
            links = [link for link in roster if link.employee_id == card_id]
            if any(link.merchant_id != merchant_id or link.state != "PRESENT" for link in links):
                counts["VERIFY"] += 1
                continue
            outcomes = sync_saved_person(db, card_id, {site.company_id}, actor_id=None,
                                         writer_factory=lambda requested: writer, location_id=location_id, after_download=True)
            db.commit()
            if not outcomes:
                counts["INACTIVE_REVIEW"] += 1
            for outcome in outcomes:
                counts[outcome["state"]] += 1
        except Exception as exc:
            db.rollback()
            counts["FAILED"] += 1
            directory._event(db, "CLOVER_REGISTRY_DOWNLOAD_FAILED", employee_id=card_id,
                             details={"merchant_id": merchant_id, "error_type": type(exc).__name__})
            db.commit()
    directory._event(db, "REGISTRY_AFTER_DOWNLOAD", details={"location_id": location_id, "merchant_id": merchant_id, "results": dict(counts)})
    db.commit()
    return "Registry alignment: " + (", ".join(f"{key}={value}" for key, value in sorted(counts.items())) or "no people.")


def _preview_catalog(roles, actions):
    """Project the site-wide catalog alignment in memory only. Actual existing IDs
    and names are retained; missing roles get non-Clover placeholder IDs for the plan."""
    renames = {a.role_id: a.name for a in actions if a.kind == "RENAME"}
    projected = [dict(r, name=renames.get(r["id"], r["name"])) for r in roles]
    projected.extend(dict(id=f"preview:{a.name}", name=a.name, systemRole=NEW_ROLE_TIER)
                     for a in actions if a.kind == "CREATE")
    return projected, renames


def _preview_targets(preview, names):
    """Resolve the same role IDs as Apply against the projected catalog."""
    catalog, _ = preview
    out = {}
    for action in plan_roles(catalog, names):
        if action.kind == "AMBIGUOUS":
            raise RolesNotAligned(f"Clover role «{action.name}» is missing or not unique; verify it before applying.")
        if action.kind == "RENAME" and not action.system_role:
            raise RolesNotAligned(f"Clover did not return the tier of «{action.clover_name}»; nothing was renamed.")
        role_id = action.role_id if action.kind != "CREATE" else f"preview:{action.name}"
        role_name = action.clover_name if action.kind in ("OK", "MAPPED") else action.name
        out[role_id] = dict(id=role_id, name=role_name)
    return list(out.values())


def _plan_person(db, card_id, site, writer, links, preview, *, employee_id=None):
    """Read-only forecast of role ID changes after the same catalog alignment as Apply."""
    card = db.get(m.Employee, card_id)
    name = card.display_name if card else str(card_id)
    if len(links) > 1:
        return "VERIFY", dict(name=name, reason=_t("more than one Clover employee at this site", "più di un dipendente Clover in questa sede"))
    registry = registry_roles(db, card_id, site.company_id)
    trainee = is_trainee(db, card_id, site)
    employee_id = employee_id or links[0].external_employee_id
    if trainee and not registry_trainee.matches(db, card_id, site, links, employee_id):
        return "VERIFY", dict(name=name, reason="Verify the original Trainee link at this site.")
    view, problem = _read_employee(writer, employee_id, name)
    if view is None:
        return problem
    _, renames = preview
    current = [dict(r, name=renames.get(r["id"], r["name"])) for r in view.roles]
    now = sorted(r["name"] for r in current)
    decision = decide(db, card_id, site, current, registry, trainee)
    if decision.state == "MISSING_ROLE":
        return _missing(name, employee_id, now)
    if decision.role is None:                               # KEPT or CHOOSE_ROLE: nothing would be written
        kept = sorted(r["name"] for r in decision.kept)
        detail = dict(name=name, clover_id=employee_id, before=now, after=now, added=[], removed=[], preserved=kept,
                      rule=decision.rule, reason=_kept_reason(decision))
        if decision.state == CHOOSE_ROLE:
            detail["requested"] = [ROLE_MAP.get(r, r) for r in decision.registry]
        return decision.state, detail
    try:
        target = _preview_targets(preview, [decision.role])
    except RolesNotAligned as exc:
        return "FAILED", dict(name=name, clover_id=employee_id, reason=str(exc), rule=decision.rule)
    detail = dict(name=name, clover_id=employee_id, before=now, after=sorted(r["name"] for r in target),
                  rule=decision.rule, **_role_delta(current, target, []))
    return ("UNCHANGED" if {r["id"] for r in current} == {r["id"] for r in target} else "TO_UPDATE"), detail


def uncertain_clover_match(db, writer, card_id, the_site):
    """Before creating a Clover employee: an unlinked Clover employee with the same name or email makes the
    link uncertain. Returns the matching names (empty when creating is safe) or None when Clover can't be read."""
    card = db.get(m.Employee, card_id)
    employees = writer.list_employees()
    if employees is None:
        return None
    name_key = " ".join(sorted((card.display_name or "").casefold().split()))
    email = (card.email or "").strip().casefold()
    out = []
    for employee in employees:
        link = db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.merchant_id == the_site.merchant_id,
                                                            m.EmployeeCloverLink.external_employee_id == employee["id"]))
        if link is not None and link.employee_id is not None:
            continue
        same_name = name_key and " ".join(sorted((employee["name"] or "").casefold().split())) == name_key
        same_email = email and (employee.get("email") or "").strip().casefold() == email
        if same_name or same_email:
            out.append(employee["name"] or employee["id"])
    return out
