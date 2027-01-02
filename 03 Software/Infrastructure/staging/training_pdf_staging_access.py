"""Single-use, course-scoped staging invitation for Training PDF editor.

A recipient can edit ONLY the imported course draft on isolated staging.
No production session, no access to employee or financial records, no publishing.
"""
import hashlib
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from flask import make_response, redirect, request, session, abort, jsonify
from sqlalchemy import select, text
from sqlalchemy.engine.url import make_url

COURSE_TITLE = "Server Reference Guide — Mount Dora"
BASE = "https://cpusre9xwj.us-east-1.awsapprunner.com"
PATH = "/training/stage-access"
CONTENT = "/training/manage/content"
INVITE_TTL_MINUTES = 90
COOKIE_SCOPE = "training_stage_editor_only"
COOKIE_EXPIRY = "training_stage_editor_expiry"
NONCE = re.compile(r"^[A-Za-z0-9_-]{43}$", re.ASCII)
TABLE = """create table if not exists training_stage_course_invitations (
  token_hash varchar(64) primary key,
  account_id bigint not null,
  course_id bigint not null,
  expires_at timestamptz not null,
  used_at timestamptz
)"""


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def assert_stage(db):
    url = make_url(os.environ["RFONE_DATABASE_URL"])
    actual_db = db.scalar(text("select current_database()"))
    if (os.environ.get("RFONE_STAGING_MODE") != "management"
            or url.host != os.environ.get("RFONE_STAGING_DB_HOST")
            or not (actual_db or "").startswith("rfone_staging_")
            or not (url.username or "").startswith("rfone_staging_")):
        raise RuntimeError("Staging editor invitation refused outside the isolated staging database")


def issue_once(factory):
    from rfone_data_store import models as m
    from rfone_data_store.training import courses
    import training_integration as integration
    with factory() as db:
        assert_stage(db)
        db.execute(text(TABLE))
        pill = db.scalar(select(m.TrainingPill).where(m.TrainingPill.title == COURSE_TITLE))
        if not pill:
            raise RuntimeError("Training course must be imported before issuing an invitation")
        item = db.get(m.TrainingCourse, pill.id)
        if not item or not item.draft_json or item.active_version is not None:
            raise RuntimeError("Staging invitation requires an unpublished course draft")
        # Choose only an already authorized, linked Training trainer in STAGING.
        trainer = None
        for account in db.scalars(select(m.RFOneAccount)
                                  .where(m.RFOneAccount.status == "ACTIVE")
                                  .order_by(m.RFOneAccount.id).limit(500)):
            result = integration.check_training_authorization(db, account)
            if result.training_account and result.training_account.role == "trainer":
                trainer = account
                break
        if trainer is None:
            print("STAGING_TRAINING_INVITE_NOT_ISSUED no linked trainer in staging", flush=True)
            db.rollback()
            return
        expiry = datetime.now(timezone.utc) + timedelta(minutes=INVITE_TTL_MINUTES)
        links = {}
        for purpose in ("TEST","USER"):
            token = secrets.token_urlsafe(32)
            db.execute(text("""insert into training_stage_course_invitations
                (token_hash,account_id,course_id,expires_at)
                values (:hash,:account,:course,:expires)"""),
                {"hash":digest(token),"account":trainer.id,"course":pill.id,"expires":expiry})
            links[purpose] = BASE + PATH + "#" + token
        db.commit()
        for purpose,link in links.items():
            print("STAGING_TRAINING_INVITE_"+purpose+" " + link, flush=True)


def landing():
    nonce = secrets.token_urlsafe(18)
    html = """<!doctype html><html lang="it"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>RF-One Training · Staging</title>
<main style="font:16px system-ui;max-width:550px;margin:12vh auto;padding:24px">
<h1>RF-One · Training Staging</h1>
<p id="status">Accesso temporaneo al corso in preparazione…</p></main>
<script nonce="{nonce}">
const code=location.hash.slice(1);
history.replaceState(null,'',location.pathname);
const status=document.getElementById('status');
if(!/^[A-Za-z0-9_-]{{43}}$/.test(code)){{
 status.textContent="L'invito è assente o incompleto.";
}}else{{
 fetch(location.pathname,{{method:'POST',credentials:'same-origin',
  headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{code}})}})
 .then(async r=>{{
  if(!r.ok) throw new Error('Invito scaduto o già utilizzato.');
  location.replace('/training/manage/content?q={q}');
 }})
 .catch(e=>{{status.textContent=e.message;}});
}}
</script></html>""".format(nonce=nonce, q=quote(COURSE_TITLE))
    response=make_response(html)
    response.headers["Content-Type"]="text/html; charset=utf-8"
    response.headers["Content-Security-Policy"]=(
        "default-src 'none'; script-src 'nonce-"+nonce+"'; connect-src 'self'; "
        "form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
    return response


def install(app, factory, auth):
    """Stages a before-request gate ahead of Training's normal SSO, not a password bypass."""
    def gate():
        path = request.path
        if path == PATH:
            if request.method == "GET":
                return landing()
            if request.method != "POST":
                abort(405)
            if request.headers.get("Origin") != BASE or not request.is_json:
                abort(403)
            body = request.get_json(silent=True)
            code = body.get("code") if isinstance(body,dict) else None
            if not isinstance(code,str) or not NONCE.fullmatch(code):
                abort(400)
            with factory() as db:
                assert_stage(db)
                row = db.execute(text("""update training_stage_course_invitations
                    set used_at=now()
                    where token_hash=:hash and used_at is null and expires_at>now()
                    returning account_id,course_id,expires_at"""),
                    {"hash":digest(code)}).first()
                if row is None:
                    db.rollback()
                    return jsonify(error="Invitation expired or already used"), 410
                account = db.get(__import__('rfone_data_store.models',fromlist=['RFOneAccount']).RFOneAccount,
                                 row.account_id)
                if not account or account.status != "ACTIVE":
                    db.rollback()
                    abort(403)
                db.commit()
                auth.log_in(account.id,account.session_version)
                session[COOKIE_SCOPE]=int(row.course_id)
                session[COOKIE_EXPIRY]=int(row.expires_at.timestamp())
            return jsonify(ok=True)

        scoped = session.get(COOKIE_SCOPE)
        if scoped is None:
            return None  # standard Training authentication still applies
        if time.time() >= session.get(COOKIE_EXPIRY, 0):
            auth.log_out()
            abort(403)
        if int(scoped) != 59:
            abort(403)
        if path == CONTENT and request.method in ("GET","HEAD"):
            if request.args.get("q") != COURSE_TITLE:
                return redirect(CONTENT + "?q=" + quote(COURSE_TITLE))
            return None
        if path == CONTENT+"/save" and request.method == "POST":
            if request.form.get("action") != "draft" or request.form.get("id") != str(scoped):
                abort(403)
            return None
        if path == CONTENT+"/"+str(scoped)+"/preview" and request.method in ("GET","HEAD"):
            return None
        if path.startswith("/training/static/") and request.method in ("GET","HEAD"):
            return None
        if path == "/training/brand/rf-one.png" and request.method in ("GET","HEAD"):
            return None
        abort(403)

    app.before_request_funcs.setdefault(None,[]).insert(0,gate)

    @app.after_request
    def private_stage_course_response(response):
        if session.get(COOKIE_SCOPE) is not None or request.path == PATH:
            response.headers["Cache-Control"]="no-store"
            response.headers["Referrer-Policy"]="no-referrer"
            response.headers["X-Robots-Tag"]="noindex, nofollow"
            response.headers["X-Content-Type-Options"]="nosniff"
            if request.path == CONTENT and response.mimetype == "text/html":
                page=response.get_data(as_text=True)
                page=page.replace('id="new-course"', 'id="new-course" hidden')
                page=page.replace('aria-labelledby="training-pdf-import-title">',
                                  'aria-labelledby="training-pdf-import-title" hidden>')
                response.set_data(page)
        return response

    issue_once(factory)
