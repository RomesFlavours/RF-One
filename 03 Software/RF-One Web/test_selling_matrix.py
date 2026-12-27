from selling_matrix import *
from selling_engine import defaults
def sample(p,n,a):
 return [dict(person=p,day=i,orders=n,wine=a,starter=2,dessert=1,classified=n,guests=2*n,declared=n,guest_sales=10*n,guest_items=n) for i in range(3)]
r=defaults()
s=shift_matrix(sample('A',10,5)+sample('B',30,3)+sample('C',2,0),['D'],r,'Morning')
assert abs(s['metrics'][2]['mean']-20)<1e-8
assert set(s['scores'])=={'A','B'}
t=shift_matrix(sample('A',30,3)+sample('B',10,5),[],r,'Evening')
m=site_matrix('WP',[s,t])
assert abs(sum(m['score'][p]*m['used'][p] for p in m['score'])/sum(m['used'].values())-100)<1e-8
assert m['score']['A']==m['score']['B']
assert not shift_matrix([],['A'],r,'Morning')['scores']
x=sample('A',10,5)+sample('B',10,4)
x[0]['declared']=x[1]['declared']=0
assert shift_matrix(x,[],r,'Morning')['coverage']==0
print('MATRIX OK')
mixed=with_covers(dict(guests=3,declared=1,guest_sales=90,guest_items=6,seats=2,estimated=1,seat_sales=30,seat_items=3))
assert mixed['guests']==5 and mixed['declared']==2 and mixed['guest_sales']==120 and mixed['guest_items']==9
assert with_covers(dict(numbered=1))==dict(numbered=1)
