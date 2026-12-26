"""Versioned, whole-bank consolidation for the isolated RF Bank workflow.

This is NOT a per-transaction confirmation: it takes an immutable snapshot
of the classified bank, with every original transaction and assignment.
Revisions after consolidation do not erase or mutate the previous snapshot.
No decision_status, accounting_status, or human-confirmed flag is touched.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from sqlalchemy import inspect, text


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS bank_consolidations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        consolidated_at TEXT NOT NULL,
        operator_account_id INTEGER NOT NULL,
        transaction_count INTEGER NOT NULL,
        canonical_count INTEGER NOT NULL,
        skipped_noncanonical INTEGER NOT NULL,
        snapshot_hash TEXT NOT NULL,
        catalog_hash TEXT NOT NULL,
        previous_id INTEGER,
        note TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS bank_consolidation_records (
        consolidation_id INTEGER NOT NULL,
        transaction_id INTEGER NOT NULL,
        row_hash TEXT NOT NULL,
        row_json TEXT NOT NULL,
        PRIMARY KEY (consolidation_id, transaction_id),
        FOREIGN KEY (consolidation_id) REFERENCES bank_consolidations(id)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_bank_consolidation_records_tx
       ON bank_consolidation_records (transaction_id, consolidation_id)""",
)
RECORD_FIELDS = (
    "id", "date", "amount", "currency", "accountId", "description", "reference",
    "batchId", "file", "line", "memo", "extra", "enrichers",
    "whoId", "whyId", "companyId", "payerId", "who", "why", "what",
    "company", "payer", "intercompany", "dueFrom", "dueTo", "version",
    "isCanonical",
)


def _serialize(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _hash(value):
    return sha256(_serialize(value).encode("utf-8")).hexdigest()


def _row_payload(row):
    return {key: row.get(key) for key in RECORD_FIELDS}


def _hash_row(row):
    return _hash(_row_payload(row))


def _read_latest(session):
    if not inspect(session.connection()).has_table("bank_consolidations"):
        return None, {}
    head = session.execute(text("""
        SELECT id, consolidated_at, operator_account_id, transaction_count,
               canonical_count, skipped_noncanonical, snapshot_hash,
               catalog_hash, previous_id, note
        FROM bank_consolidations ORDER BY id DESC LIMIT 1
    """)).mappings().first()
    if not head:
        return None, {}
    saved = dict(session.execute(text("""
        SELECT transaction_id, row_hash FROM bank_consolidation_records
        WHERE consolidation_id = :id
    """), {"id": head["id"]}).all())
    return dict(head), saved


def _problems(row, catalog):
    if not row.get("isCanonical", True):
        return []
    problems = []
    if row.get("whoId") not in catalog["who"]:
        problems.append("WHO mancante o non attivo")
    why_id = row.get("whyId")
    if why_id not in catalog["why"]:
        problems.append("WHY mancante o non attivo")
    if row.get("companyId") not in catalog["company"]:
        problems.append("Società di competenza mancante")
    if why_id in catalog["why"]:
        linked_what = catalog["why"][why_id].get("what")
        if linked_what and not row.get("what"):
            problems.append("WHAT contabile mancante")
    return problems


def inspect_bank(session, snapshot):
    """Read-only preview of the entire bank, not the current UI filter."""
    rows = snapshot["rows"]
    catalog = snapshot["catalog"]
    latest, saved_hashes = _read_latest(session)
    hashes = {row["id"]: _hash_row(row) for row in rows}
    catalog_hash = snapshot["catalogVersion"]
    fingerprint = _hash({
        "catalog": catalog_hash,
        "rows": sorted(hashes.items()),
    })
    consolidated = 0
    modified = 0
    new = 0
    exceptions = []
    for row in rows:
        row_hash = hashes[row["id"]]
        if latest and row["id"] in saved_hashes and row_hash == saved_hashes[row["id"]]:
            if latest["catalog_hash"] == catalog_hash:
                consolidated += 1
                state = "Consolidato"
            else:
                modified += 1
                state = "Modificato dopo consolidamento"
        elif latest and row["id"] in saved_hashes:
            modified += 1
            state = "Modificato dopo consolidamento"
        else:
            new += 1
            state = "Non consolidato"
        row["consolidationState"] = state
        row["consolidated"] = state == "Consolidato"
        if state == "Consolidato":
            row["state"] = state
        elif state == "Modificato dopo consolidamento":
            if (row.get("whoId") and row.get("whyId") and row.get("companyId")):
                row["state"] = state
        problems = _problems(row, catalog)
        if problems:
            exceptions.append({
                "id": row["id"], "date": row.get("date"), "account": row.get("account"),
                "reason": ", ".join(problems),
            })
    canonical_count = sum(1 for row in rows if row.get("isCanonical", True))
    summary = {
        "latest": latest,
        "total": len(rows),
        "canonical": canonical_count,
        "noncanonical": len(rows) - canonical_count,
        "classified": canonical_count - len(exceptions),
        "missing": len(exceptions),
        "examples": exceptions[:25],
        "consolidated": consolidated,
        "modified": modified,
        "new": new,
        "ready": bool(canonical_count and not exceptions),
        "fingerprint": fingerprint,
        "catalogHash": catalog_hash,
    }
    return summary


def _install(session):
    for statement in SCHEMA:
        session.execute(text(statement))


def consolidate(session, snapshot, *, operator_id, expected_fingerprint, note=""):
    if not isinstance(expected_fingerprint, str) or len(expected_fingerprint) != 64:
        raise ValueError("Versione di Bank mancante. Ricarica il riepilogo.")
    if not isinstance(note, str) or len(note) > 500:
        raise ValueError("La nota non può superare 500 caratteri.")
    overview = inspect_bank(session, snapshot)
    if overview["fingerprint"] != expected_fingerprint:
        raise ValueError("Bank è cambiato. Aggiorna la verifica prima di consolidare.")
    if not overview["ready"]:
        raise ValueError(
            f"Consolidamento bloccato: {overview['missing']} movimenti "
            "richiedono ancora WHO, WHY, società o WHAT obbligatorio."
        )
    _install(session)
    last = overview["latest"]
    when = datetime.now(timezone.utc).isoformat(timespec="seconds")
    result = session.execute(text("""
        INSERT INTO bank_consolidations
            (consolidated_at, operator_account_id, transaction_count,
             canonical_count, skipped_noncanonical, snapshot_hash,
             catalog_hash, previous_id, note)
        VALUES (:when, :operator, :total, :canonical, :noncanonical,
                :hash, :catalog, :previous, :note)
    """), {
        "when": when, "operator": operator_id,
        "total": overview["total"], "canonical": overview["canonical"],
        "noncanonical": overview["noncanonical"],
        "hash": overview["fingerprint"], "catalog": overview["catalogHash"],
        "previous": last["id"] if last else None, "note": note.strip(),
    })
    version = result.lastrowid
    session.execute(text("""
        INSERT INTO bank_consolidation_records
            (consolidation_id, transaction_id, row_hash, row_json)
        VALUES (:version, :id, :hash, :json)
    """), [
        {
            "version": version,
            "id": row["id"],
            "hash": _hash_row(row),
            "json": _serialize(_row_payload(row)),
        } for row in snapshot["rows"]
    ])
    return {
        "version": version, "total": overview["total"],
        "canonical": overview["canonical"], "noncanonical": overview["noncanonical"],
        "at": when, "previous": last["id"] if last else None,
        "snapshot_hash": overview["fingerprint"],
    }
