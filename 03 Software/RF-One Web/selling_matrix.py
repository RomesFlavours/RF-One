"""Internal Selling matrix, one common weighted benchmark per shift."""
from selling_engine import METRICS,combine

def with_covers(metrics):
    # The export assigns each order to exactly one source. Seat rows are
    # disjoint from declarations, with the same orders used in numerators.
    m=dict(metrics)
    if m.get("estimated",0)>0 and m.get("seats",0)>0:
        for dest,source in [('guests','seats'),('declared','estimated'),('guest_sales','seat_sales'),('guest_items','seat_items')]:
            m[dest]=m.get(dest,0)+m[source]
    return m

def shift_matrix(rows,roster,rules,shift):
    names=sorted(set(roster)|{r['person'] for r in rows})
    grouped={p:[r for r in rows if r['person']==p] for p in names}
    totals={p:combine(grouped[p]) for p in names}
    counts={p:int(d['orders']) for p,d in totals.items()}
    qualified=[p for p in names if counts[p]>=20 and totals[p]['declared']>=.5*counts[p] and len({r['day'] for r in grouped[p]})>=3]
    guests={p:int(d['guests']) for p,d in totals.items()}
    inferred={p:int(d['seats']) for p,d in totals.items()}
    missing={p:counts[p]-int(d['declared']) for p,d in totals.items()}
    metrics=[]
    for key,(title,num,den,default,unit) in METRICS.items():
        weight,_,minimum,_=rules[key]
        if key in ('glass','bottle'):
            units={p:d[den] for p,d in totals.items()}
            actual={p:d[num]/d[den] for p,d in totals.items() if d[den]}
            eligible=[p for p in qualified if units[p]>=minimum]
            scored=len(eligible)>=2 and len(eligible)==len(qualified) and weight>0
            pool=qualified if scored else list(actual)
            volume=sum(units[p] for p in pool)
            mean=sum(totals[p][num] for p in pool)/volume if volume else None
            indices={p:100*actual[p]/mean for p in eligible} if mean and len(eligible)>=2 else {}
            metrics.append(dict(group='Wine · average selling price',label=title,unit=unit,weight=weight if scored else 0,
                actual=actual,index=indices,mean=mean,units=units,volume=volume,minimum=minimum))
            continue
        if weight<=0: continue
        values={}
        for p in names:
            d=totals[p]
            valid=d[den]>=minimum
            if den in ('guests','classified'):
                valid=valid and d['declared' if den=='guests' else 'classified']>=.5*counts[p]
            if valid and p in qualified:
                values[p]=d[num]/d[den]*(100 if unit=='%' else 1)
        usable=len(qualified)>=2 and len(values)==len(qualified)
        denom=sum(totals[p][den] for p in qualified)
        mean=sum(totals[p][num] for p in qualified)/denom*(100 if unit=='%' else 1) if usable else None
        if not mean:continue
        indices={p:100*v/mean for p,v in values.items()}
        metrics.append(dict(group={"margin":"Profitability","items":"Volume"}.get(key,"Order penetration" if unit=="%" else "Sales"),label=title.split(' ·')[0],unit=unit,weight=weight,mean=mean,actual=values,index=indices))
    coverage=sum(m['weight'] for m in metrics)
    scores={}
    if coverage and sum(guests[p] for p in qualified):
        raw={p:sum(m['index'][p]*m['weight'] for m in metrics if m["weight"])/coverage for p in qualified}
        # Rebase so the guest-weighted mean is exactly 100 even with mixed denominators.
        base=sum(raw[p]*guests[p] for p in qualified)/sum(guests[p] for p in qualified)
        scores={p:100*v/base for p,v in raw.items() if guests[p]}
    return dict(guests=guests,inferred=inferred,missing=missing,unresolved=int(sum(d["wine_unresolved"] for d in totals.values())),shift=shift,counts=counts,metrics=metrics,coverage=coverage,scores=scores)

def site_matrix(name,services):
    names=sorted(set().union(*(s['counts'] for s in services)))
    n={p:sum(s['counts'].get(p,0) for s in services) for p in names}
    guests={p:sum(s['guests'].get(p,0) for s in services) for p in names}
    inferred={p:sum(s['inferred'].get(p,0) for s in services) for p in names}
    missing={p:sum(s['missing'].get(p,0) for s in services) for p in names}
    used={p:sum(s['guests'][p] for s in services if p in s['scores']) for p in names}
    score={p:sum(s['guests'][p]*s['scores'][p] for s in services if p in s['scores'])/used[p] for p in names if used[p]}
    return dict(name=name,services=services,people=sorted(names,key=lambda p:(-score.get(p,-1),p)),score=score,n=n,used=used,guests=guests,inferred=inferred,missing=missing)
