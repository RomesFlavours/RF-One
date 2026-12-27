from selling_insights import insights
from selling_engine import defaults
def rows(name,n,w):
 return [dict(person=name,day=d,orders=n,classified=n,wine=w,starter=0,dessert=0,declared=1,guests=3,guest_sales=120) for d in range(3)]
def run(a,b):
 return insights(a+b,[],['A','B','C'],defaults(),False)
a,b,c=run(rows('A',10,8),rows('B',20,5))
assert a['above'][0]['delta']==55 and b['below'][0]['delta']==-55
assert len(a['comparisons'])==3 and not c['comparisons']
assert not run(rows('A',6,3),rows('B',30,2))[0]['comparisons']
assert not run(rows('A',30,4),[])[0]['comparisons']
assert not run(rows('A',30,4)[:1],rows('B',30,2))[0]['comparisons']
assert not run(rows('A',10,5),rows('B',10,5))[0]['above']
print('Insights OK')
