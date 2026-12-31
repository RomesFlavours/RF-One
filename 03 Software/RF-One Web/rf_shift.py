"""RF1W staging planner. No writes to Clover, Registry or payroll."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
import json, re
from flask import request, abort
from sqlalchemy import select, func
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


def load_site(db, site, start):
    today = datetime.now(TZ).date()
    locations = db.execute(select(m.Location.id,m.Location.name,m.Merchant.name)
        .join(m.Merchant,m.Merchant.id==m.Location.merchant_id)
        .where(m.Location.active.is_(True))).all()
    def matches(name):
        value = re.sub('[^a-z0-9]', '', (name or '').lower())
        return SITES[site].lower().replace(' ','') in value or value in (site.lower(),'rf'+site.lower())
    loc = [i for i,n,_ in locations if matches(n)]
    if not loc:
        loc = [i for i,_,n in locations if matches(n)]
    if len(loc)!=1:
        abort(409, "Verificare la sede Registry per "+site)
    staff = directory.employee_options(db,location_ids=loc)
    ids = [p.id for p in staff]
    emails = dict(db.execute(select(m.Employee.id,m.Employee.email).where(m.Employee.id.in_(ids))).all())
    O,P,T = m.Order,m.Payment,m.PaymentTip
    end = datetime.combine(min(start,today),datetime.min.time(),tzinfo=TZ)
    stamp = func.coalesce(O.client_created_at,O.created_at)
    query = (select(stamp,O.total,func.sum(T.amount)).select_from(O)
        .join(P,(P.order_id==O.id)&(func.upper(P.result)=='SUCCESS'))
        .outerjoin(T,T.payment_id==P.id)
        .where(O.location_id.in_(loc), O.test_mode.is_not(True), O.total>0,
               stamp>=end-timedelta(days=56), stamp<end,
               func.upper(func.coalesce(O.payment_state,'' )).notin_(['REFUNDED','VOIDED','VOID']))
        .group_by(O.id,O.total,stamp))
    return dict(site=site,start=str(start),ids=ids,names=[p.display_name or str(p.id) for p in staff],
                mail=[emails[i] or '' for i in ids],s=[[] for _ in ids],goals=[],tipGoals=[],
                budget=200,cap=150,sent={},**forecast(db.execute(query)))


def register(app, SessionFactory, require_admin, current_account_id):
    @app.get('/restaurant/shift')
    @require_admin
    def rf_shift():
        site=request.args.get('site','WP').upper()
        if site not in SITES:
            abort(400)
        today=datetime.now(TZ).date()
        try:
            start=date.fromisoformat(request.args['start']) if 'start' in request.args else today+timedelta(days=(4-today.weekday())%7)
        except ValueError:
            abort(400)
        if start.weekday()!=4 or start.year not in range(2020,2100):
            abort(400)
        with SessionFactory() as db:
            data=load_site(db,site,start)
        data['account']=current_account_id()
        html=Path(__file__).with_name('rf_shift.html').read_text(encoding='utf8')
        return html.replace('SITE_TITLE',SITES[site]).replace('SHIFT_JSON',json.dumps(data).replace('<','\\u003c')),200,{'Cache-Control':'private, no-store'}


def staging_check(SessionFactory):
    import logging
    for site in SITES:
        try:
            with SessionFactory() as db:
                data=load_site(db,site,datetime.now(TZ).date())
                logging.warning('SHIFT_CHECK %s staff=%d days=%d gross_slots=%d tip_slots=%d',
                    site,len(data['ids']),sum(map(len,data['dates'])),
                    sum(g>0 for day in data['f'] for g,t in day),
                    sum(t>0 for day in data['f'] for g,t in day))
        except Exception as exc:
            logging.warning('SHIFT_CHECK %s failed %s',site,type(exc).__name__)
