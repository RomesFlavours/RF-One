"""Read-only integration checks against the real, isolated Bank staging snapshot."""
import sqlite3
import sys
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from bank_movements import snapshot, save

source = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
engine = create_engine("sqlite://", creator=lambda: source, poolclass=StaticPool, future=True)
with Session(engine) as db:
    state = snapshot(db)
    preview = state["consolidation"]
    assert preview["total"] >= 3299, preview["total"]
    assert preview["canonical"] > 0
    assert preview["missing"] >= 0
    assert "fingerprint" in preview and len(preview["fingerprint"]) == 64
    assert all("consolidationState" in row for row in state["rows"])
    assert all("consolidated" in row for row in state["rows"])
    try:
        save(db, {"action": "reconcile", "ids": [1], "checked": True}, operator=1)
        raise AssertionError("Legacy single-row confirm is still accessible")
    except ValueError as exc:
        assert "Azione sconosciuta" in str(exc), str(exc)
    print("BANK_CONSOLIDATION_REAL_DATA_READ_ONLY_PASS", {
        "total": preview["total"],
        "canonical": preview["canonical"],
        "missing": preview["missing"],
        "classified": preview["classified"],
        "consolidated": preview["consolidated"],
        "ready": preview["ready"],
    })
source.close()
