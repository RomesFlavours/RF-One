"""OpenAI Responses invoice reader (ACQ-004). No Anthropic; no silent OCR fallback.

This is a review-first adapter for the existing Purchased ingestion contract.
It sends the supplied PDF/photo, not guessed OCR text, to an OpenAI vision model.
It never invents a supplier, company, location, amount or missing page.

Enable only in isolated staging with RFONE_INVOICE_ENGINE=OPENAI and
OPENAI_API_KEY. The legacy reader remains unchanged in existing environments
until a real invoice-photo acceptance test passes.
"""
from __future__ import annotations

import base64
import io
import json
import mimetypes
import os
import urllib.error
import urllib.request
from pathlib import Path

MODEL_DEFAULT = "gpt-6.1-sol"
METHOD = "OpenAI-Responses-Vision"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
HEADER_KEYS = ("supplier_name", "document_number", "issue_date", "due_date",
               "currency", "receiver_name", "receiver_address", "bill_to",
               "ship_to", "payment_terms")
AMOUNT_KEYS = ("subtotal", "tax", "discount", "shipping", "other_charges",
               "amount_paid", "balance_due", "total")
LINE_KEYS = ("description", "supplier_item_code", "quantity", "unit_of_measure",
             "unit_price", "line_amount", "pack_size", "brand")


def _nullable_strings(keys):
    return {
        "type": "object", "additionalProperties": False,
        "properties": {k: {"type": ["string", "null"]} for k in keys},
        "required": list(keys),
    }


SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "invoices": {
            "type": "array",
            "items": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "header": _nullable_strings(HEADER_KEYS),
                    "amounts": {
                        "type": "object", "additionalProperties": False,
                        "properties": {
                            **{k: {"type": ["string", "null"]} for k in AMOUNT_KEYS},
                            "fees": {"type": "array", "items":
                                     _nullable_strings(("description", "amount"))},
                        },
                        "required": [*AMOUNT_KEYS, "fees"],
                    },
                    "lines": {"type": "array", "items": _nullable_strings(LINE_KEYS)},
                    "pages": {"type": "array", "items": {"type": "integer"}},
                    "complete": {"type": "boolean"},
                    "issues": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["header", "amounts", "lines", "pages", "complete", "issues"],
            },
        },
    },
    "required": ["invoices"],
}

INSTRUCTIONS = (
    "You extract verifiable data from US commercial supplier invoices, delivery "
    "invoices and retail receipts. Return only information visibly present in "
    "the provided document. One invoice object per actual invoice, not per "
    "page. Capture every real line INCLUDING zero-quantity lines; treat delivery "
    "charges, fuel charges, discounts and tax separately when visible. "
    "All amounts are decimal strings (e.g. '123.45'), no dollar signs; "
    "Use 'fees' for charges NOT already represented by separate document "
    "lines; never count the same fee both in an invoice line and in 'fees'. "
    "The same applies to shipping, taxes and discounts. "
    "dates MM/DD/YYYY, quantities decimal strings. Distinguish total invoice "
    "from subtotal, page subtotal, amount paid, and balance due. Never infer "
    "the legal buyer from the delivery address; preserve 'bill_to' and "
    "'ship_to' as printed. Do not multiply case packs into billed quantities. "
    "Keep each invoice line in source order. 'pages' are the 1-based source "
    "page indices used for this invoice. Mark complete=false and explain in "
    "'issues' if the file is visibly missing pages (e.g. Page 1 of 2), "
    "continuation indicated, unreadable text, conflicting values, or totals "
    "do not reconcile. For illegible fields use null, not a guess. "
    "If no actual invoice content is recognizable, return invoices=[]."
)


class OpenAIInvoiceError(RuntimeError):
    pass


def _input_part(path: Path) -> dict:
    suffix = path.suffix.lower()
    raw = path.read_bytes()
    if not raw or len(raw) > 20 * 1024 * 1024:
        raise OpenAIInvoiceError("Empty or oversized document (20 MB limit).")
    if suffix == ".pdf":
        return {"type": "input_file", "filename": path.name,
                "file_data": "data:application/pdf;base64," +
                base64.b64encode(raw).decode("ascii")}
    if suffix not in IMAGE_SUFFIXES:
        raise OpenAIInvoiceError("Unsupported document type.")
    if suffix in {".bmp", ".tif", ".tiff"}:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as im:
            converted = io.BytesIO()
            im.convert("RGB").save(converted, format="PNG")
            raw = converted.getvalue()
        mime = "image/png"
    else:
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    return {"type": "input_image", "image_url":
            "data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii"),
            "detail": "high"}


def _page_count(path: Path) -> int:
    if path.suffix.lower() != ".pdf":
        return 1
    import pdfplumber
    with pdfplumber.open(str(path)) as pdf:
        return len(pdf.pages)


def _response_text(payload: dict) -> str:
    parts = [
        c.get("text", "") for item in payload.get("output", [])
        for c in item.get("content", [])
        if c.get("type") == "output_text"
    ]
    if not parts:
        raise OpenAIInvoiceError("OpenAI returned no structured invoice text.")
    return "".join(parts)


def _call_openai(part: dict, *, api_key: str, model: str, post=None) -> dict:
    request_body = {
        "model": model,
        "store": False,
        "instructions": INSTRUCTIONS,
        "input": [{"role": "user", "content": [
            {"type": "input_text", "text": "Read this supplier document for RF-One Purchasing."},
            part,
        ]}],
        "text": {"format": {
            "type": "json_schema", "name": "rfone_invoice_v1",
            "strict": True, "schema": SCHEMA,
        }},
    }
    req = urllib.request.Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(request_body).encode("utf-8"),
        headers={"Authorization": "Bearer " + api_key,
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        if post is None:
            with urllib.request.urlopen(req, timeout=100) as resp:
                data = resp.read()
        else:
            data = post(req)
        response = json.loads(data)
        return json.loads(_response_text(response))
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        # Do not include the request or secret in error messages or logs.
        raise OpenAIInvoiceError("OpenAI invoice extraction failed (" +
                                 type(exc).__name__ + ").") from None


def read_document(path: str, *, api_key=None, model=None, post=None):
    """Return document_reader.ReadResult, preserving its existing contract."""
    from document_reader import ReadInvoice, ReadResult, DocumentReadError
    key = api_key or os.environ.get("OPENAI_API_KEY", "")
    if not key:
        raise DocumentReadError("OpenAI invoice API key is not configured.")
    p = Path(path)
    try:
        pages_total = _page_count(p)
        if pages_total < 1:
            raise OpenAIInvoiceError("The document has no pages.")
        parsed = _call_openai(
            _input_part(p), api_key=key,
            model=model or os.environ.get("RFONE_OPENAI_INVOICE_MODEL", MODEL_DEFAULT),
            post=post,
        )
        items = parsed.get("invoices")
        if not isinstance(items, list) or not items:
            raise OpenAIInvoiceError("No identifiable invoices in the document.")
        result = []
        for item in items:
            pages = item["pages"]
            if not pages or any(type(n) is not int or n < 1 or n > pages_total for n in pages):
                raise OpenAIInvoiceError("OpenAI returned invalid source page references.")
            lines = [{**line, "unit": line.get("unit_of_measure"),
                      "page": pages[0]} for line in item["lines"]]
            issues = list(item.get("issues") or [])
            if not item["complete"]:
                issues.append("The document is incomplete or needs human review.")
            header, amounts = item["header"], item["amounts"]
            raw_text = " ".join(filter(None, [header.get("supplier_name"),
                header.get("document_number"), *[x.get("description") for x in lines]]))
            label = None
            if len(items) > 1:
                label = "p" + str(min(pages))
                if len(pages) > 1:
                    label += "-" + str(max(pages))
            result.append(ReadInvoice(
                header=header, lines=lines, amounts=amounts, pages=pages,
                raw_text=raw_text, provenance={"provider": "OpenAI",
                    "model": model or os.environ.get("RFONE_OPENAI_INVOICE_MODEL", MODEL_DEFAULT)},
                conflicts=issues, unreadable=[], page_range_label=label,
            ))
        return ReadResult(METHOD, pages_total, list(range(1, pages_total + 1)),
                          result, {"provider": METHOD, "invoices": parsed["invoices"]})
    except OpenAIInvoiceError as exc:
        raise DocumentReadError(str(exc)) from None
