"""Optional Purchasing supplier suggestions for RF1 World Bank staging.

Bank remains standalone. Only GET unknown-WHO movements can consult a
read-only optional S3 catalog published by Purchasing. No Bank WHO/WHY,
allocations, or reconciliation records are changed, ever.

This file is staged as an adapter on the *separate* Bank runtime; it is not
imported by the Bank core in standalone releases.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import unicodedata
from datetime import datetime

from flask import abort, render_template_string, request
from sqlalchemy import text

log = logging.getLogger("rfone.bank.optional_purchasing")
SCHEMA = "rfone.purchasing.supplier-evidence.v1"


def normalize(value: str | None) -> str:
    txt = unicodedata.normalize("NFKD", value or "")
    txt = "".join(c for c in txt if not unicodedata.combining(c))
    return re.sub(r"[^A-Z0-9]+", " ", txt.upper()).strip()


def candidate_matches(snapshot: dict | None, descriptor: str | None, limit: int = 5) -> list[dict]:
    """Commercial evidence only, NEVER a WHO match or accounting decision."""
    if not snapshot or snapshot.get("schema") != SCHEMA:
        return []
    normalized = normalize(descriptor)
    if not normalized or len(normalized) < 3:
        return []
    hits = []
    for item in snapshot.get("suppliers", []):
        keys = [(item.get("identity_key") or normalize(item.get("name")), item.get("name"))]
        keys += [(a.get("normalized") or normalize(a.get("value")), a.get("value"))
                 for a in item.get("aliases", [])]
        best = None
        for key, evidence in keys:
            key = normalize(key)
            if not key:
                continue
            if normalized == key:
                kind = "EXACT"
            elif len(key) >= 7 and (" " + key + " ") in (" " + normalized + " "):
                kind = "POSSIBLE"
            else:
                continue
            rank = 0 if kind == "EXACT" else 1
            if best is None or rank < best[0]:
                best = (rank, kind, evidence)
        if best is not None:
            hits.append({
                "_rank": best[0], "supplier_name": item.get("name"),
                "supplier_id": item.get("supplier_id"),
                "identity_status": "CANONICAL",
                "match": best[1], "evidence": best[2],
            })
    for old in snapshot.get("unverified_legacy", []):
        key = normalize(old.get("identity_key") or old.get("name"))
        if not key:
            continue
        kind = ("EXACT" if key == normalized else
                "POSSIBLE" if len(key) >= 7 and (" " + key + " ") in (" " + normalized + " ")
                else None)
        if kind:
            hits.append({
                "_rank": 2 if kind == "EXACT" else 3,
                "supplier_name": old.get("name"),
                "supplier_id": None, "legacy_supplier_id": old.get("legacy_supplier_id"),
                "identity_status": "LEGACY_UNVERIFIED", "match": kind,
                "evidence": old.get("name"),
            })
    hits.sort(key=lambda v: (v["_rank"], str(v["supplier_name"]).upper()))
    return [{k: v for k, v in hit.items() if k != "_rank"} for hit in hits[:limit]]


class OptionalPurchasingCatalog:
    """At most one private S3 read per TTL; absent/offline => no suggestions."""

    def __init__(self, bucket: str | None, key: str | None, *, client=None, ttl_s=60):
        self.bucket = (bucket or "").strip()
        self.key = (key or "").strip()
        self._s3 = client
        self.ttl_s = max(5, int(ttl_s))
        self._cache = None
        self._until = 0.0
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return (self.bucket.startswith("rfone-staging-") and
                self.key.startswith("purchasing-bridge/private/"))

    def snapshot(self):
        if not self.enabled:
            return None
        with self._lock:
            if time.monotonic() < self._until:
                return self._cache
            self._until = time.monotonic() + self.ttl_s
            try:
                if self._s3 is None:
                    import boto3
                    self._s3 = boto3.client("s3", region_name="us-east-1")
                r = self._s3.get_object(Bucket=self.bucket, Key=self.key)
                content = r["Body"].read(1024 * 1024 + 1)
                if len(content) > 1024 * 1024:
                    raise ValueError("Supplier catalog over size limit")
                payload = json.loads(content)
                if payload.get("schema") != SCHEMA:
                    raise ValueError("Supplier catalog schema mismatch")
                self._cache = payload
            except Exception:
                self._cache = None
                log.warning("BANK_OPTIONAL_PURCHASING_UNAVAILABLE (Bank remains operational)")
            return self._cache


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Supplier evidence · Bank staging</title>
<style>
body{font:15px/1.45 system-ui;margin:24px auto;max-width:1150px;padding:0 14px;color:#253545;background:#f7f9fb}
a{color:#164e7e}h1{margin:2px 0 6px}.muted{color:#637487}
table{width:100%;border-collapse:collapse;background:white}td,th{padding:10px;border-bottom:1px solid #d8e1e9;text-align:left;vertical-align:top}
small{display:block;color:#607182}.box{background:white;border:1px solid #d7e0e7;border-radius:12px;padding:15px;margin:14px 0}
.tag{font-size:12px;padding:3px 7px;border-radius:5px;background:#e8eef3}
</style></head><body>
<a href="/bank/movimenti">← Bank movements</a>
<h1>Supplier evidence (optional)</h1>
<p class="muted">Only movements with an unknown Bank WHO. Purchasing suggests possible vendors; Bank owns WHO and WHY. No decisions are saved here.</p>
{% if not enabled %}<div class="box">Purchasing is not connected. Bank remains fully operational.</div>{% elif not available %}
<div class="box">The optional Purchasing supplier catalog is unavailable. Bank remains fully operational.</div>
{% else %}<div class="box">Purchasing snapshot: {{ generated_at or "Unknown" }} · Read-only</div>{% endif %}
<table><thead><tr><th>Bank movement</th><th>Unrecognized WHO descriptor</th><th>Purchasing supplier suggestions</th></tr></thead>
<tbody>
{% for entry in rows %}
<tr><td>#{{ entry.id }}<small>{{ entry.amount }}</small></td><td>{{ entry.descriptor }}</td>
<td>{% if entry.suggestions %}
{% for c in entry.suggestions %}
<div><strong>{{ c.supplier_name }}</strong> <span class="tag">{{ c.match }}</span>
<small>{{ c.identity_status }} · source: {{ c.evidence }}</small></div>
{% endfor %}{% else %}<span class="muted">No supplier candidates</span>{% endif %}</td></tr>
{% else %}<tr><td colspan="3">No unresolved WHO movements in the selected sample.</td></tr>{% endfor %}
</tbody></table>
<p class="muted">Displays up to 25 most recent unresolved movements. Suggestions are not confirmation of any WHO. Non-vendor WHO are normal and need no Supplier match.</p>
</body></html>"""


def register_optional_purchasing_bank_stage(app, *, SessionFactory):
    """Mount a single read-only, staging-only Bank review; no Bank DB writes."""
    if os.environ.get("BANK_PURCHASING_ENABLED", "") != "1":
        # Unlicensed / absent Purchasing => no routes, no imports, no calls.
        return
    catalog = OptionalPurchasingCatalog(
        os.environ.get("BANK_PURCHASING_INDEX_BUCKET"),
        os.environ.get("BANK_PURCHASING_INDEX_KEY"),
    )

    @app.get("/bank/supplier-evidence")
    def bank_supplier_evidence():
        # The staging Bank wrapper's global before_request validates RF1 World
        # SSO for all /bank paths, including this route, before it can run.
        with SessionFactory() as db:
            rows = db.execute(text("""
                SELECT t.id, t.description_original, t.amount_minor
                FROM financial_transactions AS t
                LEFT JOIN bank_transaction_explanations AS e ON e.id=t.explanation_id
                WHERE e.occurrence_id IS NULL
                  AND t.description_original IS NOT NULL
                ORDER BY t.id DESC LIMIT 25
            """)).mappings().all()
        snapshot = catalog.snapshot()
        records = [{
            "id": int(row["id"]),
            "descriptor": str(row["description_original"] or ""),
            "amount": ("$%.2f" % (int(row["amount_minor"] or 0) / 100.0)),
            "suggestions": candidate_matches(snapshot, row["description_original"]),
        } for row in rows]
        return render_template_string(PAGE, enabled=catalog.enabled,
                                      available=(snapshot is not None),
                                      generated_at=snapshot.get("generated_at") if snapshot else None,
                                      rows=records)

    @app.get("/bank/invoice-evidence")
    def bank_invoice_evidence():
        # This is strictly a review/consultation screen. Bank alone reconciles.
        snapshot=catalog.snapshot()
        invoices=(snapshot or {}).get("confirmed_invoices") or []
        with SessionFactory() as db:
            movements=db.execute(text("""
                SELECT t.id,t.description_original,t.amount_minor
                FROM financial_transactions t
                ORDER BY t.id DESC LIMIT 150
            """)).mappings().all()
        matches=[]
        for tx in movements:
            descriptor=normalize(tx["description_original"] or "")
            amount=abs(int(tx["amount_minor"] or 0))
            for invoice in invoices:
                total=invoice.get("total_minor")
                if total is None or abs(int(total)-amount)>2:
                    continue
                supplier=next((v for v in (snapshot or {}).get("suppliers",[])
                               if v.get("supplier_id")==invoice.get("supplier_id")),None)
                if supplier is None:continue
                names=[supplier.get("identity_key")]+[
                    a.get("normalized") for a in supplier.get("aliases",[])]
                if not any((n and len(normalize(n))>=6 and
                            (" "+normalize(n)+" ") in (" "+descriptor+" "))
                           for n in names):
                    continue
                matches.append({"transaction_id":tx["id"],
                    "descriptor":tx["description_original"],
                    "invoice":invoice,"supplier":supplier.get("name")})
                if len(matches)>=30:break
            if len(matches)>=30:break
        tpl="""<!doctype html><html><head><title>Invoice evidence · RF Bank</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font:15px system-ui;max-width:1100px;margin:30px auto;padding:0 16px}
table{width:100%;border-collapse:collapse}td,th{padding:10px;border-bottom:1px solid #ddd;text-align:left}
small{color:#667}a{color:#145987}.note{padding:12px;background:#edf3f8;border-radius:8px}</style></head><body>
<p><a href="/bank/movimenti">Bank movements</a> ·
<a href="/bank/supplier-evidence">Supplier evidence</a></p>
<h1>Commercial invoice evidence (optional)</h1>
<p class="note">Human-confirmed invoices from Purchasing only. No WHO or WHY is
written here. Matching amount/vendor is a candidate, not proof of payment.</p>
<p>{{ invoices|length }} verified invoice documents supplied by Purchasing.
{% if not snapshot %}Purchasing not currently available. Bank remains independent.{% endif %}</p>
<table><thead><tr><th>Supplier / Invoice</th><th>Buyer / date</th>
<th>Total</th><th>Suggested movement by name + amount</th></tr></thead><tbody>
{% for invoice in invoices %}
{% set same=matches|selectattr('invoice.invoice_id','equalto',invoice.invoice_id)|list %}
<tr><td>{{ invoice.invoice_number }} · Supplier #{{ invoice.supplier_id }}
<small>{{ invoice.items|length }} commercial lines, {{ invoice.receiving_status }}</small></td>
<td>{{ invoice.buyer_company or 'Buyer unresolved' }} · {{ invoice.invoice_date }}</td>
<td>{% if invoice.total_minor is not none %}\${{ '%.2f'|format(invoice.total_minor/100) }}{% else %}—{% endif %}</td>
<td>{% for match in same %}Tx #{{ match.transaction_id }}<small>{{ match.descriptor }}</small>
{% else %}No verified candidate{% endfor %}</td></tr>
{% else %}<tr><td colspan="4">No verified invoices have been published by Purchasing yet.</td></tr>{% endfor %}
</tbody></table>
</body></html>"""
        return render_template_string(tpl,snapshot=snapshot,invoices=invoices[:80],matches=matches)

    @app.after_request
    def supplier_evidence_link(response):
        # Small unobtrusive link in the existing Bank review workflow only.
        if (request.method == "GET" and request.path in
                ("/bank/movimenti", "/bank/review") and
                response.status_code == 200 and response.mimetype == "text/html"
                and not response.direct_passthrough):
            badge = (b'<a href="/bank/supplier-evidence" style="position:fixed;'
                     b'left:10px;bottom:8px;z-index:9999;padding:7px 11px;'
                     b'background:#183f62;color:white;border-radius:7px;'
                     b'font:13px system-ui">Suppliers (optional)</a><a href="/bank/invoice-evidence" '
                     b'style="position:fixed;left:200px;bottom:8px;z-index:9999;padding:7px 11px;'
                     b'background:#183f62;color:white;border-radius:7px;font:13px system-ui">Invoices</a></body>')
            data = response.get_data()
            if b"</body>" in data:
                response.set_data(data.replace(b"</body>", badge, 1))
        return response
