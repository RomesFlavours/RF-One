from collections import defaultdict
from datetime import date
import math

# Each metric uses a ratio of totals, never an average of individual ratios.
METRICS = {
 'guest':('Sales / guest','guest_sales','guests',30,'$'),
 'items':('Items / guest','guest_items','guests',15,''),
 'wine':('Wine · orders','wine','classified',20,'%'),
 'starter':('Starters · orders','starter','classified',15,'%'),
 'dessert':('Dessert · orders','dessert','classified',10,'%'),
 'margin':('Margin / guest','margin','cost_guests',10,'$'),
 'order':('Sales / order','sales','orders',0,'$'),
 'price':('Sales / item','sales','items',0,'$'),
 'bottle':('Avg bottle price','bottle_value','bottle_units',0,'$'),
 'glass':('Avg glass price','glass_value','glass_units',0,'$'),
}

def configure(form):
    rules={}
    for key in METRICS:
        w,t,m,cap=[float(form[key+'_'+field] or 0) for field in ('weight','target','minimum','cap')]
        if not all(map(math.isfinite,(w,t,m,cap))) or not (0<=w<=100 and 0<=t<=100000 and 1<=m<=10000 and m.is_integer() and 100<=cap<=200):
            raise ValueError('Check weights, targets, sample sizes and caps.')
        if METRICS[key][-1]=='%' and t>100:
            raise ValueError('Penetration targets cannot exceed 100%.')
        rules[key]=[w,t,int(m),cap]
    if abs(sum(v[0] for v in rules.values())-100)>0.00001:
        raise ValueError('Active weights must total 100%.')
    return rules

def defaults():
    return {k:[v[3],0,5 if k in ("glass","bottle") else 20,150] for k,v in METRICS.items()}

def combine(rows):
    sums=defaultdict(float)
    for row in rows:
        for k,v in row.items():
            if isinstance(v,(float,int)) and k not in ('location','employee'):
                sums[k]+=v
    return sums

def evaluate(rows, reference, rules):
    data=combine(rows)
    detail=[]
    points=weight=0
    for k,(label,num,den,_,unit) in METRICS.items():
        w,target,minimum,cap=rules[k]
        factor=100 if unit=='%' else 1
        base=reference.get(den,0)
        benchmark=target or (reference.get(num,0)*factor/base if base>=minimum else None)
        actual=data[num]*factor/data[den] if data[den] else None
        thin=den=='guests' and data['declared']<data['orders']*.5
        reason=('Off' if not w else 'Low guest coverage' if thin else 'No data' if actual is None else 'Small sample' if data[den]<minimum else 'No target' if not benchmark else '')
        score=None if reason else min(cap,100*actual/benchmark)
        if score is not None:
            points+=score*w
            weight+=w
        detail.append(dict(label=label,value=actual,target=benchmark,n=data[den],unit=unit,weight=w,score=score,reason=reason,auto=not target))
    return dict(score=points/weight if weight else None,coverage=weight,detail=detail,orders=data['orders'],declared=data['declared'],multiple=data['multiple'],numbered=data['numbered'],mismatch=data['seat_mismatch'],checks=data['seat_checks'],classified=data['classified'],sales=data['sales'])

def report(rows,rules):
    reference=combine(rows)
    groups=defaultdict(list)
    for r in rows:groups[r['person']].append(r)
    return evaluate(rows,reference,rules),[(p,evaluate(rs,reference,rules)) for p,rs in sorted(groups.items())]
