"""Bank consolidation invariants: one approval for an entire version, no row confirmation."""
import json
import sqlite3
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from datetime import date
from types import SimpleNamespace as R
from rfone_data_store.bank_reconciliation.consolidation_export import valid_consolidated_ids

from bank_consolidation import consolidate, inspect_bank


def _data():
    return {
        "catalogVersion": "catalog-current-v1",
        "catalog": {
            "who": {10: "COMPANY A"},
            "why": {
                20: {"name": "1099 Contract Labor", "what": "Contract Labor"},
                21: {"name": "Payroll", "what": "Payroll"},
            },
            "company": {30: "Angeli e Demoni LLC"},
        },
        "rows": [{
            "id": 100, "date": "2026-09-01", "amount": -10000,
            "accountId": 1, "currency": "USD", "description": "Zelle contractor",
            "whoId": 10, "who": "COMPANY A",
            "whyId": 20, "why": "1099 Contract Labor",
            "what": "Contract Labor",
            "companyId": 30, "company": "Angeli e Demoni LLC",
            "payerId": 30, "version": [1, [5]], "isCanonical": True,
            "state": "Classificato",
        }],
    }


def run():
    engine = create_engine("sqlite://", future=True)
    with Session(engine) as db:
        data = _data()
        preview = inspect_bank(db, data)
        assert preview["ready"] and preview["missing"] == 0 and preview["total"] == 1
        assert not preview["latest"] and preview["new"] == 1
        first = consolidate(db, data, operator_id=42, expected_fingerprint=preview["fingerprint"])
        assert first["version"] == 1
        after = inspect_bank(db, data)
        assert after["consolidated"] == 1 and after["modified"] == 0
        assert data["rows"][0]["state"] == "Consolidato"
        original = db.execute(text("""
            SELECT row_json FROM bank_consolidation_records
            WHERE consolidation_id=1 AND transaction_id=100
        """)).scalar_one()
        original = json.loads(original)
        assert original["whyId"] == 20
        data["rows"][0]["whyId"] = 21
        data["rows"][0]["why"] = "Payroll"
        data["rows"][0]["what"] = "Payroll"
        edited = inspect_bank(db, data)
        assert edited["modified"] == 1 and edited["consolidated"] == 0
        assert data["rows"][0]["state"] == "Modificato dopo consolidamento"
        try:
            consolidate(db, data, operator_id=42, expected_fingerprint=preview["fingerprint"])
            raise AssertionError("Stale revision accepted")
        except ValueError as exc:
            assert "cambiato" in str(exc)
        second = consolidate(db, data, operator_id=42, expected_fingerprint=edited["fingerprint"])
        assert second["previous"] == 1 and second["version"] == 2
        assert json.loads(db.execute(text(
            "SELECT row_json FROM bank_consolidation_records WHERE consolidation_id=1")).scalar_one())["whyId"] == 20
        assert json.loads(db.execute(text(
            "SELECT row_json FROM bank_consolidation_records WHERE consolidation_id=2")).scalar_one())["whyId"] == 21
        assert db.execute(text("SELECT count(*) FROM bank_consolidation_records")).scalar_one() == 2

        # Export recognition derives authority from the whole-bank snapshot,
        # never from a per-transaction confirmation or allocation COMPLETE flag.
        t = R(id=100, explanation_id=1, posting_date=date(2026,9,1),
              transaction_date=None, amount_minor=-10000, payment_instrument_id=1,
              description_original="Zelle contractor", source_memo=None,
              reference=None, external_transaction_id=None)
        e = R(occurrence_id=10, transaction_reason_id=21,
              accounting_classification_name_snapshot="Payroll")
        a = R(id=5, reporting_entity_id=30, payer_legal_entity_id=30,
              intercompany_outcome=None, intercompany_due_from_code_snapshot=None,
              intercompany_due_to_code_snapshot=None)
        assert valid_consolidated_ids(db,[t],{1:e},{100:[a]}) == {100}
        a.reporting_entity_id=999
        assert valid_consolidated_ids(db,[t],{1:e},{100:[a]}) == set()
        a.reporting_entity_id=30
        e.transaction_reason_id=20
        assert valid_consolidated_ids(db,[t],{1:e},{100:[a]}) == set()

        # No single-row exception can be silently ignored.
        data["rows"].append({
            "id": 101, "date": "2026-09-02", "amount": -20000,
            "whoId": 10, "whyId": None, "companyId": 30, "isCanonical": True,
            "state": "Manca WHY"
        })
        blocked = inspect_bank(db, data)
        assert blocked["missing"] == 1 and not blocked["ready"]
        try:
            consolidate(db, data, operator_id=42, expected_fingerprint=blocked["fingerprint"])
            raise AssertionError("Incomplete bank wrongly consolidated")
        except ValueError as exc:
            assert "Consolidamento bloccato" in str(exc)
        # WHAT can be absent only when the active WHY has no linked accounting WHAT.
        data["catalog"]["why"][22] = {"name": "Owner Draw", "what": None}
        data["rows"][-1]["whyId"] = 22
        data["rows"][-1]["what"] = None
        assert inspect_bank(db, data)["ready"]
    print("BANK_GLOBAL_CONSOLIDATION_UNIT_PASS")


if __name__ == "__main__":
    run()
