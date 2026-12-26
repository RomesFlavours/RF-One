"""Zelle-specific purpose data: map employee/1099 to ACTIVE Bank WHY IDs.

Run against a disposable staging copy first. The 1099 output must be one
neutral reason in Bank, not an arbitrary FOH or BOH classification. This
creates a catalog row only when absent; it does not modify any ADP code.
"""
from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import text

NEUTRAL_CODE = "CONTRACT_LABOR_1099"


def provision(session):
    now=datetime.now(timezone.utc).isoformat()
    rows=session.execute(text("""
        SELECT id, code, name, accounting_classification_id
        FROM bank_transaction_reasons WHERE status='ACTIVE'
    """)).mappings().all()
    payroll=[r for r in rows if r["code"]=="PAYROLL"]
    if len(payroll)!=1:
        raise ValueError("Bank catalog needs exactly one active PAYROLL")
    neutral=[r for r in rows if r["code"]==NEUTRAL_CODE]
    if len(neutral)>1:
        raise ValueError("Bank catalog has duplicate neutral 1099 reasons")
    if not neutral:
        # The two existing legacy FOH/BOH reasons already share one WHAT:
        # reuse that neutral accounting destination, not either role's WHY.
        legacy=[r for r in rows
                if ("CONTRACT" in str(r["code"] or "").upper()
                    and ("1099" in str(r["name"] or "").upper()))]
        whats={r["accounting_classification_id"] for r in legacy}
        if len(whats)!=1 or None in whats:
            raise ValueError("Existing 1099 WHAT is ambiguous; catalog review required")
        what_id=next(iter(whats))
        session.execute(text("""
          INSERT INTO bank_transaction_reasons
            (code, name, description, status, accounting_classification_id,
             created_at, updated_at)
          VALUES (:code, :name, :description, 'ACTIVE', :what, :now, :now)
        """), dict(
            code=NEUTRAL_CODE, name="Contract Labor / 1099",
            description="Compensi per prestazioni 1099, senza distinzioni FOH/BOH; classificazione Bank.",
            what=what_id,now=now,
        ))
        new_id=session.execute(text(
            "SELECT id FROM bank_transaction_reasons WHERE code=:code"),
            {"code":NEUTRAL_CODE}).scalar_one()
    else:
        new_id=neutral[0]["id"]

    session.execute(text("""
        CREATE TABLE IF NOT EXISTS bank_zelle_pay_purpose_mapping (
            purpose TEXT PRIMARY KEY,
            transaction_reason_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(transaction_reason_id) REFERENCES bank_transaction_reasons(id)
        )
    """))
    for label,reason_id in (
        ("ADP_EMPLOYEE",payroll[0]["id"]),
        ("NOT_IN_ADP_1099",new_id),
    ):
        session.execute(text("""
          INSERT INTO bank_zelle_pay_purpose_mapping
              (purpose, transaction_reason_id, created_at)
          VALUES (:purpose, :reason_id, :created)
          ON CONFLICT(purpose) DO UPDATE
            SET transaction_reason_id=excluded.transaction_reason_id
        """),{"purpose":label,"reason_id":reason_id,"created":now})
    session.flush()
    return {"payroll_why":payroll[0]["id"],"contract_why":new_id}
