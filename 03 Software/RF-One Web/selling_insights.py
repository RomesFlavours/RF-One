"""Internal Selling review. Keep comparisons separate from the configured index."""
from collections import defaultdict
from selling_engine import combine, METRICS

def insights(rows, previous, roster, rules, full_previous):
    groups=defaultdict(list)
    historic=defaultdict(list)
    for r in rows: groups[r['person']].append(r)
    for r in previous: historic[r['person']].append(r)
    result=[]
    for person in sorted(set(roster)|set(groups)):
        mine=groups[person]
        others=[r for r in rows if r['person']!=person]
        me,peer,prior=map(combine,(mine,others,historic[person]))
        peer_days=len({r['day'] for r in others})
        n=int(me['orders'])
        comparisons=[]
        for key,(label,num,den,_,unit) in METRICS.items():
            w,_,minimum,_=rules[key]
            if not w:continue
            def valid(d,days):
                return (days>=3 and d['orders']>=20 and d[den]>=minimum and
                    (den!='guests' or d['declared']>=.5*d['orders']) and
                    (den!='classified' or d['classified']>=.5*d['orders']))
            if not valid(me,len(mine)) or not valid(peer,peer_days): continue
            category=unit=='%'
            factor=100 if category else 1
            value=me[num]/me[den]*factor
            reference=peer[num]/peer[den]*factor
            if not category and not reference:continue
            delta=value-reference if category else (value/reference-1)*100
            threshold=5 if category else 10
            flag=1 if delta>=threshold else -1 if delta<=-threshold else 0
            old=prior[num]/prior[den]*factor if full_previous and valid(prior,len(historic[person])) else None
            comparisons.append(dict(key=key,label=label,unit=unit,value=value,ref=reference,delta=delta,
                flag=flag,old=old,base=me[den],peers=peer[den],hits=me[num],
                gap=(reference-value)*me[den]/100 if category and flag<0 else None))
        result.append(dict(person=person,n=n,days=len(mine),comparisons=comparisons,
            above=[r for r in comparisons if r['flag']==1],below=[r for r in comparisons if r['flag']==-1]))
    return result
