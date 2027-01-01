"""Revisioned, editable review-analysis guidance.

In the no-login preview all edits are DEMO ONLY and stored only in the
isolated staging DynamoDB table. Do not mount this endpoint on a real
customer/employee environment without Registry roles and authorization.
"""
from __future__ import annotations

from datetime import datetime, timezone
from botocore.exceptions import ClientError

DEFAULTS = {
    "italian_dining": (
        "Rome's Flavours presents traditional Italian dining as antipasto, primo (pasta), "
        "secondo and dolce. Pasta can be part of a complete multi-course meal rather "
        "than the oversized single-course main dish some American guests expect. "
        "Do not claim every diner orders all courses, or that every portion is correct."
    ),
    "kitchen_quality": (
        "Whenever a guest wants a larger portion, flag a BOH standard portion-weight/"
        "recipe check before treating it as a defect; verify the served plate against "
        "Kitchen's actual current approved recipe, not an AI guess. Praise dishes "
        "individually. Do not promise modifications to traditional recipes."
    ),
    "foh_explanation": (
        "A mismatch in portion expectations may signal an FOH opportunity to explain "
        "antipasto, primo, secondo, dolce, Italian portion conventions, and the restaurant's "
        "authenticity before ordering. Flag it as an inference to verify, never assert "
        "the server failed to explain unless the guest explicitly says so."
    ),
    "educational_points": (
        "For a future human-approved reply, identify concise useful background points "
        "that answer the actual guest concern without defensiveness. Acknowledge the "
        "guest's experience, never scold them, do not write the reply here."
    ),
}
MAX_GUIDANCE_LENGTH = 1800
MAX_REVISIONS = 100
CURRENT_KEY = "INSTRUCTIONS#REVIEW_ANALYSIS#CURRENT"


def guidance(table):
    result = table.get_item(Key={"id": CURRENT_KEY}, ConsistentRead=True).get("Item")
    if not result:
        return {"version": 0, "sections": dict(DEFAULTS), "updated_at": "", "updated_by": "RF-One defaults", "scope": "DEMO"}
    sections = result.get("sections", {})
    return {
        "version": int(result.get("version", 0)),
        "sections": {key: str(sections.get(key) or DEFAULTS[key])[:MAX_GUIDANCE_LENGTH] for key in DEFAULTS},
        "updated_at": result.get("updated_at", ""),
        "updated_by": result.get("updated_by", "UAT Reviewer"),
        "scope": "DEMO",
    }


def update_guidance(table, incoming, expected_version, actor):
    """Optimistic concurrency and append-only versioned snapshot."""
    from decimal import Decimal
    text = {}
    for key in DEFAULTS:
        value = str(incoming.get(key) or "").strip()
        if not value or len(value) > MAX_GUIDANCE_LENGTH:
            raise ValueError(f"Each instruction must contain 1–{MAX_GUIDANCE_LENGTH} characters.")
        text[key] = value
    try:
        before = guidance(table)
        version = before["version"]
        if version != int(expected_version):
            raise ValueError("Instructions changed in another session. Reload before saving.")
        if version >= MAX_REVISIONS:
            raise ValueError("This demo has reached its version limit.")
        next_version = version + 1
        when = datetime.now(timezone.utc).isoformat(timespec="seconds")
        snapshot = {
            "id": f"INSTRUCTIONS#REVIEW_ANALYSIS#REV#{next_version:04d}",
            "kind": "guidance_revision", "version": next_version,
            "sections": text, "updated_at": when, "updated_by": actor[:100],
        }
        table.put_item(Item=snapshot, ConditionExpression="attribute_not_exists(id)")
        # Do not overwrite a newer configuration. The real deployment must
        # use a transaction for revision+pointer atomicity.
        current = {
            "id": CURRENT_KEY, "kind": "guidance_current", "version": next_version,
            "sections": text, "updated_at": when, "updated_by": actor[:100],
        }
        if version:
            table.put_item(
                Item=current, ConditionExpression="version=:old",
                ExpressionAttributeValues={":old": version}
            )
        else:
            table.put_item(Item=current, ConditionExpression="attribute_not_exists(id)")
        return {"version": next_version, "sections": text, "updated_at": when, "updated_by": actor[:100]}
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise ValueError("Instructions changed since the page loaded; reload and try again.") from exc
        raise


def history(table, count=10):
    # Small capped preview only. A production implementation needs indexed
    # temporal listing and authorized readership.
    items = table.scan(ProjectionExpression="id,kind,version,updated_at,updated_by",
                       FilterExpression="kind=:kind",
                       ExpressionAttributeValues={":kind": "guidance_revision"}, Limit=150).get("Items", [])
    return sorted(items, key=lambda x:int(x.get("version", 0)), reverse=True)[:count]
