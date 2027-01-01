"""Staging payables. Source snapshots are read only. Simulation cannot send money."""
import hashlib,json,os,re,time
from datetime import date,timedelta,datetime,timezone
from zoneinfo import ZoneInfo
from decimal import Decimal,InvalidOperation
from uuid import uuid4
from collections import Counter
from sqlalchemy import text
from flask import request,abort,redirect,render_template,make_response
from bank_projection import key
import returns

def today():
    return datetime.now(ZoneInfo('America/New_York')).date()

def allowed(user):
    return user.is_owner and bool(getattr(user,"username",None)) and all(user.username.lower()==os.getenv(k,'').strip().lower() and user.username
        for k in ('RFONE_STAGING_BANK_ALLOWED','RFONE_STAGING_PURCHASING_ALLOWED'))

def load():
    import boto3
    from botocore.config import Config
    s=boto3.client('s3',region_name='us-east-1',config=Config(connect_timeout=3,read_timeout=6,retries={'max_attempts':1}))
    def read(k):
        obj=s.get_object(Bucket='rfone-staging-build-418674484214-us-east-1',Key='treasury-uat/projected/'+k+'.json')
        return json.loads(obj['Body'].read())
    a,b=read('invoices'),read('bank')
    if any(not -30<=time.time()-x['at']<=900 for x in (a,b)):
        raise ValueError('Source refresh overdue')
    return a['rows'],b['rows'],min(a['at'],b['at'])

def example():
    rows=[]; moves=[]
    for site in ['WP','MD']:
        for k,total in enumerate([12000,8000,4500,9000,6500,3000,7600,4200]):
            ref=site+'-'+str(k+1)
            r=dict(id=ref,version='1',company=site,entity=site,supplier='Demo Foods',vendor='demo',
                currency='USD',total=total,number=ref,issued=str(today()-timedelta(days=3)),due=str(today()+timedelta(days=4)),
                issues=[],terms='Net 7')
            if k==2:r['issues']=['Awaiting invoice verification']
            if k==3:r['issues']=['Review receiving / price difference']
            if k==4:r['issues']=['Automatic debit expected']
            rows.append(r)
            if k in [5,6,7]:
                moves.append(dict(id='TEST-'+ref,company=key(site),vendor=key(r['supplier']),ref=key(ref),
                    provider=None,cents=total if k!=6 else 2600,posted=str(today()),kind='CREDIT_CARD',definite=True))
                if k==7:moves.append(dict(moves[-1],id='SECOND-'+ref))
    return rows,moves

def start():
    return dict(orders=[],flags={},events=[],manual={},evidence={},tests=[])

def note(state,actor,action,details):
    state['events'].append([datetime.now(timezone.utc).isoformat(timespec='seconds'),actor,action,details])

def build(rows,moves,state):
    data={x['id']:dict(x,issues=list(x['issues']),paid=0,held=0,links=[],choices=[]) for x in rows}
    if len(data)!=len(rows):raise ValueError('Duplicate source records')
    counts=Counter((r['entity'],r['vendor'],key(r['number'])) for r in rows)
    refs=Counter((key(r['company']),key(r['supplier']),key(r['number'])) for r in rows)
    bank={m['id']:m for m in moves}
    if len(bank)!=len(moves):raise ValueError('Duplicate Bank evidence')
    used=set()
    def matches(r,m):
        return (m['company'] and m['vendor'] and m['company']==key(r['company']) and
            m['vendor']==key(r['supplier']) and r['currency']=='USD' and m['cents']>0 and
            m['kind'] in ('BANK_ACCOUNT','CREDIT_CARD'))
    def link(r,m,amt):
        used.add(m['id'])
        r['paid']+=amt
        r['links'].append((m['id'],amt,m['posted'],m['kind']))
    # Do not let a changed order claim an old movement or a second allocation.
    claimed=Counter(key(o['provider']) for o in state['orders'] if o.get('provider'))
    for order in state['orders']:
        items=[data.get(p['id']) for p in order['parts']]
        good=all(r and r['version']==p['version'] and r['entity']==order['entity'] and r['vendor']==order['vendor']
                 for r,p in zip(items,order['parts']))
        hits=[m for m in moves if good and m['id'] not in used and m['definite'] and
            matches(items[0],m) and m['kind']=='BANK_ACCOUNT' and m['cents']==order['total'] and
            m['posted']>=order['date'] and order.get('provider') and key(order['provider']) in (m['provider'],m['ref'])]
        if len(hits)==1 and claimed[key(order['provider'])]==1 and order.get('bank',hits[0]['id'])==hits[0]['id']:
            order['status']='RECONCILED'
            order['bank']=hits[0]['id']
            for r,p in zip(items,order['parts']):link(r,hits[0],p['cents'])
        else:
            order['status']=('REVIEW' if not good or len(hits)>1 or order.get('bank') else
                'SCHEDULED' if order['date']>str(today()) else 'AWAITING BANK')
            for r,p in zip(items,order['parts']):
                if r:r['held']+=p['cents']
    for r in data.values():
        uid=r['id']
        if counts[r['entity'],r['vendor'],key(r['number'])]>1 and r['number']:r['issues'].append('Duplicate invoice')
        hits=[m for m in moves if m['id'] not in used and matches(r,m) and r['number'] and
              m['ref']==key(r['number']) and r['issued'] and m['posted']>=r['issued']]
        total=r['total'] or 0
        if hits:
            exact=all(m['definite'] for m in hits) and refs[key(r['company']),key(r['supplier']),key(r['number'])]==1
            choice=state['manual'].get(uid)
            if choice:
                hits=[m for m in hits if m['id']==choice and m['definite']]
                if not hits:r['issues'].append('Selected evidence missing')
            if exact and len(hits)==1 and hits[0]['cents']<=total-r['paid'] and (
                    not r['held'] or hits[0]['id'] in state['evidence'].get(uid,[])):
                link(r,hits[0],hits[0]['cents'])
            else:
                r['issues'].append('Bank review required')
                if exact and not r['held']:
                    r['choices']=[m for m in hits if m['cents']<=total-r['paid']]
        old=state['evidence'].get(uid,[])
        actual=sorted([x[0] for x in r['links']])
        if not set(old).issubset(actual):r['issues'].append('Bank evidence changed')
        elif actual:state['evidence'][uid]=actual
        flag=state['flags'].get(uid)
        if flag and (flag['version']==r['version'] or flag['action']=='SUSPEND'):
            r['issues'].append(flag['action']+' · '+flag['reason'])
        r['open']=max(0,total-r['paid'])
        r['available']=max(0,r['open']-r['held'])
        r['stage']=('PAID' if total>0 and not r['open'] else 'ON HOLD' if r['issues'] else
                    'AWAITING BANK' if r['held'] else 'PARTIALLY PAID' if r['paid'] else 'READY')
        r['ready']=bool(r['available'] and not r['issues'] and not r['held'] and r['currency']=='USD')
    return data

def cents(value):
    try:
        n=Decimal(value)
        if not n.is_finite() or n<=0 or n>Decimal('999999999999.99') or n.as_tuple().exponent < -2:raise ValueError
        return int(n*100)
    except (InvalidOperation,ValueError,TypeError):raise ValueError('Enter a positive USD amount with at most two decimals.')

def operate(state,data,form,actor,demo):
    op=form.get('op')
    ids=form.getlist('inv')
    if op=='evidence' and not demo:
        order=next((o for o in state['orders'] if o['id']==form.get('order')),None)
        ref=form.get('external','').strip()
        if not order or order['status']!='AWAITING BANK' or order.get('provider') or not re.fullmatch('[A-Za-z0-9-]{8,90}',ref) or any(key(o.get('provider'))==key(ref) for o in state['orders']):
            raise ValueError("Check the unique external payment reference")
        order['provider']=ref
        note(state,actor,op,order['id']+' · '+ref)
        return
    if op=='post_test' and demo:
        order=next((o for o in state['orders'] if o['id']==form.get('order')),None)
        if not order or order['status']!='AWAITING BANK' or not order.get('provider'):raise ValueError('Not due or already posted')
        r=data[order['parts'][0]['id']]
        state['tests'].append(dict(id='SIM-'+order['id'],company=key(r['company']),vendor=key(r['supplier']),
            cents=order['total'],provider=key(order['provider']),ref=None,posted=str(today()),kind='BANK_ACCOUNT',definite=True))
        note(state,actor,op,order['id'])
        return
    if op=='verify' and demo:
        uid=form.get('uid')
        if uid not in ('WP-3','MD-3'):raise ValueError('Invalid example')
        state.setdefault('verified',[]).append(uid)
        note(state,actor,op,uid)
        return
    if op in ('return','suspend','resume','match'):
        uid=form['uid'];r=data[uid]
        if r['held'] or not r['open']:raise ValueError('Existing payment')
        reason=form.get('reason','').strip()[:350]
        if op=='match':
            if form['movement'] not in [m['id'] for m in r['choices']] or not reason:raise ValueError('Check Bank evidence and enter a reason')
            state['manual'][uid]=form['movement']
            reason+=' · '+form['movement']
        elif op=='resume':
            if state['flags'].get(uid,{}).get('action')!='SUSPEND':raise ValueError('Only suspended invoices may resume')
            del state['flags'][uid]
        else:
            if not reason or not r['ready']:raise ValueError('Select a ready invoice and enter a reason')
            state['flags'][uid]=dict(action=op.upper(),reason=reason,version=r['version'])
        note(state,actor,op,uid+' '+reason)
        return
    if op!='authorize' or not ids or len(ids)!=len(set(ids)):raise ValueError('Select invoices once')
    day=date.fromisoformat(form['day'])
    if day<today():raise ValueError('Choose today or a later date')
    groups={}
    for uid in ids:
        r=data[uid]
        n=cents(form['amt_'+uid])
        if not r['ready'] or n>r['available'] or r['version']!=form['ver_'+uid]:raise ValueError('Amount or invoice changed. Refresh the list.')
        groups.setdefault((r['entity'],r['vendor']),[]).append(dict(id=uid,number=r['number'],version=r['version'],cents=n))
    for (entity,vendor),parts in groups.items():
        rid=str(uuid4())
        r=data[parts[0]['id']]
        state['orders'].append(dict(id=rid,date=str(day),entity=entity,vendor=vendor,company=r['company'],
            supplier=r['supplier'],total=sum(p['cents'] for p in parts),parts=parts,
            provider='SIM-'+rid if demo else None,status='AUTHORIZED'))
        note(state,actor,'Authorized · no transfer',rid)

def screen(db,user):
    if not allowed(user):abort(403)
    demo=request.args.get('demo')=='1'
    mode='demo-'+str(user.id) if demo else 'staging'
    db.execute(text('select pg_advisory_xact_lock(79123011)'))
    db.execute(text('create table if not exists rf_ap_stage(mode text primary key,payload jsonb not null)'))
    state=db.scalar(text('select payload from rf_ap_stage where mode=:m for update'),dict(m=mode)) or start()
    if demo:
        rows,moves=example()
        stamp='Synthetic WP and MD · isolated from Bank'
        if request.method=='POST' and request.form.get('op')=='reset':
            state=start()
        for row in rows:
            if row['id'] in state.get('verified',[]):row['issues']=[]
        moves+=state['tests']
    else:
        try:
            rows,moves,when=load()
            stamp=datetime.fromtimestamp(when,ZoneInfo('America/New_York')).strftime('Sources refreshed %b %d · %H:%M ET')
        except Exception:
            db.rollback()
            return make_response('Purchasing or Bank unavailable. Authorization suspended. Refresh in five minutes.',503)
    view=request.args.get('view')
    if view and (view not in ('purchasing','bank') or request.method!='GET'):
        abort(400)
    data=build(rows,moves,state)
    if request.method=='POST' and not (demo and request.form.get('op')=='reset'):
        try:operate(state,data,request.form,user.id,demo)
        except (ValueError,KeyError) as exc:
            db.rollback()
            return make_response('Check the selection, amount, date, and current invoice status. Reload before trying again.',409)
    if not demo:
        state['revision']=state.get('revision',0)+1
    db.execute(text("""insert into rf_ap_stage values(:m,cast(:p as jsonb))
        on conflict(mode) do update set payload=excluded.payload"""),dict(m=mode,p=json.dumps(state)))
    db.commit()
    delayed=False
    if not demo and os.getenv('RFONE_STAGE_AP_RETURNS')=='1':
        from export_ledger import export
        try:export(db)
        except Exception:
            delayed=True
            if request.method=='POST':
                return redirect('/treasury?ap=1&sync_pending=1')
    if request.method=='POST':return redirect('/treasury?ap=1'+('&demo=1' if demo else ''))
    if view:
        result=returns.project(data,moves,state,time.time() if demo else when)
        return returns.render_view(view,result[view],request.args.get('record'),demo)
    resp=make_response(render_template('payables.html',delayed=delayed,invoices=list(data.values()),state=state,stamp=stamp,
        demo=demo,day=str(today()),count=len(moves)))
    resp.headers['Cache-Control']='private, no-store'
    return resp
