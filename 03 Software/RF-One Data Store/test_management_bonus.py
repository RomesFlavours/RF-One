from decimal import Decimal
from rfone_data_store.payroll_calculation.management_bonus import allocate, pool_amount, decimal

def test_pool():
    assert pool_amount(1000000, Decimal("1.5")) == 15000
    assert pool_amount(-100, Decimal("1.5")) == 0

def test_exact_allocation():
    assert allocate(101, {"4":"1","1":"1","2":"1"}) == {4:33,1:34,2:34}
    assert allocate(10000, {"2":"2","1":"3","9":"0"}) == {2:4000,1:6000}
    for cents in range(500):
        assert sum(allocate(cents, {"2":"2.75","1":"1.125","7":"3.9"}).values()) == cents

def test_validation():
    for bad in ["NaN","Infinity","-1","101","0.00001",""]:
        try:
            decimal(bad, maximum=100,label="test")
        except ValueError:
            continue
        raise AssertionError(bad)
