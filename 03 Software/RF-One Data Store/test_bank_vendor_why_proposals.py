"""Regression tests for conservative WHY learning (no database writes)."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from rfone_data_store.bank_reconciliation.vendor_why_proposals import (
    same_payment_confirmed_why, semantic_vendor_hint,
)


def test_payment_history_is_unambiguous_and_active():
    assert same_payment_confirmed_why([17, 17], {17, 25}).reason_id == 17
    assert same_payment_confirmed_why([17, 25], {17, 25}) is None
    assert same_payment_confirmed_why([17], {25}) is None
    assert same_payment_confirmed_why([], {17}) is None


def test_vendor_profiles_only_propose_existing_catalog_entries():
    codes={'FOOD_PURCHASES':101,'SOFTWARE_POS_TECHNOLOGY':102}
    a=semantic_vendor_hint(who_name='GORDON FOOD SERV',
        description='ORIG CO NAME:GORDON FOOD SERV ORIG ID:98233',
        is_outgoing=True,active_code_ids=codes)
    assert a.reason_id==101 and a.needs_human_review
    b=semantic_vendor_hint(who_name='OPENTABLE',
        description='ORIG CO NAME:OpenTable ORIG ID:9943374049',
        is_outgoing=True,active_code_ids=codes)
    assert b.reason_id==102 and b.needs_human_review


def test_no_wrong_vendor_incoming_or_conflicting_human_evidence():
    codes={'FOOD_PURCHASES':101,'SOFTWARE_POS_TECHNOLOGY':102}
    kw=dict(who_name='OPENTABLE',description='ORIG CO NAME:OpenTable',
            is_outgoing=True,active_code_ids=codes)
    assert semantic_vendor_hint(**(kw|{'is_outgoing':False})) is None
    assert semantic_vendor_hint(**(kw|{'has_conflicting_confirmed_purposes':True})) is None
    assert semantic_vendor_hint(**(kw|{'description':'UNRELATED MERCHANT'})) is None
    assert semantic_vendor_hint(**(kw|{'who_name':'ANOTHER MERCHANT'})) is None
    assert semantic_vendor_hint(**(kw|{'active_code_ids':{}})) is None
