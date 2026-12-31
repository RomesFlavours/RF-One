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


def load_site(db, site, start, audit=False):
    today = datetime.now(TZ).date()
    from compensation_routes import _site_code, _sites
    loc = sorted({location.id for _, location in _sites(db)
                  if _site_code(location.name) == "RF"+site})
    if len(loc)!=1:
        abort(409, "Verificare la sede Registry per "+site)
    staff = directory.employee_options(db,location_ids=loc)
    ids = [p.id for p in staff]
    emails = dict(db.execute(select(m.Employee.id,m.Employee.email).where(m.Employee.id.in_(ids))).all())
    O,P,T = m.Order,m.Payment,m.PaymentTip
    end = datetime.combine(min(start,today),datetime.min.time(),tzinfo=TZ)
    stamp = func.coalesce(O.client_created_at,O.created_at)
    paid = func.upper(func.coalesce(O.payment_state,'' )).in_(['PAID','PARTIALLY_REFUNDED','PARTIAL_REFUND','CLOSED'])
    success = func.upper(func.coalesce(P.result,'' )).in_(['SUCCESS','SUCCEEDED','APPROVED','COMPLETED'])
    valid = (O.location_id.in_(loc), O.test_mode.is_not(True), O.total>0, stamp<end,
             func.upper(func.coalesce(O.state,'' )).notin_(['VOID','VOIDED','DELETED','CANCELED','CANCELLED']),
             func.upper(func.coalesce(O.payment_state,'' )).notin_(['REFUNDED','VOIDED','VOID','OPEN','UNPAID']))
    latest = db.scalar(select(func.max(stamp)).where(*valid))
    cutoff = (latest or end)-timedelta(days=56)
    query = (select(stamp,O.total,func.sum(T.amount)).select_from(O)
        .outerjoin(P,(P.order_id==O.id)&(success | (P.result.is_(None) & paid)))
        .outerjoin(T,T.payment_id==P.id)
        .where(*valid, stamp>=cutoff, paid | P.id.is_not(None))
        .group_by(O.id,O.total,stamp))
    import logging
    if audit: logging.warning("SHIFT_SOURCE %s last=%s orders=%s payments=%s",site,latest,
        db.execute(select(O.payment_state,func.count()).where(O.location_id.in_(loc)).group_by(O.payment_state).limit(6)).all(),
        db.execute(select(P.result,func.count()).join(O,O.id==P.order_id).where(O.location_id.in_(loc)).group_by(P.result).limit(6)).all())
    return dict(site=site,start=str(start),ids=ids,names=[p.display_name or str(p.id) for p in staff],
                mail=[emails[i] or '' for i in ids],s=[[] for _ in ids],goals=[],tipGoals=[],
                budget=200,cap=150,sent={},**forecast(db.execute(query)))


def register(app, SessionFactory, require_admin, current_account_id):
    @app.get('/management/shift')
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
                data=load_site(db,site,datetime.now(TZ).date(),audit=True)
                logging.warning('SHIFT_CHECK %s staff=%d days=%d gross_slots=%d tip_slots=%d',
                    site,len(data['ids']),sum(map(len,data['dates'])),
                    sum(g>0 for day in data['f'] for g,t in day),
                    sum(t>0 for day in data['f'] for g,t in day))
        except Exception as exc:
            logging.warning('SHIFT_CHECK %s failed %s',site,type(exc).__name__)
