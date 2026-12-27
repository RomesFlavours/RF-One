"""Purchasing V1 business rules. No Bank, MyRF or HTTP dependency."""
from __future__ import annotations
import hashlib
import json
import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

HEADER_KEYS = (
    ("supplier_name", "Supplier"), ("invoice_number", "Invoice number"),
    ("invoice_date", "Invoice date"), ("due_date", "Due date"),
    ("bill_to", "Bill To"), ("ship_to", "Ship To"),
    ("subtotal", "Subtotal"), ("tax", "Tax"),
    ("total", "Invoice total"), ("currency", "Currency"),
    ("payment_terms", "Terms"),
)
HEADER_NAMES = [k for k, _ in HEADER_KEYS]
ALLOWED_KINDS = {"PRODUCT", "SURCHARGE", "TAX", "DISCOUNT", "SERVICE"}


def norm(value):
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^A-Z0-9]+", " ", text.upper()).strip()


def cents(raw):
    if raw is None or str(raw).strip() == "": return None
    try:
        v = Decimal(str(raw).replace("$", "").replace(",", "").strip())
        if not v.is_finite(): return None
        return int((v * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError): return None


def quantity(raw):
    if raw is None or str(raw).strip() == "": return None
    try:
        d = Decimal(str(raw).strip())
        if not d.is_finite() or d < 0 or d.as_tuple().exponent < -4: return None
        return d
    except (InvalidOperation, ValueError): return None


def source_hash(blobs):
    h = hashlib.sha256()
    for blob in blobs:
        h.update(len(blob).to_bytes(8, "big"))
        h.update(blob)
    return h.hexdigest()


def commercial_hash(supplier_id, company_id, header):
    invoice_no = norm(header.get("invoice_number"))
    when = (header.get("invoice_date") or "").strip()
    amount = cents(header.get("total"))
    if not invoice_no or not when or amount is None: raise ValueError("Missing commercial identity")
    return hashlib.sha256(json.dumps([supplier_id, company_id, invoice_no, when, amount], separators=(",", ":")).encode()).hexdigest()


def box_valid(b):
    return isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) and 0 <= v <= 1000 for v in b) and b[2] > b[0] and b[3] > b[1]


def confidence(extraction):
    """Transparent heuristic; never present as probability / model certainty."""
    header = extraction.get("header") or {}
    scores = {}
    for k in HEADER_NAMES:
        f = next((x for x in extraction.get("fields", []) if x.get("key") == k), None)
        if f:
            n = {"CLEAR": 88, "UNCERTAIN": 58, "ILLEGIBLE": 20}.get(f.get("readability"), 45)
            if not box_valid(f.get("bbox")): n = min(n, 60)
            if not f.get("text"): n = min(n, 35)
        else: n = 30 if not header.get(k) else 56
        scores[k] = n
    line_scores = []
    issues = list(extraction.get("issues") or [])
    for line in extraction.get("lines") or []:
        n = {"CLEAR": 87, "UNCERTAIN": 56, "ILLEGIBLE": 18}.get(line.get("readability"), 45)
        if not box_valid(line.get("bbox")): n = min(n, 60)
        q, unit, total = quantity(line.get("quantity")), cents(line.get("unit_price")), cents(line.get("amount"))
        if q is not None and unit is not None and total is not None:
            if abs(int((q * unit).quantize(Decimal(1), rounding=ROUND_HALF_UP)) - total) > 2:
                n = min(n, 42)
                issues.append("Quantity × unit price differs from line amount")
        line_scores.append(n)
    crucial = [scores[k] for k in ("supplier_name", "invoice_number", "invoice_date", "total")]
    result = min(crucial + line_scores) if line_scores else min(crucial)
    if not extraction.get("complete", False): result = min(result, 30)
    if issues: result = min(result, 65)
    return {"score": result, "fields": scores, "lines": line_scores, "issues": issues,
            "method": "HEURISTIC_NOT_CALIBRATED_PROBABILITY"}


def arithmetic(review):
    lines, hdr = review.get("lines", []), review.get("header", {})
    total = cents(hdr.get("total"))
    if total is None or not lines:
        return {"status": "UNVERIFIED", "reason": "Invoice total or line amounts absent"}
    sum_minor = 0
    for row in lines:
        amount = cents(row.get("amount"))
        if amount is None: return {"status": "UNVERIFIED", "reason": "Unverifiable line amount"}
        if row.get("kind") == "DISCOUNT" and amount > 0: amount = -amount
        sum_minor += amount
    if not any(row.get("kind") == "TAX" for row in lines):
        tax = cents(hdr.get("tax"))
        if tax is not None: sum_minor += tax
    diff = total - sum_minor
    return {"status": "OK" if abs(diff) <= 2 else "MISMATCH", "difference_minor": diff,
            "computed_minor": sum_minor, "total_minor": total}


def validate_review(extraction, header, lines, *, supplier_id, company_id, location_id=None, incomplete_note="", exception_note=""):
    if not supplier_id or not company_id: raise ValueError("Choose a Supplier and legal buyer separately")
    for k in HEADER_NAMES: header[k] = str(header.get(k) or "").strip() or None
    if not header.get("invoice_number"): raise ValueError("Invoice number required")
    if not header.get("invoice_date"): raise ValueError("Invoice date required")
    for key in ("invoice_date", "due_date"):
        if header.get(key):
            try: date.fromisoformat(header[key])
            except ValueError: raise ValueError(f"{key} must be YYYY-MM-DD")
    if cents(header.get("total")) is None: raise ValueError("Invoice total required")
    origin = extraction.get("lines") or []
    if not lines or len(lines) != len(origin): raise ValueError("Every extracted line must be preserved")
    validated = []
    for i, line in enumerate(lines):
        description = str(line.get("description") or "").strip()
        if not description: raise ValueError(f"Line {i+1}: description required")
        q = str(line.get("quantity") or "").strip() or None
        if q is not None and quantity(q) is None: raise ValueError(f"Line {i+1}: invalid quantity")
        amount = str(line.get("amount") or "").strip() or None
        if amount is not None and cents(amount) is None: raise ValueError(f"Line {i+1}: invalid amount")
        price = str(line.get("unit_price") or "").strip() or None
        if price is not None and cents(price) is None:
            raise ValueError(f"Line {i+1}: invalid unit price")
        item_code = str(line.get("item_code") or origin[i].get("item_code") or "").strip()[:100]
        pack_size = str(line.get("pack_size") or origin[i].get("pack_size") or "").strip()[:150]
        kind = (origin[i].get("kind") or "PRODUCT").upper()
        if kind not in ALLOWED_KINDS: kind = "PRODUCT"
        validated.append({"index": i, "description": description, "quantity": q,
                          "unit": str(line.get("unit") or "").strip() or None,
                          "unit_price": price,
                          "amount": amount, "kind": kind, "source_page": origin[i].get("page"),
                          "source_item_code": item_code or None,
                          "source_pack_size": pack_size or None})
    reviewed = {"header": header, "lines": validated, "supplier_id": supplier_id,
                "company_id": company_id, "location_id": location_id or None}
    check = arithmetic(reviewed)
    reviewed["arithmetic"] = check
    reviewed["complete_source"] = extraction.get("complete", False)
    reviewed["incomplete_note"] = incomplete_note.strip()
    reviewed["exception_note"] = exception_note.strip()
    if not extraction.get("complete", False):
        if not incomplete_note.strip(): raise ValueError("Document incomplete: specify missing pages or ambiguities")
        state = "PARTIAL"
    elif check["status"] != "OK":
        if not exception_note.strip(): raise ValueError("Arithmetic discrepancy requires operator explanation")
        state = "EXCEPTION"
    else:
        state = "VERIFIED"
    return state, reviewed


def expected_physical_lines(confirmed):
    return [line for line in confirmed.get("lines", []) if line.get("kind") == "PRODUCT" and quantity(line.get("quantity")) != 0]


def validate_receiving(confirmed, observed):
    expected = expected_physical_lines(confirmed)
    indexed = {}
    for r in observed:
        idx = r.get("index")
        if not isinstance(idx, int) or idx in indexed: raise ValueError("Invalid or duplicate receiving index")
        indexed[idx] = r
    if set(indexed) != {x["index"] for x in expected}:
        raise ValueError("Every physical line requires its own observed quantity")
    result, discrepancies = [], False
    for line in expected:
        i = line["index"]
        r = indexed[i]
        received = quantity(r.get("received"))
        damaged = quantity(r.get("damaged", "0"))
        billed = quantity(line.get("quantity"))
        if received is None or damaged is None or damaged > received:
            raise ValueError(f"Invalid receiving quantities for line {i+1}")
        diff = received - billed if billed is not None else None
        note = str(r.get("note") or "").strip()
        photo = r.get("photo_key")
        if (diff is None or diff != 0) and not note: raise ValueError(f"Explain difference for line {i+1}")
        if damaged > 0 and not photo: raise ValueError(f"Damage photo required for line {i+1}")
        if damaged > 0 or diff is None or diff != 0: discrepancies = True
        result.append({"index": i, "description": line["description"], "billed": str(billed) if billed is not None else None,
                       "received": str(received), "damaged": str(damaged), "difference": str(diff) if diff is not None else None,
                       "note": note, "photo_key": photo})
    return ("WITH_DIFFERENCES" if discrepancies else "VERIFIED"), result
