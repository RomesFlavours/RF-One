from selling_engine import *
r=defaults()
assert sum(x[0] for x in r.values())==100
data=[dict(person='A',guest_sales=1000,guest_items=30,declared=20,guests=20,orders=20,sales=1000,classified=20,wine=10,starter=5,dessert=4),dict(person='B',guest_sales=3000,guest_items=90,declared=40,guests=40,orders=40,sales=3000,classified=40,wine=10,starter=10,dessert=4)]
t,people=report(data,r)
assert t['coverage']==90 and abs(t['score']-100)<.001
assert people[0][1]['detail'][0]['score']==75
assert people[0][1]['detail'][2]['score']==150
assert report([],r)[0]['score'] is None
assert report([dict(person='A',orders=5,classified=5,wine=2)],r)[0]['coverage']==0
r['wine'][1]=20
x=report([dict(person='A',orders=20,classified=20,wine=0)],r)[0]
assert x['score']==0 and x['coverage']==20
f={k+'_'+field:str(n) for k,v in r.items() for field,n in zip(('weight','target','minimum','cap'),v)}
assert configure(f)==r
for key,v in [('guest_weight','22'),('guest_target','nan'),('guest_minimum','0'),('wine_target','115'),('guest_cap','350')]:
 try:configure({**f,key:v})
 except ValueError:continue
 raise AssertionError
print("Selling tests passed")
