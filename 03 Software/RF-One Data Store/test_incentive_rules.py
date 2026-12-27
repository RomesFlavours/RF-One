from datetime import date
from decimal import Decimal
from types import SimpleNamespace as S
from rfone_data_store.payroll_calculation import incentive_rules as svc
from rfone_data_store.payroll_calculation import incentives as recognized

def test_rule_amounts():
    pool=S(id=1,title="test",percentage=Decimal("1"))
    def r(emp,w,kind="POOL_WEIGHT",pool_id=1):
        return S(employee_id=emp,value=Decimal(w),kind=kind,pool_id=pool_id,title="test")
    funds,rows=svc.amounts(10100,[pool],[r(1,"1"),r(2,"2"),r(1,"2","NET_SALES_PERCENT",None),r(2,"15.23","FIXED",None)])
    assert funds[0]["cents"]==101
    assert [x["cents"] for x in rows]==[34,67,202,1523]
    assert sum(x["cents"] for x in rows[:2])==101
    assert callable(recognized.add_incentive_contribution)

def test_unallocated_pool_rejected():
    try:
        svc.amounts(10000,[S(id=1,title="test",percentage=Decimal("1"))],[])
    except ValueError:
        pass
    else:
        raise AssertionError("unallocated fund")

def test_effective_dates():
    d=date(2026,12,27)
    assert svc.status(S(enabled=True,valid_from=d,valid_to=None),d)=="Active"
    assert svc.status(S(enabled=False,valid_from=d,valid_to=None),d)=="Disabled"
    assert svc.contains(S(valid_from=d,valid_to=None),d,None)
