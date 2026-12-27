"""Internal Selling matrix, one common weighted benchmark per shift."""
from selling_engine import METRICS,combine

def shift_matrix(rows,roster,rules,shift):
    names=sorted(set(roster)|{r['person'] for r in rows})
    grouped={p:[r for r in rows if r['person']==p] for p in names}
    totals={p:combine(grouped[p]) for p in names}
    counts={p:int(d['orders']) for p,d in totals.items()}
    qualified=[p for p in names if counts[p]>=20 and len({r['day'] for r in grouped[p]})>=3]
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
    if coverage:
        raw={p:sum(m['index'][p]*m['weight'] for m in metrics if m["weight"])/coverage for p in qualified}
        # Rebase so the order-weighted mean is exactly 100 even with mixed denominators.
        base=sum(raw[p]*counts[p] for p in qualified)/sum(counts[p] for p in qualified)
        scores={p:100*v/base for p,v in raw.items()}
    return dict(unresolved=int(sum(d["wine_unresolved"] for d in totals.values())),shift=shift,counts=counts,metrics=metrics,coverage=coverage,scores=scores)

def site_matrix(name,services):
    names=sorted(set().union(*(s['counts'] for s in services)))
    n={p:sum(s['counts'].get(p,0) for s in services) for p in names}
    used={p:sum(s['counts'][p] for s in services if p in s['scores']) for p in names}
    score={p:sum(s['counts'][p]*s['scores'][p] for s in services if p in s['scores'])/used[p] for p in names if used[p]}
    return dict(name=name,services=services,people=sorted(names,key=lambda p:-score.get(p,-1)),score=score,n=n,used=used)
