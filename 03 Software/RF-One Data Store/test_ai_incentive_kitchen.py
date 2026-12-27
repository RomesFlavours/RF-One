from rfone_data_store.payroll_calculation.ai_incentive_engine import *
e={'net_cents':1000000,'rows':[{'role':'head_chef','hours':'10','wage_cents':20000},{'role':'head_chef','hours':'30','wage_cents':60000},{'role':'line_cook','hours':'20','wage_cents':30000}],'source':'test'}
r=calculate(INITIAL,e)
assert r['pool_cents']==50000 and r['unallocated_cents']==10000
assert [x['bonus_cents'] for x in r['rows']]==[6250,18750,15000]
assert calculate(INITIAL,dict(e,net_cents=0))['pool_cents']==0
assert calculate(INITIAL,dict(e,problems=['missing']))['problems']==['missing']
assert draft('explicit',lambda p:{'status':'OK','spec':INITIAL})['sales_percent']=='16'
for invalid in [{'status':'CLARIFY','reason':'missing'}, {'status':'OK','spec':dict(INITIAL,role_shares={'head_chef':100})}]:
    try:draft('rule',lambda p:invalid)
    except ValueError:pass
    else:raise AssertionError('invalid draft accepted')
print('KITCHEN_ENGINE_TESTS_PASS')
