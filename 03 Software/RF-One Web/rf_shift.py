"""RF1W staging planner. No writes to Clover, Registry or payroll."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
import json, re, os, time, hmac, hashlib
from flask import request, abort, session as flask_session, jsonify
from sqlalchemy import select, text, func, or_
from rfone_data_store import employee_directory as directory, models as m
from rf_shift_schedule import site_day_windows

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


def _allowed_areas_for_site(db, account, site_info, staging_uat_control):
    """Scope each active creator to both, FOH or BOH from verified Registry roles."""
    from rfone_data_store import access_profiles as profiles
    from rfone_data_store import rfone_web_session as access
    if account.is_owner or account.is_admin or staging_uat_control:
        return list(AREAS)
    company_id = site_info.get("company_id")
    if company_id is None or company_id not in profiles.company_ids_for_account(db, account.id):
        return []
    # A role without organizational authority never gains shift-planning access.
    # Check Management authority within THIS site's Registry company, never
    # a browser-selected company context or an unrelated global session.
    grant = profiles.effective_permissions(db, account.id, company_id=company_id).get("MANAGEMENT")
    if not grant or not (grant.get("scope") == "ALL" or
                         set(grant.get("items") or ()) & {"team", "control"}):
        return []
    who = directory.context_person_id(db, "RFONE_ACCOUNT", account.id)
    from rfone_data_store.access_profiles import CompanyMembership, RoleProfileAssignment
    now = datetime.now(ZoneInfo("UTC"))
    condition = (CompanyMembership.account_id == account.id)
    if who is not None:
        condition = or_(condition, CompanyMembership.employee_id == who)
    query = (select(m.RestaurantRole.name, m.RegistryDepartment.code,
                    m.RegistryDepartment.name, m.OperationalArea.name)
             .select_from(CompanyMembership)
             .join(RoleProfileAssignment, RoleProfileAssignment.membership_id == CompanyMembership.id)
             .join(m.RestaurantRole, m.RestaurantRole.id == RoleProfileAssignment.role_id)
             .outerjoin(m.RegistryRoleDepartment, (m.RegistryRoleDepartment.restaurant_role_id == m.RestaurantRole.id)
                        & m.RegistryRoleDepartment.valid_to.is_(None))
             .outerjoin(m.RegistryDepartment, m.RegistryDepartment.id == m.RegistryRoleDepartment.department_id)
             .outerjoin(m.OperationalArea, m.OperationalArea.id == RoleProfileAssignment.area_id)
             .where(condition, CompanyMembership.company_id == company_id,
                    CompanyMembership.valid_from <= now,
                    or_(CompanyMembership.valid_to.is_(None), CompanyMembership.valid_to > now),
                    RoleProfileAssignment.valid_from <= now,
                    or_(RoleProfileAssignment.valid_to.is_(None), RoleProfileAssignment.valid_to > now)))
    allowed = set()
    for name, code, department, operational in db.execute(query):
        if _rank(name, "FOH") not in (0,1,2):
            continue
        scope = _department(code, department, operational)
        if scope is None and _rank(name,"FOH") in (0,1):
            allowed.update(AREAS)
        elif scope == "FOH":
            allowed.add("FOH")
        elif scope == "BOH":
            allowed.add("BOH")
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


def load_site(db, site, start, audit=False, *, location_id=None):
    today = datetime.now(TZ).date()
    if location_id is None:
        from compensation_routes import _site_code, _sites
        loc = sorted({location.id for _, location in _sites(db)
                      if _site_code(location.name) == "RF"+site})
    else:
        loc = [location_id]
    if len(loc) != 1:
        abort(409, "Verificare la sede Registry per "+site)
    staff = directory.employee_options(db,location_ids=loc)
    ids = [p.id for p in staff]
    emails = dict(db.execute(select(m.Employee.id,m.Employee.email).where(m.Employee.id.in_(ids))).all())
    end=min(start,today)
    # Imported half-hour facts only. Never read a production database from staging.
    facts=db.execute(text("""
        SELECT day,k,gross,tips FROM staging_shift_30_v1
        WHERE loc=:loc AND day<:end AND day>=:cutoff
        ORDER BY day,k
    """),dict(loc=loc[0],end=end,cutoff=end-timedelta(days=56)))
    values=((datetime.combine(day,datetime.min.time(),tzinfo=TZ)+timedelta(minutes=k*30),
             gross,tips) for day,k,gross,tips in facts)
    return dict(site=site,start=str(start),ids=ids,names=[p.display_name or str(p.id) for p in staff],
                mail=[emails[i] or '' for i in ids],s=[[] for _ in ids],goals=[],tipGoals=[],
                budget=200,cap=150,sent={},**forecast(values))



def authorized_sites(db, account):
    """Fail closed: map an authorized Registry company to its actual Location."""
    if account is None or account.status != "ACTIVE":
        return {}
    from compensation_routes import _sites, _site_code
    from rfone_data_store import access_profiles as profiles
    company_ids = profiles.company_ids_for_account(db, account.id)
    from rfone_data_store import rfone_web_session as access
    import os
    # Staging's dedicated test owner has Management-Control permission but,
    # deliberately, is not a real corporate owner or Registry employee.
    # A UAT authorization must never become a production rule.
    staging_uat_control = (
        os.environ.get("RFONE_STAGING_WORLD_MODE") == "1"
        and os.environ.get("RFONE_STAGING_MODE") == "management"
        and account.username == "stage-owner"
        and access.account_may_use_domain_item(db, account, "MANAGEMENT", "control")
        and access.account_is_domain_admin(db, account, "MANAGEMENT")
    )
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
        # Dedicated UAT owner: grant WP/MD only after Management-Control
        # authorization, without creating fake Registry membership.
        if staging_uat_control:
            output[key] = {"site": key, "name": SITES[key],
                           "location_id": loc.id, "company_id": matches[0].id if len(matches) == 1 else None}
            continue
        # Regular accounts always require an unambiguous Registry company.
        if len(matches) != 1:
            continue
        company = matches[0]
        if not (account.is_owner or account.is_admin):
            if company.id not in company_ids:
                continue
            grant = profiles.effective_permissions(db, account.id, company_id=company.id).get("MANAGEMENT")
            if not grant or not (grant.get("scope") == "ALL" or
                                 set(grant.get("items") or ()) & {"team", "control"}):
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
                '<span class="site-label">' + area + ' · SEDE AUTORIZZATA</span><strong>' + label + '</strong>'
                '<span class="site-detail">Orari e Gantt · ' + escape(AREAS[area]) + '</span>'
                '<span class="site-link">Apri ' + area + ' →</span></a>')
    picker = ''.join('<option value="' + escape(v["site"]) + '">' +
                     escape(v["name"]) + '</option>' for v in sites.values())
    page = Path(__file__).with_name("rf_shift_home.html").read_text(encoding="utf8")
    return (page.replace("AUTHORIZED_SITES_CARDS", ''.join(cards))
                .replace("AUTHORIZED_SITES_OPTIONS", picker))


def register(app, SessionFactory, require_admin, current_account_id):
    from auth import require_login, load_current_account, log_in, log_out
    from rfone_data_store import rfone_web_session as access

    def _invite_scope():
        return (os.environ.get("RFONE_STAGING_WORLD_MODE") == "1"
                and os.environ.get("RFONE_STAGING_MODE") == "management"
                and "staging" in os.environ.get("RFONE_STAGING_DB_HOST","").lower()
                and os.environ.get("RFONE_SHIFT_INVITE_ENABLED") == "1")

    @app.before_request
    def _restrict_shift_invite_session():
        """Invited browser can only read Shift, never other RF-One pages or methods."""
        # Permit a fresh invite in an already invited browser. Otherwise a
        # previous successful login traps the next invite link behind HTTP 403.
        if request.path == "/management/shift/invite" and request.method in ("GET", "HEAD", "POST"):
            return None
        if not flask_session.get("rfone_shift_invited"):
            return None
        if not _invite_scope() or time.time() >= float(flask_session.get("rfone_shift_invite_until", 0)):
            log_out()
            abort(401)
        if request.path not in {"/management/shift", "/logout"} or request.method not in {"GET","HEAD"}:
            abort(403)
        return None

    @app.route('/management/shift/invite', methods=['GET','POST'])
    def rf_shift_invite():
        """Staging-only passwordless, expiring, isolated Shift preview link."""
        if not _invite_scope():
            abort(404)
        expires = int(os.environ.get("RFONE_SHIFT_INVITE_EXPIRES", "0"))
        if time.time() >= expires:
            abort(410, "Il link temporaneo per Shift è scaduto.")
        if request.method == "GET":
            html = """<!doctype html><html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>RF-One Shift | Accesso staging</title>
<style>body{font:16px system-ui;background:#f4f7f8;color:#143748;margin:0;display:grid;place-items:center;min-height:100vh}
article{max-width:440px;border:1px solid #dbe5e7;border-radius:16px;background:white;padding:30px}
h1{margin-top:0;font-size:26px}p{line-height:1.5;color:#516979}</style></head><body>
<article><h1>RF-One / Shift</h1><p id="status">Accesso diretto allo staging...</p></article>
<script>
(async()=>{
const token=decodeURIComponent(window.location.hash.slice(1));
window.history.replaceState(null,'',window.location.pathname);
if(!token){document.getElementById('status').textContent='Link incompleto.';return;}
try{
const res=await fetch('/management/shift/invite',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token}),credentials:'same-origin',cache:'no-store'});
if(!res.ok){document.getElementById('status').textContent='Link non valido o scaduto ('+res.status+').';return;}
window.location.replace('/management/shift');
}catch(e){document.getElementById('status').textContent='Impossibile completare l’accesso.';}
})();
</script></body></html>"""
            return html, 200, {"Cache-Control":"no-store", "Referrer-Policy":"no-referrer", "X-Content-Type-Options":"nosniff"}
        data = request.get_json(silent=True) or {}
        token = data.get("token","")
        expected = os.environ.get("RFONE_SHIFT_INVITE_SHA256","")
        if not isinstance(token,str) or len(token)>256 or not expected or not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), expected):
            abort(403)
        with SessionFactory() as db:
            account = db.scalar(select(m.RFOneAccount).where(m.RFOneAccount.username == "stage-owner"))
            if (account is None or account.status != "ACTIVE"
                or not access.account_is_domain_admin(db, account, "MANAGEMENT")
                or not access.account_may_use_domain_item(db, account, "MANAGEMENT", "control")
                or not authorized_sites(db, account)):
                abort(403)
            account_id, version = account.id, account.session_version
        log_in(account_id, version)
        flask_session["rfone_shift_invited"] = True
        flask_session["rfone_shift_invite_until"] = min(time.time()+60*60, expires+60*60)
        return jsonify(ok=True), 200, {"Cache-Control":"no-store"}


    @app.get('/management/shift')
    @require_login
    def rf_shift():
        with SessionFactory() as db:
            account = load_current_account(db)
            sites = authorized_sites(db, account)
            if not sites:
                abort(403)
            raw_site = request.args.get('site')
            if raw_site is None:
                return home_html(sites), 200, {'Cache-Control':'private, no-store',
                                               'X-Content-Type-Options':'nosniff'}
            site = raw_site.upper()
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
                start = (date.fromisoformat(request.args['start']) if 'start' in request.args
                         else today + timedelta(days=(4-today.weekday())%7))
            except ValueError:
                abort(400)
            if start.weekday() != 4 or start.year not in range(2020, 2100):
                abort(400)
            data = load_site(db, site, start, location_id=sites[site]["location_id"])
            data['account'] = account.id
            data['area'] = area
            data['area_name'] = AREAS[area]
            # Single authoritative schedule shared by FOH and BOH.
            # The canonical hours belong to Legal Entity > Locations, not Shift.
            data['windows'] = site_day_windows(db, sites[site]['location_id'])
            data['roster'], data['unmapped_count'] = roster_for_area(db, sites[site], area)
            allowed = [{"code": val["site"], "name": val["name"], "areas": val["areas"]}
                       for val in sites.values()]
        html = Path(__file__).with_name('rf_shift.html').read_text(encoding='utf8')
        return (html.replace('SITE_TITLE', SITES[site])
                    .replace('ALLOWED_SITES_JSON', json.dumps(allowed).replace('<', '\\u003c'))
                    .replace('SHIFT_JSON', json.dumps(data).replace('<', '\\u003c'))), 200, {
                        'Cache-Control':'private, no-store', 'X-Content-Type-Options':'nosniff'}

def staging_check(SessionFactory):
    import logging
    for site in SITES:
        try:
            with SessionFactory() as db:
                data=load_site(db,site,datetime.now(TZ).date(),audit=True)
                logging.warning('SHIFT_CHECK %s staff=%d days=%d gross_slots=%d tip_slots=%d',
                    site,len(data['ids']),sum(map(len,data['dates'])),
                    sum(g>0 for day in data['f'] for g,t in day),
                    sum(t>0 for day in data['f'] for g,t in day))
                from compensation_routes import _sites, _site_code
                from rfone_data_store import access_profiles as profiles
                matching = [(entity, loc) for entity, loc in _sites(db)
                            if _site_code(loc.name) == "RF" + site]
                if len(matching) == 1:
                    entity, location = matching[0]
                    companies = list(db.scalars(select(profiles.CompanyContext).where(
                        profiles.CompanyContext.legal_entity_id == entity,
                        profiles.CompanyContext.active.is_(True),
                        profiles.CompanyContext.kind == "COMPANY")))
                    info = {"location_id": location.id,
                            "company_id": companies[0].id if len(companies) == 1 else None}
                    for area in AREAS:
                        roster, missing = roster_for_area(db, info, area)
                        logging.warning('SHIFT_AREA_CHECK %s %s mapped=%d incomplete=%d',
                                        site, area, len(roster), missing)
                    day_windows=site_day_windows(db, location.id)
                    logging.warning('SHIFT_LOCATION_HOURS %s configured=%d provisional=%d closed=%d',
                                    site, sum(bool(x["configured"]) for x in day_windows),
                                    sum(bool(x["provisional"]) for x in day_windows),
                                    sum(bool(x["closed"]) for x in day_windows))
        except Exception as exc:
            logging.warning('SHIFT_CHECK %s failed %s',site,type(exc).__name__)
