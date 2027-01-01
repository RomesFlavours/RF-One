"""RF1W staging planner. No writes to Clover, Registry or payroll."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
import json, re
from flask import request, abort
from sqlalchemy import select, text
from rfone_data_store import employee_directory as directory, models as m

TZ = ZoneInfo("America/New_York")
SITES = {"WP":"Winter Park", "MD":"Mount Dora"}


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
                           "location_id": loc.id, "company_id": None}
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
    return output


def home_html(sites):
    """Only the server-authorized locations produce navigation choices."""
    from html import escape
    from urllib.parse import quote
    cards = []
    for site in sites.values():
        code = quote(site["site"], safe="")
        label = escape(site["name"])
        cards.append(
            '<a class="site-card" href="/management/shift?site=' + code + '">'
            '<span class="site-label">SEDE AUTORIZZATA</span><strong>' + label + '</strong>'
            '<span class="site-detail">Pianifica la settimana · Gantt · previsione incassi e tips</span>'
            '<span class="site-link">Apri turni →</span></a>')
    picker = ''.join('<option value="' + escape(v["site"]) + '">' +
                     escape(v["name"]) + '</option>' for v in sites.values())
    page = Path(__file__).with_name("rf_shift_home.html").read_text(encoding="utf8")
    return (page.replace("AUTHORIZED_SITES_CARDS", ''.join(cards))
                .replace("AUTHORIZED_SITES_OPTIONS", picker))


def register(app, SessionFactory, require_admin, current_account_id):
    from auth import require_login, load_current_account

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
            allowed = [{"code": val["site"], "name": val["name"]} for val in sites.values()]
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
        except Exception as exc:
            logging.warning('SHIFT_CHECK %s failed %s',site,type(exc).__name__)
