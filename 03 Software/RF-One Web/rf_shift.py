"""RF-One Shift: location-based weekly planner and print-only local draft.

No writes to Clover, Registry, payments or payroll. Production uses a normal
RF-One session and existing role/area permissions; never staging invite auth.
"""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
import json
from flask import request, abort, render_template_string, jsonify
from sqlalchemy import select, text, func, or_
from rfone_data_store import employee_directory as directory, models as m
from rf_shift_schedule import site_day_windows
from rfone_data_store import shift_week_storage as shift_storage
from sqlalchemy.exc import IntegrityError

TZ = ZoneInfo("America/New_York")
SITES = {"WP":"Winter Park", "MD":"Mount Dora"}

AREAS = {"FOH": "Front of House", "BOH": "Back of House"}
FOH_GRADES = ("Owner", "Manager", "Team Leader", "Server", "Help", "Host", "Altri ruoli FOH")
BOH_GRADES = ("Owner", "Manager", "Team Leader", "Head Chef", "Chef / Cook", "Prep / Help", "Dishwasher", "Altri ruoli BOH")


def _rank(role_name, area):
    """Presentation rank, never employment authority. Preserve Registry's actual title."""
    x = " ".join((role_name or "").casefold().replace("-", " ").split())
    if x in {"owner", "proprietario", "proprietor"}:
        return 0
    if x in {"manager", "general manager", "gm", "restaurant manager", "assistant manager", "agm",
             "foh manager", "boh manager", "kitchen manager"}:
        return 1
    if any(t in x for t in ("team leader", "team lead", "shift leader", "supervisor", "floor captain")):
        return 2
    if area == "FOH":
        if any(t in x for t in ("server", "waiter", "waitress")) and "assistant" not in x:
            return 3
        if any(t in x for t in ("help", "busser", "assistant", "runner", "food runner", "bartender")):
            return 4
        if any(t in x for t in ("host", "hostess")):
            return 5
        return 6
    if any(t in x for t in ("head chef", "executive chef", "chef de cuisine")):
        return 3
    if any(t in x for t in ("chef", "cook", "line cook", "pizzaiolo")):
        return 4
    if any(t in x for t in ("prep", "helper", "kitchen assistant", "help")):
        return 5
    if any(t in x for t in ("dishwash", "steward")):
        return 6
    return 7


def _department(code, name, operational_name):
    """Only classify from a canonical Registry department or explicit operational area."""
    for value in (code, name, operational_name):
        v = " ".join((value or "").upper().replace("-", " ").split())
        if v in {"FOH", "FRONT OF HOUSE", "FRONT"}:
            return "FOH"
        if v in {"BOH", "BACK OF HOUSE", "BACK", "KITCHEN", "CUCINA"}:
            return "BOH"
    return None


def _all_site_roles(db, site_info):
    """Active Registry role assignments, plus older canonical assignments as fallback."""
    from rfone_data_store import access_profiles as profiles
    now = datetime.now(ZoneInfo("UTC"))
    site_id = site_info["location_id"]
    company_id = site_info.get("company_id")
    matches = {}
    if company_id is not None:
        q = (select(profiles.CompanyMembership.employee_id,
                    m.RestaurantRole.name, m.RegistryDepartment.code,
                    m.RegistryDepartment.name, m.OperationalArea.name)
             .join(profiles.RoleProfileAssignment,
                   profiles.RoleProfileAssignment.membership_id == profiles.CompanyMembership.id)
             .join(m.RestaurantRole, m.RestaurantRole.id == profiles.RoleProfileAssignment.role_id)
             .outerjoin(m.RegistryRoleDepartment, (m.RegistryRoleDepartment.restaurant_role_id == m.RestaurantRole.id)
                        & m.RegistryRoleDepartment.valid_to.is_(None))
             .outerjoin(m.RegistryDepartment, (m.RegistryDepartment.id == m.RegistryRoleDepartment.department_id)
                        & m.RegistryDepartment.active.is_(True))
             .outerjoin(m.OperationalArea, m.OperationalArea.id == profiles.RoleProfileAssignment.area_id)
             .where(profiles.CompanyMembership.company_id == company_id,
                    profiles.CompanyMembership.employee_id.is_not(None),
                    profiles.CompanyMembership.valid_from <= now,
                    or_(profiles.CompanyMembership.valid_to.is_(None),
                        profiles.CompanyMembership.valid_to > now),
                    profiles.RoleProfileAssignment.valid_from <= now,
                    or_(profiles.RoleProfileAssignment.valid_to.is_(None),
                        profiles.RoleProfileAssignment.valid_to > now),
                    m.RestaurantRole.active.is_not(False)))
        for employee, title, dep_code, dep_name, area_name in db.execute(q):
            area = _department(dep_code, dep_name, area_name)
            if area is None and _rank(title, "FOH") in (0, 1):
                area = "BOTH"
            if area:
                matches.setdefault(employee, []).append((title, area))
    # When Registry profile is incomplete, an actual active EmployeeAssignment
    # may still supply an authoritative canonical role / operational area.
    q = (select(m.EmployeeAssignment.employee_id, m.RestaurantRole.name,
                m.RegistryDepartment.code, m.RegistryDepartment.name,
                m.OperationalArea.name)
         .join(m.Restaurant, m.Restaurant.id == m.EmployeeAssignment.restaurant_id)
         .join(m.RestaurantLocation, (m.RestaurantLocation.restaurant_id == m.Restaurant.id)
               & (m.RestaurantLocation.location_id == site_id)
               & m.RestaurantLocation.valid_to.is_(None))
         .join(m.RestaurantRole, m.RestaurantRole.id == m.EmployeeAssignment.restaurant_role_id)
         .join(m.OperationalArea, m.OperationalArea.id == m.EmployeeAssignment.operational_area_id)
         .outerjoin(m.RegistryRoleDepartment, (m.RegistryRoleDepartment.restaurant_role_id == m.RestaurantRole.id)
                    & m.RegistryRoleDepartment.valid_to.is_(None))
         .outerjoin(m.RegistryDepartment, m.RegistryDepartment.id == m.RegistryRoleDepartment.department_id)
         .where(m.EmployeeAssignment.valid_from <= now,
                or_(m.EmployeeAssignment.valid_to.is_(None), m.EmployeeAssignment.valid_to > now),
                or_(m.EmployeeAssignment.location_id == site_id,
                    m.EmployeeAssignment.location_id.is_(None))))
    for employee, title, dep_code, dep_name, area_name in db.execute(q):
        if employee in matches:
            continue
        area = _department(dep_code, dep_name, area_name)
        if area is None and _rank(title, "FOH") in (0, 1):
            area = "BOTH"
        if area:
            matches.setdefault(employee, []).append((title, area))
    return matches


def _tenure_dates(db, employee_ids):
    """Earliest imported Clover Shift.clock_in only, across RF locations.

    Calendar date is interpreted in each restaurant's Florida timezone.
    This is a first recorded attendance date, NOT a verified hire date.
    Neither Employee.source_created_at nor CompanyMembership is consulted.
    """
    ids = list(employee_ids)
    if not ids:
        return {}
    observed = db.execute(
        select(m.Shift.employee_id, func.min(m.Shift.clock_in))
        .where(m.Shift.employee_id.in_(ids), m.Shift.clock_in.is_not(None))
        .group_by(m.Shift.employee_id)
    )
    dates = {}
    for employee_id, clock_in in observed:
        if clock_in is None:
            continue
        if clock_in.tzinfo is None:
            # Canonical timestamps are stored in UTC. SQLite tests may
            # return naive UTC values; explicitly interpret them as UTC.
            clock_in = clock_in.replace(tzinfo=timezone.utc)
        dates[employee_id] = clock_in.astimezone(TZ).date()
    return dates


def roster_for_area(db, site_info, area):
    options = directory.employee_options(db, location_ids=[site_info["location_id"]])
    role_map = _all_site_roles(db, site_info)
    tenure = _tenure_dates(db, (p.id for p in options))
    result = []
    unknown = 0
    groups = FOH_GRADES if area == "FOH" else BOH_GRADES
    for employee in options:
        role_candidates = [(title, _rank(title, area)) for title, department
                           in role_map.get(employee.id, [])
                           if department in (area, "BOTH")]
        if not role_candidates:
            # Employees assigned to the OTHER department are not unclassified.
            if not role_map.get(employee.id):
                unknown += 1
            continue
        title, rank = min(role_candidates, key=lambda row: (row[1], row[0].casefold()))
        name = employee.display_name or f"Employee {employee.id}"
        words = name.split()
        initials = "".join(w[0] for w in (words[:1] + words[-1:] if len(words)>1 else words)).upper()
        started = tenure.get(employee.id)
        result.append(dict(id=employee.id, name=name, initials=initials,
                           role=title, grade=groups[rank],
                           rank=rank, seniority=started.isoformat() if started else None,
                           sort_date=started.isoformat() if started else "9999-12-31"))
    # Grade first; earliest recorded Shift.clock_in calendar day next.
    # At the same calendar date, ignore the hour and sort alphabetically.
    # Employees with no imported Shift go last within their grade.
    result.sort(key=lambda p: (p["rank"], p["sort_date"], p["name"].casefold(), p["id"]))
    for p in result:
        p.pop("sort_date")
    return result, unknown


def _allowed_areas_for_site(db, account, site_info, staging_uat_control=False):
    """Authorized SHIFT Domain + verified Registry company and role area.

    SHIFT is an independently grantable Registry module. Company memberships
    isolate WP and MD, and the actual role assignments scope FOH/BOH. A role's
    SHIFT grant applies only to the department of that role, not to unrelated
    roles held by the same person. A direct SHIFT grant still requires a
    verified active role in the target company. Owner/admin keep their
    existing unrestricted management access; no MANAGEMENT grant substitutes
    for an explicit SHIFT permission for other accounts.
    """
    from rfone_data_store import access_profiles as profiles
    if account.is_owner or account.is_admin:
        return list(AREAS)
    company_id = site_info.get("company_id")
    if company_id is None or company_id not in profiles.company_ids_for_account(db, account.id):
        return []
    grant = profiles.effective_permissions(db, account.id, company_id=company_id).get("SHIFT")
    if not grant or grant.get("scope") != "ALL":
        return []

    direct_shift = db.scalar(
        select(m.RFOneAccountDomainAccess.id).where(
            m.RFOneAccountDomainAccess.account_id == account.id,
            m.RFOneAccountDomainAccess.domain_code == "SHIFT",
            m.RFOneAccountDomainAccess.enabled.is_(True),
            m.RFOneAccountDomainAccess.scope == m.DOMAIN_ACCESS_SCOPE_ALL,
        ).limit(1)
    ) is not None
    who = directory.context_person_id(db, "RFONE_ACCOUNT", account.id)
    from rfone_data_store.access_profiles import CompanyMembership, RoleProfileAssignment, RolePermission
    now = datetime.now(ZoneInfo("UTC"))
    person_condition = CompanyMembership.account_id == account.id
    if who is not None:
        person_condition = or_(person_condition, CompanyMembership.employee_id == who)
    q = (
        select(m.RestaurantRole.name, m.RegistryDepartment.code,
               m.RegistryDepartment.name, m.OperationalArea.name,
               RolePermission.role_id)
        .select_from(CompanyMembership)
        .join(RoleProfileAssignment, RoleProfileAssignment.membership_id == CompanyMembership.id)
        .join(m.RestaurantRole, m.RestaurantRole.id == RoleProfileAssignment.role_id)
        .outerjoin(RolePermission, (RolePermission.role_id == m.RestaurantRole.id)
                   & (RolePermission.domain_code == "SHIFT")
                   & (RolePermission.scope == "ALL"))
        .outerjoin(m.RegistryRoleDepartment, (m.RegistryRoleDepartment.restaurant_role_id == m.RestaurantRole.id)
                   & m.RegistryRoleDepartment.valid_to.is_(None))
        .outerjoin(m.RegistryDepartment, (m.RegistryDepartment.id == m.RegistryRoleDepartment.department_id)
                   & m.RegistryDepartment.active.is_(True))
        .outerjoin(m.OperationalArea, m.OperationalArea.id == RoleProfileAssignment.area_id)
        .where(person_condition,
               CompanyMembership.company_id == company_id,
               CompanyMembership.valid_from <= now,
               or_(CompanyMembership.valid_to.is_(None), CompanyMembership.valid_to > now),
               RoleProfileAssignment.valid_from <= now,
               or_(RoleProfileAssignment.valid_to.is_(None), RoleProfileAssignment.valid_to > now),
               m.RestaurantRole.active.is_not(False))
    )
    allowed = set()
    for role_name, code, department, operational, role_has_shift in db.execute(q):
        if not direct_shift and role_has_shift is None:
            continue
        scope = _department(code, department, operational)
        if scope == "FOH":
            allowed.add("FOH")
        elif scope == "BOH":
            allowed.add("BOH")
        elif scope is None and _rank(role_name, "FOH") in (0, 1):
            # A company Manager/Owner role without an explicitly defined
            # operational area covers both front and back of house.
            allowed.update(AREAS)
    return sorted(allowed)


def forecast(orders):
    history = {}
    for stamp, gross, tips in orders:
        stamp = stamp.astimezone(TZ)
        slots = history.setdefault(stamp.date(), [[0,0] for _ in range(48)])
        bucket = slots[stamp.hour*2+stamp.minute//30]
        bucket[0] += gross or 0
        bucket[1] += tips or 0
    days = [sorted(d for d in history if d.weekday()==(4+j)%7)[-4:] for j in range(7)]
    return dict(dates=[[str(d) for d in group] for group in days],
                f=[[[round(sum(history[d][k][v] for d in group)/100/max(len(group),1),2)
                     for v in (0,1)] for k in range(48)] for group in days])


def _historical_site_forecast(db, location_id, end_date):
    """Prior 56 completed local business-calendar days, canonical Clover orders.

    These are projections, NOT live revenues, derived only from locked,
    non-test orders. Tips are summed from canonical payment tips per order.
    A missing day remains an unobserved/zero day; no synthetic transactions.
    """
    start_local = datetime.combine(end_date - timedelta(days=56),
                                   datetime.min.time(), tzinfo=TZ)
    end_local = datetime.combine(end_date, datetime.min.time(), tzinfo=TZ)
    rows = db.execute(text("""
        SELECT o.created_at AS stamp, o.total AS gross,
          COALESCE((
            SELECT SUM(pt.amount)
            FROM payments p
            JOIN payment_tips pt ON pt.payment_id = p.id
            WHERE p.order_id = o.id
          ), 0) AS tips
        FROM orders o
        WHERE o.location_id = :loc
          AND o.created_at >= :from_instant
          AND o.created_at < :to_instant
          AND o.state = 'locked'
          AND (o.test_mode IS NULL OR o.test_mode = false)
          AND o.total IS NOT NULL
        ORDER BY o.created_at, o.id
    """), {
        "loc": location_id,
        "from_instant": start_local.astimezone(timezone.utc),
        "to_instant": end_local.astimezone(timezone.utc),
    })
    def valid_rows():
        for stamp, gross, tips in rows:
            if stamp is None:
                continue
            # Raw SQL timestamps are datetime in PostgreSQL. Disposable
            # SQLite test fixtures may return ISO-formatted strings.
            if isinstance(stamp, str):
                stamp = datetime.fromisoformat(stamp)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            yield stamp, gross, tips

    return forecast(valid_rows())


def load_site(db, site, start, audit=False, *, location_id=None):
    today = datetime.now(TZ).date()
    if location_id is None:
        from compensation_routes import _site_code, _sites
        loc = sorted({location.id for _, location in _sites(db)
                      if _site_code(location.name) == "RF" + site})
    else:
        loc = [location_id]
    if len(loc) != 1:
        abort(409, "Check the Registry location for " + site)
    staff = directory.employee_options(db, location_ids=loc)
    ids = [p.id for p in staff]
    emails = dict(db.execute(select(m.Employee.id, m.Employee.email)
                             .where(m.Employee.id.in_(ids))).all()) if ids else {}
    # Do not query staging_shift_30_v1: it is not a production table.
    # Include only full days preceding the planning or current date.
    history_end = min(start, today)
    prediction = _historical_site_forecast(db, loc[0], history_end)
    return dict(site=site, start=str(start), ids=ids,
                names=[p.display_name or str(p.id) for p in staff],
                mail=[emails.get(i) or "" for i in ids],
                s=[[] for _ in ids], goals=[], tipGoals=[],
                budget=200, cap=150, sent={}, **prediction)


def authorized_sites(db, account):
    """Fail closed: map an authorized Registry company to its actual Location."""
    if account is None or account.status != "ACTIVE":
        return {}
    from compensation_routes import _sites, _site_code
    from rfone_data_store import access_profiles as profiles
    company_ids = profiles.company_ids_for_account(db, account.id)
    staging_uat_control = False  # Production has no test identity exception.
    contexts = list(db.scalars(select(profiles.CompanyContext).where(
        profiles.CompanyContext.active.is_(True),
        profiles.CompanyContext.kind == "COMPANY",
        profiles.CompanyContext.legal_entity_id.is_not(None))))
    by_entity = {}
    for company in contexts:
        by_entity.setdefault(company.legal_entity_id, []).append(company)
    output = {}
    for entity_id, loc in _sites(db):
        code = _site_code(loc.name)
        if code not in ("RFWP", "RFMD"):
            continue
        key = code[2:]
        matches = by_entity.get(entity_id, [])
        if key in output:
            continue
        # A non-owner needs an unambiguous, active Registry company and
        # an explicit SHIFT permission in that company's effective profile.
        if len(matches) != 1:
            continue
        company = matches[0]
        if not (account.is_owner or account.is_admin):
            if company.id not in company_ids:
                continue
            grant = profiles.effective_permissions(db, account.id, company_id=company.id).get("SHIFT")
            if not grant or grant.get("scope") != "ALL":
                continue
        output[key] = {"site": key, "name": SITES[key],
                       "location_id": loc.id, "company_id": company.id}
    # Area visibility is derived server-side for each authorized location.
    for item in output.values():
        item["areas"] = _allowed_areas_for_site(db, account, item, staging_uat_control)
    return {site: info for site, info in output.items() if info["areas"]}


def home_html(sites):
    """Only the server-authorized locations produce navigation choices."""
    from html import escape
    from urllib.parse import quote
    cards = []
    for site in sites.values():
        code = quote(site["site"], safe="")
        label = escape(site["name"])
        for area in site["areas"]:
            cards.append(
                '<a class="site-card" href="/management/shift?site=' + code + '&area=' + area + '">'
                '<span class="site-label">' + area + ' · AUTHORIZED LOCATION</span><strong>' + label + '</strong>'
                '<span class="site-detail">Hours and Gantt · ' + escape(AREAS[area]) + '</span>'
                '<span class="site-link">Open ' + area + ' →</span></a>')
    picker = ''.join('<option value="' + escape(v["site"]) + '">' +
                     escape(v["name"]) + '</option>' for v in sites.values())
    page = Path(__file__).with_name("rf_shift_home.html").read_text(encoding="utf8")
    # Render through the existing RF-One shell, then insert only escaped,
    # server-authorized links; untrusted names never become Jinja source.
    return (render_template_string(page)
            .replace("AUTHORIZED_SITES_CARDS", ''.join(cards))
            .replace("AUTHORIZED_SITES_OPTIONS", picker))


def register_production(app, *, SessionFactory, require_login, load_current_account):
    """Install only the approved authenticated Shift GET route.

    Not registered when a staging instance imports this module for testing.
    Never installs temporary invitation tokens, auto-login or data writes.
    """
    if "rf_shift" in app.view_functions:
        return

    @app.get("/management/shift")
    @require_login
    def rf_shift():
        with SessionFactory() as db:
            account = load_current_account(db)
            sites = authorized_sites(db, account)
            if not sites:
                abort(403)
            selected_site = request.args.get("site")
            if selected_site is None:
                return home_html(sites), 200, {
                    "Cache-Control": "private, no-store",
                    "X-Content-Type-Options": "nosniff",
                }
            site = selected_site.upper()
            if site not in SITES:
                abort(400)
            if site not in sites:
                abort(403)
            area = request.args.get("area", "FOH").upper()
            if area not in AREAS:
                abort(400)
            if area not in sites[site]["areas"]:
                abort(403)
            today = datetime.now(TZ).date()
            try:
                start = (date.fromisoformat(request.args["start"])
                         if "start" in request.args
                         else today + timedelta(days=(4-today.weekday()) % 7))
            except ValueError:
                abort(400)
            if start.weekday() != 4 or start.year not in range(2020, 2100):
                abort(400)
            data = load_site(db, site, start,
                             location_id=sites[site]["location_id"])
            data["account"] = account.id
            data["area"] = area
            data["area_name"] = AREAS[area]
            data["windows"] = site_day_windows(db, sites[site]["location_id"])
            data["roster"], data["unmapped_count"] = roster_for_area(
                db, sites[site], area)
            central = shift_storage.current(db, sites[site]["location_id"], area, start)
            data["server_version"] = central.version if central else None
            data["server_status"] = central.status if central else None
            data["server_snapshot"] = central.snapshot if central else None
            allowed = [
                {"code": info["site"], "name": info["name"], "areas": info["areas"]}
                for info in sites.values()
            ]
        html = Path(__file__).with_name("rf_shift.html").read_text(encoding="utf8")
        # The Shift page now inherits RF-One base.html (logo, navigation,
        # typography and standard olive controls). Keep the exact route,
        # script and localStorage keys so existing drafts remain accessible.
        return (render_template_string(html).replace("SITE_TITLE", SITES[site])
                    .replace("ALLOWED_SITES_JSON",
                             json.dumps(allowed).replace("<", "\\u003c"))
                    .replace("SHIFT_JSON",
                             json.dumps(data).replace("<", "\\u003c"))), 200, {
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        }


    @app.post("/management/shift/schedule")
    @require_login
    def rf_shift_save_schedule():
        from auth import require_csrf
        require_csrf()
        # Keep payload in a bounded form field so the existing CSRF guard
        # applies without any duplicate/custom authentication mechanism.
        raw=request.form.get("snapshot","")
        if len(raw)>300000:
            return jsonify(error="Weekly schedule is too large."),413
        site=request.form.get("site","").upper()
        area=request.form.get("area","").upper()
        raw_start=request.form.get("start","")
        action=request.form.get("action","")
        expected_raw=request.form.get("expected_version","")
        try:
            start=date.fromisoformat(raw_start)
            if start.weekday()!=4 or start.year not in range(2020,2100):
                raise ValueError
            expected=int(expected_raw) if expected_raw else None
            if expected is not None and expected < 1:raise ValueError
        except (TypeError,ValueError):
            return jsonify(error="Invalid Shift week or expected version."),400
        if site not in SITES or area not in AREAS:
            return jsonify(error="Invalid location or department."),400
        if action not in ("SAVE_DRAFT","CONSOLIDATE"):
            return jsonify(error="Invalid Shift save operation."),400
        try:
            raw_schedule=json.loads(raw)
        except (ValueError,TypeError):
            return jsonify(error="Invalid Shift schedule data."),400
        with SessionFactory() as db:
            account=load_current_account(db)
            scopes=authorized_sites(db,account)
            if site not in scopes or area not in scopes[site]["areas"]:
                abort(403)
            location_id=scopes[site]["location_id"]
            allowed,unknown=roster_for_area(db,scopes[site],area)
            try:
                snapshot=shift_storage.validate_snapshot(raw_schedule,[p["id"] for p in allowed])
                saved=shift_storage.save(db,location_id=location_id,area=area,
                    week_start=start,actor_id=account.id,expected_version=expected,
                    snapshot=snapshot,action=action)
                version,status=saved.version,saved.status
                db.commit()
            except shift_storage.ShiftConflict as exc:
                db.rollback()
                return jsonify(error=str(exc),conflict=True),409
            except shift_storage.ShiftInputError as exc:
                db.rollback()
                return jsonify(error=str(exc)),400
            except IntegrityError:
                db.rollback()
                return jsonify(error="The schedule changed. Reload to continue.",conflict=True),409
        return jsonify(version=version,status=status,
                       message=("Schedule consolidated in RF-One." if action=="CONSOLIDATE"
                                else "Draft saved in RF-One.")),200,{"Cache-Control":"no-store"}
