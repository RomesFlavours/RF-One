"""Read-only statements for Purchasing and Bank, keyed by source identifiers."""
from datetime import datetime,timezone
from collections import defaultdict
import json,time

def project(data,moves,state,stamp):
    source={x['id']:x for x in moves}
    invoice_rows={}
    movements={}
    orders=defaultdict(list)
    payments={}
    unlinked=[]
    for order in state['orders']:
        if order['id'] in payments or sum(x['cents'] for x in order['parts'])!=order['total']:
            raise ValueError('Invalid payment allocation')
        payments[order['id']]=order
        if order['status']=='RECONCILED':
            if not order.get('bank') or order['bank'] in movements:
                raise ValueError('Duplicate or missing movement')
            movements[order['bank']]=dict(order=order['id'],allocations=[],expected=order['total'])
        else:
            unlinked.append(dict(id=order['id'],company=order['company'],supplier=order['supplier'],
                                 date=order['date'],status=order['status'],total=order['total'],
                                 parts=[dict(number=p['number'],id=p['id'],cents=p['cents']) for p in order['parts']]))
        for part in order['parts']:
            orders[part['id']].append(dict(id=order['id'],amount=part['cents'],date=order['date'],
                status=order['status'],movement=order.get('bank') if order['status']=='RECONCILED' else None))
    for uid,r in data.items():
        if r['paid']!=sum(link[1] for link in r['links']):
            raise ValueError('Unbalanced invoice')
        known=r['currency']=='USD' and r['total'] is not None and r['total']>0
        if known and r['paid']>r['total']:raise ValueError('Excess payment')
        links=[]
        for mid,cents,posted,kind in r['links']:
            m=source[mid]
            if not m['definite'] or cents<=0:raise ValueError('Insufficient evidence')
            entry=movements.setdefault(mid,dict(order=None,allocations=[],expected=m['cents']))
            if entry['order'] and not any(p['movement']==mid and p['amount']==cents for p in orders[uid]):
                raise ValueError('Allocation without matching order')
            entry.update(id=mid,posted=posted,kind=kind,company=r['company'],supplier=r['supplier'],amount=m['cents'])
            entry['allocations'].append(dict(id=uid,number=r['number'],amount=cents))
            links.append(dict(id=mid,posted=posted,kind=kind,amount=cents,order=entry['order']))
        status=r['stage']
        if any(p['status']=='REVIEW' for p in orders[uid]) or 'Bank evidence changed' in r['issues']:
            status='REVIEW'
        elif any(p['status']=='SCHEDULED' for p in orders[uid]):status='SCHEDULED'
        elif not known:status='TO VERIFY'
        elif 'Bank review required' in r['issues']:status='BANK REVIEW'
        elif any(x.startswith('RETURN ·') for x in r['issues']):status='RETURNED'
        elif any(x.startswith('SUSPEND ·') for x in r['issues']):status='SUSPENDED'
        invoice_rows[uid]=dict(id=uid,company=r['company'],supplier=r['supplier'],version=r['version'],
            number=r['number'],due=r['due'],status=status,issues=r['issues'],total=r['total'] if known else None,
            paid=r['paid'],balance=r['total']-r['paid'] if known else None,reserved=r['held'],
            available=r['available'] if r['ready'] else 0,orders=orders[uid],movements=links)
    for m in movements.values():
        if not m['allocations'] or sum(p['amount'] for p in m['allocations'])!=m['amount'] or m['expected']!=m['amount']:
            raise ValueError('Unbalanced Bank movement')
    return {'purchasing':dict(at=stamp,invoices=invoice_rows),'bank':dict(at=stamp,movements=movements,pending=unlinked)}

def public_state(state):
    # No employee data, internal comments, credentials or simulated transactions.
    return {k:state[k] for k in ('orders','flags','manual','evidence')}

def render_view(view,payload,lookup=None,demo=False,world=True):
    from flask import make_response,render_template
    if view not in ('bank','purchasing'):raise ValueError('Invalid view')
    if not demo and not -30<=time.time()-payload['at']<=900:raise ValueError('Stale snapshot')
    rows=payload['invoices' if view=='purchasing' else 'movements']
    selected=[rows[lookup]] if lookup in rows else [] if lookup else list(rows.values())
    resp=make_response(render_template('return_status.html',mode=view,records=selected,
        pending=payload.get('pending',[]) if not lookup else [],lookup=lookup,demo=demo,world=world,
        refreshed=datetime.fromtimestamp(payload['at'],timezone.utc).strftime('%Y-%m-%d %H:%M UTC')))
    resp.headers['Cache-Control']='private, no-store'
    return resp
