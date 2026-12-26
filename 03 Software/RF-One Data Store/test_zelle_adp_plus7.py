"""Pure Zelle +7 policy checks; never loads/mutates ADP or Bank UI."""
from datetime import date
from types import SimpleNamespace
from rfone_data_store.bank_reconciliation.zelle_adp_plus7 import (
    ZelleADPIndex,normalize_name,zelle_pay_memo,
)

def test():
    assert normalize_name("King, Foster") == normalize_name("Foster King")
    assert zelle_pay_memo("26 Jul 06-19 Pay")
    assert not zelle_pay_memo("26 Jul 20-26 Tip")
    assert not zelle_pay_memo("26 Jul 20-26 Tips")
    assert not zelle_pay_memo("Refund Pay")
    index=ZelleADPIndex(
        {"FOSTER KING":(date(2026,1,7),date(2026,11,9))},
        date(2026,1,7),date(2026,11,9),
        {"ADP_EMPLOYEE":108,"NOT_IN_ADP_1099":215}
    )
    eligible=lambda name,memo,dt:index.decide(recipient=name,memo=memo,transaction_date=dt)
    assert eligible("Foster King","26 Jul 06-19 Pay",date(2026,7,30))[0]==108
    assert eligible("Fosterr King","26 Jul 06-19 Pay",date(2026,7,30))[0]==215
    assert eligible("Other Payee","26 Jul 06-19 Pay",date(2026,7,30))[0]==215
    assert eligible("Foster King","26 Jul 20-26 Tips",date(2026,7,30)) is None
    assert eligible("Other Payee","26 Jul 20-26 Tips",date(2026,7,30)) is None
    assert eligible("Other Payee","26 Jul 06-19 Pay",date(2026,11,15)) is None
    assert eligible("Other Payee","26 Jul 06-19 Pay",date(2025,10,1)) is None
    assert eligible("Foster King","26 Jul 06-19 Pay",date(2026,1,1))[0]==108
    assert eligible("Foster King","26 Jul 06-19 Pay",date(2026,11,1))[0]==108
    departed=ZelleADPIndex(
        {"FOSTER KING":(date(2026,1,7),date(2026,7,23))},
        date(2026,1,7),date(2026,11,9),
        {"ADP_EMPLOYEE":108,"NOT_IN_ADP_1099":215}
    )
    assert departed.decide(recipient="Foster King",memo="26 Aug 03-09 Pay",
                           transaction_date=date(2026,8,10))[0]==215
    assert "2026-08-06" in eligible("Fosterr King","26 Jul 06-19 Pay",date(2026,7,30))[1]
    print("ZELLE_ADP_PLUS7_UNIT_PASS")

if __name__=="__main__":test()
