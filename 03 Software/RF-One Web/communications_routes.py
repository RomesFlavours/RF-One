"""RF Communications Desk — staging-only, owner/admin UAT.

The workspace is multi-channel in its data model. Provider connectors are
intentionally DISCONNECTED until consent, contracts and credentials are in
place. No outbound communication or AI generation is implemented.
Test conversations live in a separate staging-only DynamoDB table.
"""
from __future__ import annotations

import io
import os
import uuid
from collections import Counter
from decimal import Decimal
from datetime import datetime, timezone
from functools import wraps
from PIL import Image, ImageOps, UnidentifiedImageError

import boto3
from botocore.exceptions import ClientError
from boto3.dynamodb.conditions import Key
from flask import abort, flash, redirect, render_template, request, send_file, url_for

CHANNELS = (
    ("google", "Google Reviews"), ("yelp", "Yelp"), ("email", "Email"),
    ("messenger", "Messenger"), ("instagram", "Instagram"),
    ("whatsapp", "WhatsApp"), ("website", "Website"),
    ("opentable", "OpenTable"), ("other", "Other"),
)
CHANNEL_MAP = dict(CHANNELS)
LOCATIONS = {"WP": "Winter Park", "MD": "Mount Dora"}
STATUSES = {
    "to_handle": "To handle", "in_progress": "In progress",
    "waiting_customer": "Waiting for guest", "escalated": "Escalated",
    "completed": "Completed",
}
TABLE_ENV = "RFONE_COMMUNICATIONS_STAGE_TABLE"
IMAGE_BUCKET_ENV = "RFONE_COMMUNICATIONS_STAGE_IMAGE_BUCKET"
MAX_UPLOAD_BYTES = 4 * 1024 * 1024

def is_production():
    return (os.getenv("RFONE_COMMUNICATIONS_PRODUCTION_ENABLED") == "1"
            and os.getenv("RFONE_STAGING_WORLD_MODE") != "1")

def communications_enabled():
    return is_production() or os.getenv("RFONE_STAGING_WORLD_MODE") == "1"

MAX_ITEMS = 600


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_text(value, limit=500):
    return (value or "").strip()[:limit]


def aggregate(conversations):
    by_site = {}
    for code in LOCATIONS:
        rows = [r for r in conversations if r.get("location") == code]
        rating_values = [int(r["rating"]) for r in rows if isinstance(r.get("rating"), (int, Decimal)) and 1 <= r["rating"] <= 5]
        by_site[code] = {
            "total": len(rows),
            "pending": sum(r.get("status") != "completed" for r in rows),
            "completed": sum(r.get("status") == "completed" for r in rows),
            "rating": round(sum(rating_values) / len(rating_values), 2) if rating_values else None,
        }
    return by_site


def validate_input(location, channel, body, has_image=False):
    if location not in LOCATIONS:
        return "Choose Winter Park or Mount Dora."
    if channel not in CHANNEL_MAP:
        return "Choose a supported communication channel."
    if (not body or not body.strip()) and not has_image:
        return "Paste the communication text or attach a screenshot."
    if len(body) > 8000:
        return "Maximum communication length is 8,000 characters."
    return None


def get_table():
    name = os.getenv(TABLE_ENV, "").strip()
    if is_production():
        if name != "rfone-communications-production":
            raise RuntimeError("Production communications table configuration is invalid.")
    elif not name.startswith("rfone-staging-"):
        raise RuntimeError("Staging communications storage is not configured.")
    return boto3.resource("dynamodb", region_name=os.getenv("AWS_REGION", "us-east-1")).Table(name)



def image_bucket_name():
    name = os.getenv(IMAGE_BUCKET_ENV, "").strip()
    if is_production():
        if name != "rfone-communications-production-images-418674484214-us-east-1":
            raise RuntimeError("Production screenshot storage configuration is invalid.")
    elif not name.startswith("rfone-staging-communications-images-"):
        raise RuntimeError("A separate private staging image bucket is required.")
    return name


def process_image(upload):
    """Accept a screenshot, validate content and strip metadata by re-encoding."""
    if upload is None or not upload.filename:
        return None
    raw = upload.stream.read(MAX_UPLOAD_BYTES + 1)
    if not raw or len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("Screenshot exceeds the 4 MB limit.")
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.format not in ("JPEG", "PNG", "WEBP"):
                raise ValueError("Only JPG, PNG or WebP images are supported.")
            if im.width * im.height > 12_000_000:
                raise ValueError("Image is too large; use a smaller screenshot.")
            clean = ImageOps.exif_transpose(im)
            clean.thumbnail((1800, 1800))
            clean = clean.convert("RGB")
            output = io.BytesIO()
            clean.save(output, format="JPEG", quality=83, optimize=True)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("The file is not a valid supported screenshot.") from exc


def s3():
    return boto3.client("s3", region_name=os.getenv("AWS_REGION", "us-east-1"))


def list_conversations(table):
    output = []
    params = {"Limit": 200}
    while True:
        data = table.scan(**params)
        output.extend(x for x in data.get("Items", []) if x.get("kind") == "conversation")
        if len(output) >= MAX_ITEMS or not data.get("LastEvaluatedKey"):
            break
        params["ExclusiveStartKey"] = data["LastEvaluatedKey"]
    return sorted(output[:MAX_ITEMS], key=lambda x: x.get("created_at", ""), reverse=True)


def read_conversation(table, record_id):
    if not record_id.startswith("CONV#"):
        abort(404)
    record = table.get_item(Key={"id": record_id}, ConsistentRead=True).get("Item")
    if not record or record.get("kind") != "conversation":
        abort(404)
    return record


def events_for(table, record_id):
    result = table.query(
        IndexName="parent-index",
        KeyConditionExpression=Key("parent").eq(record_id),
        ScanIndexForward=False,
        Limit=30,
    )
    return result.get("Items", [])


def write_event(table, record_id, action, actor, description):
    when = utc_now()
    table.put_item(Item={
        "id": f"EVT#{uuid.uuid4().hex}", "parent": record_id, "kind": "event",
        "at": when, "action": safe_text(action, 80),
        "actor": safe_text(actor, 100), "description": safe_text(description, 600),
    })


def make_conversation(*, location, channel, sender, body, subject="", contact_ref="", rating=None, sample=True, record_id=None, image_key="", source_url="", entry_method="test_fixture"):
    err = validate_input(location, channel, body, has_image=bool(image_key))
    if err:
        raise ValueError(err)
    if rating is not None and (not isinstance(rating, int) or rating < 1 or rating > 5):
        raise ValueError("Rating must be from 1 to 5.")
    now = utc_now()
    return {
        "id": record_id or f"CONV#{uuid.uuid4().hex}", "kind": "conversation",
        "location": location, "channel": channel, "sender": safe_text(sender, 160) or "Unknown guest",
        "subject": safe_text(subject, 240), "body": safe_text(body, 8000),
        "contact_ref": safe_text(contact_ref, 200), "rating": rating,
        "entry_method": entry_method, "source_url": safe_text(source_url, 500),
        "image_key": image_key, "image_text_status": "not_extracted" if image_key else "not_applicable",
        "status": "to_handle", "assignee": "", "internal_note": "",
        "reply_draft": "", "created_at": now, "updated_at": now,
        "completed_at": "", "sample": bool(sample), "version": 1,
        "outbound_status": "not_sent",
    }


def register_communications_routes(app, *, require_login, load_current_account, SessionFactory, require_csrf):
    """Register the UAT desk behind RF-One login and existing owner/admin roles."""
    def gate(func):
        @wraps(func)
        @require_login
        def wrapped(*args, **kwargs):
            if not communications_enabled():
                abort(404)
            with SessionFactory() as db:
                account = load_current_account(db)
                if account is None or not (account.is_owner or account.is_admin):
                    abort(403)
            return func(*args, **kwargs)
        return wrapped

    def actor_name():
        with SessionFactory() as db:
            account = load_current_account(db)
            return account.display_name if account is not None else "Unknown"

    @app.route("/communications")
    @gate
    def communications_home():
        tab = request.args.get("tab", "inbox")
        if tab not in ("inbox", "customers", "analytics", "settings"):
            tab = "inbox"
        site = request.args.get("site", "all")
        if site not in ("all", "WP", "MD"):
            site = "all"
        status = request.args.get("status", "all")
        if status not in ("all", *STATUSES):
            status = "all"
        channel = request.args.get("channel", "all")
        if channel not in ("all", *CHANNEL_MAP):
            channel = "all"
        search = safe_text(request.args.get("q", ""), 120).casefold()
        with_table = []
        selected = None
        history = []
        try:
            table = get_table()
            all_rows = list_conversations(table)
            record_id = request.args.get("conversation", "")
            if record_id:
                selected = read_conversation(table, record_id)
                history = events_for(table, record_id)
            with_table = all_rows
        except ClientError:
            app.logger.exception("Communications staging storage unavailable")
            flash("Staging storage is currently unavailable; no changes were made.", "error")
        rows = [r for r in with_table
                if (site == "all" or r.get("location") == site)
                and (status == "all" or r.get("status") == status)
                and (channel == "all" or r.get("channel") == channel)
                and (not search or search in " ".join(str(r.get(k) or "") for k in
                    ("sender", "subject", "body", "contact_ref")).casefold())]
        customers = {}
        for r in with_table:
            # Unverified identity is deliberately never auto-merged by name.
            k = r.get("contact_ref") or r["id"]
            row = customers.setdefault(k, {"name": r.get("sender"), "ref": r.get("contact_ref") or "",
                                            "conversations": 0, "sites": set(), "channels": set()})
            row["conversations"] += 1
            row["sites"].add(r.get("location"))
            row["channels"].add(r.get("channel"))
        return render_template(
            "communications_desk.html", tab=tab, rows=rows, all_rows=with_table,
            selected=selected, events=history, sites=LOCATIONS,
            channels=CHANNELS, statuses=STATUSES, site=site, status=status,
            channel=channel, search=request.args.get("q", ""),
            customers=list(customers.values()), analytics=aggregate(with_table),
            counts=Counter(r.get("status") for r in with_table),
            error_count=0, sample_only=not is_production(),
        )

    @app.post("/communications/new")
    @gate
    def communications_new():
        require_csrf()
        location = request.form.get("location", "")
        channel = request.form.get("channel", "")
        body = request.form.get("body", "")
        upload = request.files.get("image")
        try:
            image_payload = process_image(upload)
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("communications_home") + "#manual-entry")
        error = validate_input(location, channel, body, has_image=bool(image_payload))
        if error:
            flash(error, "error")
            return redirect(url_for("communications_home") + "#manual-entry")
        rating = request.form.get("rating", "").strip()
        rating_value = int(rating) if rating.isdigit() and 1 <= int(rating) <= 5 else None
        image_key = f"manual/{uuid.uuid4().hex}.jpg" if image_payload else ""
        record = make_conversation(
            location=location, channel=channel, sender=request.form.get("sender", ""),
            body=body, subject=request.form.get("subject", ""),
            contact_ref=request.form.get("contact_ref", ""), rating=rating_value,
            source_url=request.form.get("source_url", ""), entry_method="manual",
            image_key=image_key, sample=not is_production(),
        )
        uploaded = False
        try:
            if image_payload:
                s3().put_object(
                    Bucket=image_bucket_name(), Key=image_key, Body=image_payload,
                    ContentType="image/jpeg", ServerSideEncryption="AES256",
                    CacheControl="private, no-store",
                )
                uploaded = True
            table = get_table()
            table.put_item(Item=record, ConditionExpression="attribute_not_exists(id)")
            write_event(table, record["id"], "created", actor_name(),
                        "Manually pasted test communication; screenshot attached." if image_key
                        else "Manually pasted test communication.")
        except (ClientError, RuntimeError):
            app.logger.exception("Unable to create manual communications test item")
            if uploaded:
                try:
                    s3().delete_object(Bucket=image_bucket_name(), Key=image_key)
                except ClientError:
                    app.logger.exception("Unable to clean up failed test upload")
            flash("Could not save the communication; no external message was sent.", "error")
            return redirect(url_for("communications_home") + "#manual-entry")
        return redirect(url_for("communications_home", site=location, conversation=record["id"]))

    @app.get("/communications/<path:record_id>/image")
    @gate
    def communications_image(record_id):
        record = read_conversation(get_table(), record_id)
        image_key = record.get("image_key", "")
        if not image_key or not image_key.startswith("manual/"):
            abort(404)
        try:
            response = s3().get_object(Bucket=image_bucket_name(), Key=image_key)
            image_bytes = response["Body"].read(MAX_UPLOAD_BYTES + 1)
            if len(image_bytes) > MAX_UPLOAD_BYTES:
                abort(404)
        except ClientError:
            abort(404)
        file_response = send_file(io.BytesIO(image_bytes), mimetype="image/jpeg", download_name="staging-screenshot.jpg")
        file_response.headers["Cache-Control"] = "private, no-store"
        return file_response

    @app.post("/communications/<path:record_id>/action")
    @gate
    def communications_action(record_id):
        require_csrf()
        action = request.form.get("action")
        allowed = {"save_draft": ("reply_draft", 8000),
                   "save_note": ("internal_note", 3000),
                   "assign": ("assignee", 120),
                   "status": ("status", 40)}
        if action not in allowed:
            abort(400)
        table = get_table()
        record = read_conversation(table, record_id)
        field, limit = allowed[action]
        value = safe_text(request.form.get("value", ""), limit)
        if action == "status" and value not in STATUSES:
            abort(400)
        if action == "save_draft" and len(request.form.get("value", "")) > limit:
            abort(400)
        current_version = int(record.get("version", 1))
        next_version = current_version + 1
        if action == "save_draft":
            # Internal draft ONLY. No AI and no sending endpoint.
            extra = ", #state=:state"
            values = {":state": "in_progress" if record["status"] == "to_handle" else record["status"]}
            names = {"#state": "status"}
        else:
            extra, values, names = "", {}, {}
        if action == "status" and value == "completed":
            extra += ", completed_at=:done"
            values[":done"] = utc_now()
        names["#field"] = field
        values.update({":value": value, ":now": utc_now(), ":next": next_version, ":old": current_version})
        try:
            table.update_item(
                Key={"id": record_id}, ConditionExpression="version=:old",
                UpdateExpression="SET #field=:value, updated_at=:now, version=:next" + extra,
                ExpressionAttributeNames=names, ExpressionAttributeValues=values,
            )
            description = ("Saved an internal reply draft; nothing was sent." if action == "save_draft"
                           else f"Changed {field} to {value[:100] or '(empty)'}")
            write_event(table, record_id, action, actor_name(), description)
            flash("Saved in staging. No external communication was sent.", "info")
        except ClientError:
            app.logger.exception("Communication update failed")
            flash("Record changed or unavailable. Reload and try again.", "error")
        return redirect(url_for("communications_home", conversation=record_id))

    @app.post("/communications/seed")
    @gate
    def communications_seed():
        require_csrf()
        if is_production():
            abort(404)
        table = get_table()
        samples = [
            dict(record_id="CONV#STAGE-WP-GOOGLE", location="WP", channel="google",
                 sender="Sample guest · WP", subject="Fresh pasta",
                 body="TEST DATA: Loved the fresh pasta and the welcoming service.", rating=5),
            dict(record_id="CONV#STAGE-MD-YELP", location="MD", channel="yelp",
                 sender="Sample guest · MD", subject="Service feedback",
                 body="TEST DATA: Our party enjoyed dinner but service was slow.", rating=3),
            dict(record_id="CONV#STAGE-MD-EMAIL", location="MD", channel="email",
                 sender="Sample event inquiry", subject="Group dining",
                 body="TEST DATA: Do you have a group menu for 15 guests?"),
        ]
        created = 0
        for sample in samples:
            record = make_conversation(**sample)
            try:
                table.put_item(Item=record, ConditionExpression="attribute_not_exists(id)")
                write_event(table, record["id"], "seed", actor_name(), "UAT fixture — not a real customer.")
                created += 1
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
        flash(f"{created} sample communications loaded; existing samples were preserved.", "info")
        return redirect(url_for("communications_home"))

    # Production-only database adapters: never load actual employee or recipe
    # records in the passwordless synthetic-only preview.
    registry_matcher = None
    kitchen_loader = None
    if is_production():
        from communications_production_adapters import live_registry_matches, live_kitchen_catalog
        registry_matcher = lambda names, review, location=None: live_registry_matches(
            SessionFactory, names, review, location)
        kitchen_loader = lambda: live_kitchen_catalog(SessionFactory)

    # One-field screenshot OCR/metadata analysis is distinct from AI Response.
    from review_intake import register_review_intake_routes
    register_review_intake_routes(
        app, gate=gate, csrf=require_csrf, get_table=lambda: get_table(),
        process_image=process_image, make_conversation=make_conversation,
        s3=lambda: s3(), image_bucket_name=image_bucket_name,
        write_event=write_event, actor_name=actor_name,
        registry_matcher=registry_matcher, kitchen_loader=kitchen_loader,
    )
