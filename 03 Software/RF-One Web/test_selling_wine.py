from selling_ai import apply_spec,draft
from selling_matrix import shift_matrix
from selling_engine import defaults
spec=draft('wine',['md-Morning'],lambda p:dict(bottle=dict(weight=5,minimum=2),glass=dict(weight=5)))
rules=apply_spec(defaults(),spec)
assert abs(sum(v[0] for v in rules.values())-100)<.00001
for bad in [dict(glass=dict(weight=-1)),dict(sql={}),dict(glass=dict(minimum=0))]:
    try: apply_spec(defaults(),draft('test',[],lambda p:bad))
    except ValueError:continue
    assert False
rows=[dict(day=i,person=p,orders=10,declared=10,guests=20,bottle_units=q,bottle_value=q*price) for i in range(3) for p,q,price in [('A',1,60),('B',3,80)]]
s=shift_matrix(rows,['C'],rules,'Morning')
b,g=s['metrics'][-2:]
assert b['mean']==75 and b['index']['A']==80 and 'C' not in b['actual']
assert not g['actual'] and s['coverage']==5
assert shift_matrix(rows,[],defaults(),'Morning')['coverage']==0
print('WINE OK')
