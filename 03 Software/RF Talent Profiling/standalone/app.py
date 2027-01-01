"""RF Talent Profiling 2.6 — persistent, account-scoped training evidence."""
import hashlib,hmac,json,os,re,secrets,sqlite3,time
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from functools import wraps
from flask import Flask,Response,abort,flash,g,redirect,render_template,request,session,url_for
from werkzeug.security import generate_password_hash,check_password_hash
from rfone_data_store.training.aae09.engine import runtime
from management_bank import make_release,BUDGET,CASES
from profiling import build_report,report_text
from durable import Archive,S3Backend,ArchiveError,ArchiveConflict

REVISION="2.6"
SESSION_TTL=8*60*60
USER_RE=re.compile(r"[a-z0-9][a-z0-9._-]{2,39}\Z")
CASES_BY_ID={c["id"]:c for c in CASES}

def token_hash(token):return hashlib.sha256(token.encode()).hexdigest()
def local_time(t):
    return datetime.fromtimestamp(t,ZoneInfo("America/New_York")).strftime("%b %d, %Y · %I:%M %p ET") if t else "—"
def new_password():return "RF26-"+secrets.token_urlsafe(20)

def create_app(*,backend=None,testing=False):
    app=Flask(__name__)
    if backend is None:backend=S3Backend(os.environ["RFTP26_BUCKET"],os.environ["RFTP26_ACCOUNT"])
    archive=Archive(backend)
    # No fallback, no auto-creation/reset when the persistent archive is missing.
    snap=archive.open()
    try:
        pinned=make_release();snap.store.register(pinned)
        # The seeded release already exists. If later release changes, start() registers
        # it in the actual committed transaction; historical attempts retain their pack.
    finally:snap.close()
    dummy_hash=generate_password_hash(secrets.token_urlsafe(32))
    app.config.update(SECRET_KEY=secrets.token_hex(32),TESTING=testing,
        SESSION_COOKIE_NAME="rftp26_session",SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=not testing,SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=16384,PERMANENT_SESSION_LIFETIME=timedelta(hours=8))
    app.extensions["rftp26_archive"]=archive
    app.extensions["rftp26_pack"]=pinned

    def csrf():
        if "csrf" not in session:session["csrf"]=secrets.token_urlsafe(24)
        return session["csrf"]
    app.jinja_env.globals.update(csrf=csrf,revision=REVISION,local_time=local_time,nonce=lambda:secrets.token_hex(16))

    def db():return g.snapshot.db
    def store():return g.snapshot.store
    def dirty():g.dirty=True
    def audit(event,person=None,attempt=None,actor=None):
        if actor is None:actor=g.actor["id"] if getattr(g,"actor",None) is not None else None
        db().execute("INSERT INTO access_audit(actor_id,event,person_id,attempt_id,occurred_at) VALUES (?,?,?,?,?)",
                     (actor,event,person,attempt,time.time()))
        dirty()
    def revoke(account_id):
        db().execute("DELETE FROM logins WHERE account_id=?",(account_id,));dirty()
    def session_for(actor_id):
        token=secrets.token_urlsafe(32)
        db().execute("DELETE FROM logins WHERE expires_at<=?",(time.time(),))
        db().execute("INSERT INTO logins VALUES (?,?,?)",(token_hash(token),actor_id,time.time()+SESSION_TTL))
        session.clear();session["auth"]=token;csrf();dirty()
    def current_actor():
        token=session.get("auth")
        if not isinstance(token,str) or not 30<=len(token)<=60:return None
        return db().execute("""SELECT a.* FROM logins l JOIN accounts a ON a.id=l.account_id
                    WHERE l.token_hash=? AND l.expires_at>? AND a.enabled=1""",(token_hash(token),time.time())).fetchone()
    def unavailable(status):
        return Response("The archive changed or is temporarily unavailable. This save was not confirmed. Reload the page before retrying. No unconfirmed answer should be treated as saved.",status=status,mimetype="text/plain")

    @app.before_request
    def protect():
        g.actor=None;g.dirty=False
        if request.endpoint in ("health","static",None):return
        if request.method=="POST":
            expected=session.get("csrf","")
            if not isinstance(expected,str) or not expected or not hmac.compare_digest(request.form.get("csrf","").encode(),expected.encode()):abort(403)
        if request.endpoint=="login" and request.method=="GET":return
        archive.lock.acquire();g.locked=True
        try:g.snapshot=archive.open()
        except ArchiveError:return unavailable(503)
        g.actor=current_actor()
        if request.endpoint=="login":return
        if g.actor is None:
            session.clear();return redirect(url_for("login"))
        if g.actor["change_required"] and request.endpoint not in ("password","logout"):
            return redirect(url_for("password"))

    @app.after_request
    def commit_response(r):
        # Native operations commit only in the private request copy. Never return
        # a successful response until the durable CAS write is confirmed.
        if getattr(g,"dirty",False) and 200<=r.status_code<400:
            try:g.snapshot.commit()
            except ArchiveConflict:r=unavailable(409)
            except (ArchiveError,sqlite3.Error,OSError):r=unavailable(503)
        r.headers["Cache-Control"]="no-store"
        r.headers["X-Content-Type-Options"]="nosniff"
        r.headers["X-Frame-Options"]="DENY"
        r.headers["Referrer-Policy"]="no-referrer"
        r.headers["Content-Security-Policy"]="default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        if not testing:r.headers["Strict-Transport-Security"]="max-age=31536000"
        return r

    @app.teardown_request
    def cleanup(_err):
        try:
            if getattr(g,"snapshot",None):g.snapshot.close()
        finally:
            if getattr(g,"locked",False):archive.lock.release()

    @app.errorhandler(ArchiveError)
    def failed_archive(_error):return unavailable(503)
    @app.get("/health")
    def health():return {"status":"ok","revision":REVISION,"archive":"required"}

    @app.route("/login",methods=["GET","POST"])
    def login():
        if request.method=="GET":return render_template("login.html")
        user=request.form.get("username","").strip().lower();pw=request.form.get("password","")
        a=db().execute("SELECT * FROM accounts WHERE username=?",(user,)).fetchone() if USER_RE.fullmatch(user) else None
        hash_value=a["password_hash"] if a and a["enabled"] else dummy_hash
        valid=len(pw)<=128 and check_password_hash(hash_value,pw)
        if not a or not a["enabled"] or a["blocked_until"]>time.time() or not valid:
            if a and a["enabled"] and a["blocked_until"]<=time.time():
                count=a["failures"]+1
                db().execute("UPDATE accounts SET failures=?,blocked_until=? WHERE id=?",
                    (0 if count>=5 else count,time.time()+60 if count>=5 else 0,a["id"]));dirty()
            flash("Incorrect credentials or temporarily unavailable account.")
            return render_template("login.html")
        if g.actor is not None:
            db().execute("DELETE FROM logins WHERE token_hash=?",(token_hash(session["auth"]),));dirty()
        db().execute("UPDATE accounts SET failures=0,blocked_until=0 WHERE id=?",(a["id"],))
        session_for(a["id"]);audit("login",person=a["id"],actor=a["id"])
        return redirect(url_for("password" if a["change_required"] else "home"),code=303)

    @app.route("/password",methods=["GET","POST"])
    def password():
        a=g.actor
        if request.method=="POST":
            old=request.form.get("current","");new=request.form.get("new","");confirm=request.form.get("confirm","")
            if (len(old)>128 or not check_password_hash(a["password_hash"],old) or not 12<=len(new)<=128 or new!=confirm or new==old):
                flash("Enter your current password and a different new password of 12–128 characters, confirmed twice.")
                return render_template("password.html")
            db().execute("UPDATE accounts SET password_hash=?,change_required=0,failures=0,blocked_until=0 WHERE id=?",(generate_password_hash(new),a["id"]))
            revoke(a["id"]);session_for(a["id"]);audit("password_changed",a["id"])
            return redirect(url_for("home"),code=303)
        return render_template("password.html")

    @app.post("/logout")
    def logout():
        db().execute("DELETE FROM logins WHERE token_hash=?",(token_hash(session["auth"]),))
        audit("logout",g.actor["id"]);session.clear()
        return redirect(url_for("login"),code=303)

    def owner_only(fn):
        @wraps(fn)
        def inner(*args,**kwargs):
            if g.actor["role"]!="owner":abort(403)
            return fn(*args,**kwargs)
        return inner
    def person_row(person_id):
        a=db().execute("SELECT id,username,label,role,enabled,created_at FROM accounts WHERE id=?",(person_id,)).fetchone()
        if not a:abort(404)
        return a
    def can_review(person_id):
        a=g.actor
        return a["role"]=="owner" or (a["role"]=="reviewer" and a["id"]!=person_id and
                db().execute("SELECT 1 FROM reviewer_grants WHERE reviewer_id=? AND person_id=?",(a["id"],person_id)).fetchone())
    def review_person(person_id):
        if not can_review(person_id):abort(404)
        return person_row(person_id)
    def rows_for(person_id):
        entries=db().execute("""SELECT a.id,a.started_at,a.completed_at,a.profile_sha,s.state,s.release_sha
                        FROM attempts a JOIN sessions s ON a.session_id=s.id WHERE a.person_id=? ORDER BY a.id DESC""",(person_id,)).fetchall()
        import json
        rows=[]
        for r in entries:
            state=json.loads(r["state"])
            # Counts from actual state, no psychometric inference.
            rows.append({"index":r["id"],"started_at":r["started_at"],"completed_at":r["completed_at"],
                         "phase":state["phase"],"answered":len(state["answers"]),"profile_sha":r["profile_sha"],"release":r["release_sha"]})
        return rows
    def entry_for(attempt_id,person_id):
        e=db().execute("""SELECT a.*,s.release_sha FROM attempts a JOIN sessions s ON a.session_id=s.id
                       WHERE a.id=? AND a.person_id=?""",(attempt_id,person_id)).fetchone()
        if not e:abort(404)
        return e
    def owned(index):return entry_for(index,g.actor["id"])
    def notes_for(index):
        return [dict(r) for r in db().execute("SELECT case_id,field,note,recorded_at FROM notes WHERE attempt_id=? ORDER BY id",(index,))]
    def notes_latest(index):
        records={}
        for n in notes_for(index):records.setdefault(n["case_id"],{})[n["field"]]=n["note"]
        return records
    def cases_for(entry):return json.loads(entry["cases_payload"])
    def case_map(entry):return {c["id"]:c for c in cases_for(entry)}
    def pinned_report(entry):
        if not entry["profile_sha"]:abort(409)
        try:
            p=build_report(store(),entry["session_id"],store()._pack(entry["release_sha"]))
            if p["profile_sha"]!=entry["profile_sha"]:raise ValueError("Historical snapshot mismatch")
            return p
        except (ValueError,KeyError):abort(503)
    def view_for(entry):return store().view(entry["native_token"])
    def comparisons(person_id):
        groups={}
        for row in reversed(rows_for(person_id)):
            if row["phase"]=="complete":
                p=pinned_report(entry_for(row["index"],person_id))
                groups.setdefault(row["release"],[]).append({"title":f"Assessment {row['index']} · "+local_time(row["started_at"]),"dimensions":p["dimensions"],
                    "recovery":p["recovery"],"coverage":p["coverage"]})
        return groups

    @app.get("/")
    @app.get("/preview")
    def home():return render_template("home.html",rows=rows_for(g.actor["id"]))
    @app.post("/start")
    def start():
        # Register current release only in durable transaction; never substitute it
        # for an older attempt's exact pinned release.
        start_nonce=request.form.get("start_nonce","")
        if not re.fullmatch(r"[0-9a-f]{32}",start_nonce):abort(400)
        existing=db().execute("SELECT id FROM attempts WHERE person_id=? AND start_nonce=?",(g.actor["id"],start_nonce)).fetchone()
        if existing:return redirect(url_for("quiz",index=existing["id"]),code=303)
        store().register(pinned)
        run=store().create(pinned["sha256"],BUDGET)
        c=db().execute("INSERT INTO attempts(person_id,session_id,native_token,started_at,start_nonce,cases_payload) VALUES (?,?,?,?,?,?)",
                (g.actor["id"],run["session_id"],run["token"],time.time(),start_nonce,json.dumps(CASES)))
        dirty()
        return redirect(url_for("quiz",index=c.lastrowid),code=303)

    @app.get("/attempt/<int:index>")
    def quiz(index):
        entry=owned(index);v=view_for(entry)
        if v["phase"]=="complete":return redirect(url_for("report",index=index))
        return render_template("quiz.html",v=v,index=index,request_id=secrets.token_hex(16))
    @app.post("/attempt/<int:index>/action")
    def action(index):
        entry=owned(index);act=request.form.get("action","")
        body={}
        if act in ("answer","skip"):
            body={"item_id":request.form.get("item_id")}
            if act=="answer":body["option_id"]=request.form.get("option_id")
        elif act=="ack":body={"feedback_id":request.form.get("feedback_id")}
        elif act!="finish":abort(400)
        try:
            v=store().act(entry["native_token"],int(request.form["version"]),request.form["request_id"],act,body)
        except (ValueError,KeyError):
            flash("That response was not recorded. Please use the current question.")
            return redirect(url_for("quiz",index=index),code=303)
        if v["phase"]=="complete":
            p=store().profile(entry["session_id"])
            if entry["profile_sha"] and entry["profile_sha"]!=p["profile_sha256"]:abort(503)
            db().execute("UPDATE attempts SET completed_at=COALESCE(completed_at,?),profile_sha=COALESCE(profile_sha,?) WHERE id=?",
                         (time.time(),p["profile_sha256"],index))
        dirty()
        return redirect(url_for("quiz",index=index),code=303)
    @app.get("/attempt/<int:index>/report")
    def report(index):
        entry=owned(index)
        if view_for(entry)["phase"]!="complete":return redirect(url_for("quiz",index=index))
        return render_template("report.html",p=pinned_report(entry),index=index,
                               reflection_count=len(notes_latest(index)),reviewing=False,notes=notes_for(index),cases=case_map(entry))

    @app.route("/attempt/<int:index>/discussion",methods=["GET","POST"])
    def discussion(index):
        entry=owned(index)
        if view_for(entry)["phase"]!="complete":return redirect(url_for("quiz",index=index))
        if request.method=="POST":
            case_id=request.form.get("case_id");field=request.form.get("field");note=request.form.get("note","").strip()
            request_nonce=request.form.get("request_nonce","")
            if not re.fullmatch(r"[0-9a-f]{32}",request_nonce) or case_id not in case_map(entry) or field not in ("initial","revision"):abort(400)
            previous=db().execute("SELECT case_id,field,note FROM notes WHERE attempt_id=? AND request_nonce=?",(index,request_nonce)).fetchone()
            if previous:
                if (previous["case_id"],previous["field"],previous["note"])!=(case_id,field,note):abort(409)
                return redirect(url_for("discussion",index=index),code=303)
            if not 1<=len(note)<=1600:
                flash("Enter a short hypothetical response (1–1600 characters).")
                return redirect(url_for("discussion",index=index),code=303)
            initial=db().execute("SELECT 1 FROM notes WHERE attempt_id=? AND case_id=? AND field='initial'",(index,case_id)).fetchone()
            if field=="initial" and initial:
                flash("Initial response already saved; the follow-up field adds a new entry.")
            elif field=="revision" and not initial:abort(400)
            else:
                db().execute("INSERT INTO notes(attempt_id,case_id,field,note,recorded_at,request_nonce) VALUES (?,?,?,?,?,?)",
                            (index,case_id,field,note,time.time(),request_nonce));dirty()
            return redirect(url_for("discussion",index=index),code=303)
        return render_template("discussion.html",index=index,cases=cases_for(entry),records=notes_latest(index),notes=notes_for(index))

    def export(entry,person):
        p=pinned_report(entry);index=entry["id"]
        body=report_text(p,index,cases_for(entry),notes_latest(index))
        body=body.replace("REV. 2.5","REV. 2.6").replace("Share only by choice; not an employment evaluation.","For training review by the participant and explicitly authorized management; not an employment evaluation.")
        body=f"Participant: {person['label']} ({person['username']})\nStarted: {local_time(entry['started_at'])}\nCompleted: {local_time(entry['completed_at'])}\n"+body
        body+="\nAPPEND-ONLY DISCUSSION HISTORY (not graded)\n"
        for n in notes_for(index):
            body+=f"{local_time(n['recorded_at'])} | {case_map(entry)[n['case_id']]['title']} | {n['field']}: {n['note']}\n"
        return Response(body,mimetype="text/plain",headers={"Content-Disposition":f'attachment; filename="RF-Management-Rev2.6-Attempt-{index}.txt"'})
    @app.get("/attempt/<int:index>/download")
    def download(index):
        e=owned(index)
        if view_for(e)["phase"]!="complete":return redirect(url_for("quiz",index=index))
        return export(e,g.actor)
    @app.get("/compare")
    def compare():return render_template("compare.html",groups=comparisons(g.actor["id"]),reviewing=False)

    @app.get("/management")
    def management():
        if g.actor["role"] not in ("owner","reviewer"):abort(403)
        if g.actor["role"]=="owner":
            people=db().execute("""SELECT a.id,a.username,a.label,a.role,a.enabled,
                          (SELECT count(*) FROM attempts WHERE person_id=a.id) AS attempts
                          FROM accounts a ORDER BY lower(a.label),a.id""").fetchall()
        else:
            people=db().execute("""SELECT a.id,a.username,a.label,a.role,a.enabled,
                          (SELECT count(*) FROM attempts WHERE person_id=a.id) AS attempts FROM accounts a
                          JOIN reviewer_grants r ON r.person_id=a.id WHERE r.reviewer_id=? ORDER BY lower(a.label),a.id""",(g.actor["id"],)).fetchall()
        audit("management_index")
        return render_template("management.html",people=people,owner=g.actor["role"]=="owner")

    @app.get("/management/person/<int:person_id>")
    def management_person(person_id):
        p=review_person(person_id);audit("profile_view",person_id)
        return render_template("person.html",person=p,rows=rows_for(person_id),groups=comparisons(person_id))

    @app.get("/management/person/<int:person_id>/attempt/<int:index>")
    def management_attempt(person_id,index):
        person=review_person(person_id);entry=entry_for(index,person_id);audit("attempt_view",person_id,index)
        if view_for(entry)["phase"]=="complete":
            return render_template("report.html",p=pinned_report(entry),index=index,person=person,reviewing=True,
                       reflection_count=len(notes_latest(index)),notes=notes_for(index),cases=case_map(entry))
        pack=store()._pack(entry["release_sha"]);families=runtime.family_by_id(pack);responses=[]
        # Only answers that have already been recorded: no future questions/keys.
        for event in store().trace(entry["session_id"]):
            if event["type"]=="answer":
                q=next(i for i in families[event["family_id"]]["items"] if i["slot"]==event["slot"])
                responses.append({"prompt":q["prompt"],"chosen":event["chosen_text"],"result":event["result"],"at":event["at"]})
        return render_template("in_progress.html",person=person,index=index,responses=responses,entry=entry)
    @app.get("/management/person/<int:person_id>/attempt/<int:index>/download")
    def management_download(person_id,index):
        p=review_person(person_id);e=entry_for(index,person_id)
        if view_for(e)["phase"]!="complete":abort(409)
        audit("report_download",person_id,index)
        return export(e,p)

    @app.get("/management/accounts")
    @owner_only
    def accounts():
        people=db().execute("SELECT id,username,label,role,enabled FROM accounts ORDER BY lower(label),id").fetchall()
        grants=db().execute("""SELECT g.reviewer_id,g.person_id,r.label reviewer,p.label person
                               FROM reviewer_grants g JOIN accounts r ON r.id=g.reviewer_id JOIN accounts p ON p.id=g.person_id ORDER BY r.label,p.label""").fetchall()
        audit("accounts_view")
        return render_template("accounts.html",people=people,grants=grants)
    @app.post("/management/accounts/create")
    @owner_only
    def account_create():
        user=request.form.get("username","").strip().lower();label=request.form.get("label","").strip();role=request.form.get("role","")
        if not USER_RE.fullmatch(user) or not 1<=len(label)<=80 or any(ord(c)<32 for c in label) or role not in ("participant","reviewer"):
            flash("Use a valid unique username, label, and role.");return redirect(url_for("accounts"),code=303)
        if db().execute("SELECT 1 FROM accounts WHERE username=?",(user,)).fetchone():
            flash("Username already exists; use the existing account.");return redirect(url_for("accounts"),code=303)
        pw=new_password()
        c=db().execute("INSERT INTO accounts(username,label,role,password_hash,change_required,created_at) VALUES (?,?,?,?,1,?)",
                       (user,label,role,generate_password_hash(pw),time.time()))
        audit("account_created",c.lastrowid)
        # The credential appears once in the response, never in the URL, logs,
        # cookie or archive in plaintext. Response withheld on failed CAS.
        return render_template("credential.html",username=user,password=pw,label=label)
    @app.post("/management/accounts/<int:person_id>/reset")
    @owner_only
    def account_reset(person_id):
        p=person_row(person_id)
        if p["role"]=="owner":abort(403)
        pw=new_password()
        db().execute("UPDATE accounts SET password_hash=?,change_required=1,failures=0,blocked_until=0 WHERE id=?",
                     (generate_password_hash(pw),person_id))
        revoke(person_id);audit("password_reset",person_id)
        return render_template("credential.html",username=p["username"],password=pw,label=p["label"])
    @app.post("/management/accounts/<int:person_id>/status")
    @owner_only
    def account_status(person_id):
        p=person_row(person_id)
        if p["role"]=="owner":abort(403)
        value=request.form.get("enabled")
        if value not in ("0","1"):abort(400)
        db().execute("UPDATE accounts SET enabled=? WHERE id=?",(int(value),person_id))
        if value=="0":revoke(person_id)
        audit("account_enabled" if value=="1" else "account_disabled",person_id)
        return redirect(url_for("accounts"),code=303)
    @app.post("/management/accounts/<int:person_id>/role")
    @owner_only
    def account_role(person_id):
        p=person_row(person_id);role=request.form.get("role")
        if p["role"]=="owner" or role not in ("participant","reviewer"):abort(403)
        db().execute("UPDATE accounts SET role=? WHERE id=?",(role,person_id))
        if role=="participant":db().execute("DELETE FROM reviewer_grants WHERE reviewer_id=?",(person_id,))
        audit("role_"+role,person_id)
        return redirect(url_for("accounts"),code=303)
    @app.post("/management/grants")
    @owner_only
    def grant():
        try:r_id=int(request.form["reviewer_id"]);p_id=int(request.form["person_id"])
        except (ValueError,KeyError):abort(400)
        r=person_row(r_id);p=person_row(p_id);act=request.form.get("action")
        if r_id==p_id or p["role"]=="owner" or r["role"]!="reviewer" or act not in ("grant","revoke"):abort(400)
        if act=="grant":
            if not r["enabled"]:abort(400)
            db().execute("INSERT OR IGNORE INTO reviewer_grants VALUES (?,?,?)",(r_id,p_id,time.time()))
        else:db().execute("DELETE FROM reviewer_grants WHERE reviewer_id=? AND person_id=?",(r_id,p_id))
        audit(f"review_{act}_reviewer_{r_id}",p_id)
        return redirect(url_for("accounts"),code=303)
    @app.get("/management/audit")
    @owner_only
    def audit_page():
        rows=db().execute("""SELECT e.occurred_at,e.event,a.label actor,p.label person,e.attempt_id FROM access_audit e
                      LEFT JOIN accounts a ON a.id=e.actor_id LEFT JOIN accounts p ON p.id=e.person_id ORDER BY e.id DESC LIMIT 100""").fetchall()
        audit("audit_view")
        return render_template("audit.html",rows=rows)
    return app

if __name__=="__main__":
    from waitress import serve
    serve(create_app(),host="0.0.0.0",port=8080,threads=4)
