"""Dynamic WHY: catalog-only tests (no AWS or financial data)."""
from types import SimpleNamespace as R
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[0]))
from rfone_data_store.bank_reconciliation.dynamic_why import (
    explicit_memo_reason, reason_from_historical_label, pay_memo)


def run():
    catalog=[
      R(id=101,code='W2_PAYROLL',name='W-2 Payroll'),
      R(id=202,code='FOH_CONTRACT_LABOR',name='Serving / FOH Contract / 1099 Labor'),
      R(id=203,code='BOH_CONTRACT_LABOR',name='Kitchen / BOH Contract / 1099 Labor'),
      R(id=303,code='TIPS_SETTLEMENT',name='Tips Distribution / Settlement'),
      R(id=404,code='JANITORIAL_CLEANING',name='Janitorial / Cleaning'),
      R(id=505,code='HOOD_CLEANING',name='Hood / Exhaust Cleaning'),
      R(id=606,code='BONUS_INCENTIVE',name='Bonus / Incentive'),
      R(id=707,code='MARKETING_ADVERTISING',name='Marketing / Advertising'),
    ]
    assert explicit_memo_reason('26 Jul 08-21 Tips',catalog)==303
    assert explicit_memo_reason('Hood Cleaning',catalog)==505
    assert explicit_memo_reason('Cleaning',catalog)==404
    assert explicit_memo_reason('Staff Bonus',catalog)==606
    assert explicit_memo_reason('Marketing',catalog)==707
    assert explicit_memo_reason('26 Feb 02-15 Pay',catalog) is None
    assert pay_memo('26 Feb 02-15 Pay')
    assert not pay_memo('Refund Pay')
    assert reason_from_historical_label('Pay1099-Cook',catalog)==203
    assert reason_from_historical_label('Pay1099-Server',catalog) is None  # no role signal -> ambiguous
    assert reason_from_historical_label('Regular Payroll',catalog) is None  # no 1099 evidence
    assert reason_from_historical_label('Pay1099-Cook',[]) is None
    # Catalog IDs are never embedded in business logic.
    renamed=[R(id=71,code='CONTRACT_LABOR_1099',name='1099 Contract Labor')]
    assert reason_from_historical_label('Pay1099-Cook',renamed)==71
    assert explicit_memo_reason('26 Jul 08-21 Tips',renamed) is None
    print('BANK_DYNAMIC_WHY_UNIT_TESTS_PASS')


if __name__=='__main__':run()
