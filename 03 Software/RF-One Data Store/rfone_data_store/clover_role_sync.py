"""Registry -> Clover roles, one site at a time (HIRE_FLOW_001, Product Owner 2026-12-03).

Registry is the official source of roles. For one site (one Clover merchant):

1. Role names: every active role of the Registry catalog exists on Clover with the same name. A Clover role
   that exists with a different name is renamed (the pairs in ROLE_ALIASES, from the 2026-12-03 diagnosis);
   a missing one is created (Clover tier EMPLOYEE). Clover roles outside the catalog (Admin, Employee, ...) are
   left as they are. "Trainee", used while a person is in Training, is aligned the same way. A Registry role
   in ROLE_MAP uses the existing Clover role named there (General Manager -> Admin) and is never created.
2. People (per person and per site, Product Owner 2026-12-03): for a card linked with certainty to one Clover
   employee at the site, when Registry has one or more roles there, the Clover-managed operational assignments become that list
   (plus Trainee while the card is a Trainee there); Clover-only and native POS access roles are preserved, on the same Clover employee ID. When Registry has no role
   there (no assignment, or no presence at the site) nothing is written: the person is reported as
   "Role missing in Registry". A Trainee with no Registry role there keeps the Clover roles already active and
   gets Trainee added.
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
1. Admin, Manager and Owner on Clover are kept whatever the Registry roles; other Clover-only roles are kept
   too, except the generic Employee role (KEPT).
2. Registry may hold several roles per person and site; with more than one, the role synchronized is the
   one chosen in Registry for that site (`CompanyMembership.clover_role_id`); RF-One never picks one
   (CHOOSE_ROLE until a choice is made).
3. In Training a new Clover employee gets Trainee; a Clover employee that already has an operational role
   keeps it during Training (KEPT); at hire the planned role is synchronized under the other rules.
4. The generic Clover role Employee is not protected: the Registry role replaces it.
When no role is written the name is still updated, sent with the employee's one current role.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select

from . import models as m
from . import access_profiles as profiles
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
# Native POS access roles are never implicitly revoked by a Registry save.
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
    key = lambda r: same_name_key(r["name"])
    protected_keys = {same_name_key(n) for n in PROTECTED_CLOVER_ROLES | set(ROLE_MAP.values())}
    protected = [r for r in current_roles if key(r) in protected_keys]
    if protected:                                                                    # rule 1
        # Already satisfied when the Registry role itself maps to that protected role (General Manager -> Admin).
        wanted = None if trainee else (registry[0] if len(registry) == 1 else clover_role_choice(db, card_id, site.company_id))
        if wanted in registry and wanted in ROLE_MAP and same_name_key(ROLE_MAP[wanted]) in {key(r) for r in protected}:
            return Decision(wanted, None, "SINGLE" if len(registry) == 1 else "CHOSEN", registry=registry)
        return Decision(None, KEPT, "PROTECTED", protected, registry)
    managed = _managed_keys(db, registry)
    clover_only = [r for r in current_roles if key(r) not in managed and key(r) != same_name_key(EMPLOYEE_ROLE)]
    if clover_only:                                                                  # rule 1 (Employee excepted, rule 4)
        return Decision(None, KEPT, "CLOVER_ONLY", clover_only, registry)
    if trainee:                                                                      # rule 3
        operational = [r for r in current_roles if key(r) in managed and key(r) != same_name_key(TRAINEE)]
        if operational:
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
    if read.view is not None:
        return read.view, None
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
    if employee_id is None:
        if len(links) > 1:
            return "VERIFY", dict(name=name, reason=_t("more than one Clover employee at this site", "più di un dipendente Clover in questa sede"))
        if not links:
            return "NOT_ON_CLOVER", dict(name=name)
        employee_id = links[0].external_employee_id
    registry = registry_roles(db, card_id, site.company_id)
    trainee = is_trainee(db, card_id, site)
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
    if result.outcome == "REFUSED":
        return "REFUSED", dict(name=name, clover_id=employee_id, before=before, rule=decision.rule,
                               reason=_t("Clover refused the roles", "Clover ha rifiutato i ruoli") + (f": {result.message}" if result.message else ""))
    after_view = writer.get_employee(employee_id)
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
        return decision.state, detail
    result = writer.set_roles(employee_id, [view.roles[0]["id"]], name=target_name)
    after_view = writer.get_employee(employee_id) if result.outcome != "REFUSED" else None
    if (after_view is not None and after_view.name == target_name
            and [r["id"] for r in after_view.roles] == [view.roles[0]["id"]]):
        directory._event(db, "CLOVER_ROLES_FROM_REGISTRY", employee_id=card_id, account_id=actor_id, details={
            "merchant_id": site.merchant_id, "clover_employee_id": employee_id, "before": before, "after": before,
            "name_updated": True, "rule": decision.rule, "added": [], "removed": [], "preserved": kept})
        detail["reason"] += _t(" Name updated.", " Nome aggiornato.")
    else:
        detail["reason"] += _t(" Clover did not confirm the new name.", " Clover non ha confermato il nuovo nome.")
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


def _create_person(db, card_id, site, writer, employees, *, apply, sync_name=False, actor_id=None, preview=None):
    """Plan or create the Clover employee of a Registry person who has none at the site. Same safeguards as
    the hire flow: the RF-One code RF1-<card> makes a retry find the first attempt instead of creating twice,
    and an unlinked Clover employee with the same name or email is reported, never guessed."""
    # Serialize concurrent direct saves and the existing Apply path on the same card.
    # Recheck the link under the lock: another request may have created it after the
    # caller listed cards without Clover. The stable RF1 code also recovers a prior timeout.
    card = (db.scalar(select(m.Employee).where(m.Employee.id == card_id).with_for_update().execution_options(populate_existing=True))
            if apply else db.get(m.Employee, card_id))
    if not card or not directory.employee_is_active(card, []) or directory.resolve_employee_id(db, card_id) != card_id:
        return "VERIFY", dict(name=str(card_id), reason=_t("Registry card is no longer active.", "Scheda Registry non più attiva."))
    name = card.display_name or str(card_id)
    if apply:
        links = site_links(db, card_id, site.location_id)
        if links:
            return sync_person(db, card_id, site, writer, sync_name=sync_name, actor_id=actor_id)
    decision = decide(db, card_id, site, [], registry_roles(db, card_id, site.company_id), is_trainee(db, card_id, site))
    if decision.state == "MISSING_ROLE":
        return _missing(name, None, [])
    if decision.state == CHOOSE_ROLE:                       # nothing is created until a role is chosen
        return CHOOSE_ROLE, dict(name=name, before=[], after=[], added=[], removed=[], preserved=[], rule=decision.rule,
                                 requested=[ROLE_MAP.get(r, r) for r in decision.registry], reason=_kept_reason(decision))
    roles = [decision.role]
    code = f"RF1-{card_id}"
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
    if existing is None:
        uncertain = uncertain_clover_match(db, writer, card_id, site)
        if uncertain is None:
            return "FAILED", dict(name=name, before=[], after=roles, reason=_t(
                "Clover could not be read: nothing was created. Try again.", "Clover non risponde: non è stato creato nulla. Riprova."))
        if uncertain:
            return "VERIFY", dict(name=name, reason=_t(
                f"In Registry with no Clover employee, and on Clover there is already {', '.join(uncertain)} with no Registry card. "
                "If it is the same person, link it in Registry (Clover identities to confirm); nothing was created.",
                f"In Registry senza dipendente Clover, e su Clover c'è già {', '.join(uncertain)} senza scheda. "
                "Se è la stessa persona collegalo in Registry (identità Clover da confermare); non è stato creato nulla."))
    if not apply:
        if existing is not None:
            link = db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.merchant_id == site.merchant_id,
                                                                m.EmployeeCloverLink.external_employee_id == existing))
            if link is not None and link.employee_id not in (None, card_id):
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
    newly_created = existing is None
    if newly_created:
        try:
            ids = align_roles(writer, roles)
        except RolesNotAligned as exc:
            return "FAILED", dict(name=name, before=[], after=roles, reason=str(exc))
        result = writer.create_employee(name=name, custom_id=code, role_id=ids[roles[0]])
        if result.outcome == "REFUSED":
            return "REFUSED", dict(name=name, before=[], after=[], reason=_t("Clover refused the creation", "Clover ha rifiutato la creazione")
                                   + (f": {result.message}" if result.message else ""))
        if result.outcome != "CREATED":
            reason = (_t("Clover did not answer in time. Save the same Registry card again: RF-One checks its code before another creation.",
                         "Clover non ha risposto in tempo. Salva di nuovo la stessa scheda Registry: RF-One verifica il codice prima di una nuova creazione.")
                      if sync_name else _t("Clover did not answer in time. Apply again: RF-One checks its code before another creation.",
                                           "Clover non ha risposto in tempo. Applica di nuovo: RF-One verifica il codice prima di una nuova creazione."))
            return "UNKNOWN", dict(name=name, before=[], requested=roles, reason=reason)
        existing = result.employee_id
    link = db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.merchant_id == site.merchant_id,
                                                        m.EmployeeCloverLink.external_employee_id == existing))
    if link is None:
        db.add(m.EmployeeCloverLink(employee_id=card_id, location_id=site.location_id, merchant_id=site.merchant_id,
                                    external_employee_id=existing, snapshot={"id": existing, "name": name, "source": "RF1_REGISTRY"},
                                    last_seen_at=datetime.now(timezone.utc), state="PRESENT"))
    elif link.employee_id is None:
        link.employee_id = card_id
    elif link.employee_id != card_id:
        return "VERIFY", dict(name=name, clover_id=existing, reason=_t("This Clover employee belongs to another card",
                                                                      "Questo dipendente Clover appartiene a un'altra scheda"))
    db.flush()
    directory._event(db, "CLOVER_EMPLOYEE_FROM_REGISTRY", employee_id=card_id, account_id=actor_id, details={
        "merchant_id": site.merchant_id, "clover_employee_id": existing, "custom_id": code, "roles": roles})
    state, detail = sync_person(db, card_id, site, writer, employee_id=existing, sync_name=sync_name, actor_id=actor_id)
    if newly_created and detail.get("after") is not None:
        detail = dict(detail, before=[], removed=[], added=detail["after"], preserved=[])
    if state in ("DONE", "UNCHANGED", KEPT):                 # KEPT: linked, its Clover role kept by a rule
        return ("CREATED" if newly_created else "LINKED"), detail
    return state, detail


def registry_company_ids(db, card_id):
    """Current company membership of one canonical Registry card."""
    return set(db.scalars(select(profiles.CompanyMembership.company_id).where(
        profiles.membership_target_condition(db, employee_id=card_id),
        profiles.CompanyMembership.valid_to.is_(None))))


def sync_saved_person(db, card_id, company_ids, *, actor_id, writer_factory=None):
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
        if site.company_id not in company_ids:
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
                    state, detail = _create_person(db, card_id, site, writer, writer.list_employees(),
                                                   apply=True, sync_name=True, actor_id=actor_id)
            except clover.WriterNotAvailable as exc:
                state, detail = "FAILED", dict(name=name, reason=str(exc))
        outcome = dict(detail, state=state, site=site.name, merchant_id=site.merchant_id)
        directory._event(db, "CLOVER_REGISTRY_SAVE", employee_id=card_id, account_id=actor_id, details={
            "site": site.name, "merchant_id": site.merchant_id, "state": state,
            "clover_employee_id": detail.get("clover_id"), "reason": detail.get("reason"),
            **{key: detail[key] for key in ("added", "removed", "preserved", "rule") if key in detail}})
        outcomes.append(outcome)
    return outcomes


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
