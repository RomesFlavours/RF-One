"""Live Bedrock semantic ranking on the real ACTIVE WHY catalog (read-only test).

Only current catalog metadata and example phrases are sent to the model.
No bank movements, customer names or balances are transferred.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from bank_why_ai import suggest_why


def test(db_path: str):
    db = sqlite3.connect("file:" + db_path + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    reasons = list(db.execute("""
        SELECT id,code,name,description
        FROM bank_transaction_reasons WHERE status='ACTIVE'
    """))
    catalog = {
        row["id"]: {
            "name": row["name"], "code": row["code"],
            "description": row["description"], "what": None,
        }
        for row in reasons
    }
    assert 70 <= len(catalog) <= 140
    # Each suggestion must refer to a real saved catalog WHY, not something invented.
    private = suggest_why(
        "Dimmi il miglior why per il riconcilio di un trasloco privato",
        catalog,
    )
    business = suggest_why(
        "Trasporto e movimentazione di attrezzature e mobili tra due sedi del ristorante",
        catalog,
    )
    assert private and business, (private, business)
    assert all(x["id"] in catalog for x in private + business)
    assert len(private) <= 3 and len(business) <= 3
    # Owner/personal expenses should outrank the business moving service
    # for a private residential move; business moving service for restaurant equipment.
    assert catalog[private[0]["id"]]["code"].startswith(("OWNER_PERSONAL_", "MEMBER_DRAW")), private
    assert catalog[business[0]["id"]]["code"] == "MOVING_HAULING_SERVICES", business
    print("BANK_WHY_AI_REAL_BEDROCK_STAGING_PASS", json.dumps({
        "active_reasons": len(catalog),
        "private_move": [{"id": x["id"], "title": catalog[x["id"]]["name"],
                          "reason": x["reason"]} for x in private],
        "business_move": [{"id": x["id"], "title": catalog[x["id"]]["name"],
                           "reason": x["reason"]} for x in business],
    }, ensure_ascii=False))


if __name__ == "__main__":
    test(sys.argv[1])
