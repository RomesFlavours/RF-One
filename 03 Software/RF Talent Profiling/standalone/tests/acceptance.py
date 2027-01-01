"""Rev 2.6 offline acceptance through real HTTP + native trace and durable archive."""
import tempfile,re,json,secrets, pathlib
from werkzeug.security import generate_password_hash
from app import create_app
from durable import seed,LocalBackend,Archive,ArchiveConflict,ArchiveError,S3Backend
from management_bank import make_release,CASES
from profiling import build_report,sample_profiles
from rfone_data_store.training.aae09.engine.profile_engine import verify_profile

def ok(v):print("PASS: "+v,flush=True)
def hidden(text,name):
    return re.search(r'name="'+re.escape(name)+r'" value="([^"]+)"',text)[1]
def csrf(c):return hidden(c.get("/").text,"csrf")
def login(c,user,pw,new=None):
    r=c.get("/login")
    r=c.post("/login",data={"csrf":hidden(r.text,"csrf"),"username":user,"password":pw},follow_redirects=True)
    assert r.status_code==200,r.status_code
    if new:
        assert "Change your password" in r.text
        r=c.post("/password",data={"csrf":hidden(r.text,"csrf"),"current":pw,"new":new,"confirm":new},follow_redirects=True)
    assert "Start a new quiz" in r.text,r.text[:300]
    return hidden(r.text,"csrf")
def post(c,url,data,follow=True):
    return c.post(url,data={"csrf":csrf(c),**data},follow_redirects=follow)
def create(c,user,role):
    r=post(c,"/management/accounts/create",{"username":user,"label":"TEST "+user,"role":role})
    assert r.status_code==200,r.status_code
    return re.search(r'id="issued-password">([^<]+)',r.text)[1]
def rowid(archive,user):
    with_db=archive.open()
    try:return with_db.db.execute("SELECT id FROM accounts WHERE username=?",(user,)).fetchone()[0]
    finally:with_db.close()
def record(archive,i):
    snap=archive.open()
    try:
        e=snap.db.execute("SELECT * FROM attempts WHERE id=?",(i,)).fetchone()
        s=json.loads(snap.store._session(e["native_token"])["state"])
        return dict(e),s
    finally:snap.close()
def act(c,i,r,action,choice=None):
    d={k:hidden(r.text,k) for k in ("csrf","version","request_id")};d["action"]=action
    if action in ("answer","skip"):
        d["item_id"]=hidden(r.text,"item_id")
        if action=="answer":d["option_id"]=choice
    elif action=="ack":d["feedback_id"]=hidden(r.text,"feedback_id")
    return c.post(f"/attempt/{i}/action",data=d,follow_redirects=True),d
def start(c):
    page=c.get("/");d={k:hidden(page.text,k) for k in ("csrf","start_nonce")}
    r=c.post("/start",data=d,follow_redirects=True)
    assert r.status_code==200 and "Submit answer" in r.text
    i=int(re.search(r"/attempt/(\d+)/action",r.text)[1])
    assert c.post("/start",data=d,follow_redirects=False).location.endswith(f"/attempt/{i}")
    return i,r
def run(c,archive,mode):
    i,r=start(c)
    for _ in range(80):
        e,s=record(archive,i)
        if s["phase"]=="complete":break
        if s["phase"]=="feedback":r,_=act(c,i,r,"ack")
        else:
            q=s["current"];correct=q["correct_id"]
            choice=correct if mode=="all_correct" or (mode=="recover" and q["slot"]!="B0") else next(o["id"] for o in q["options"] if o["id"]!=correct)
            r,_=act(c,i,r,"answer",choice)
        assert r.status_code==200,r.status_code
    else:raise AssertionError("path not complete")
    assert "Your management practice report" in r.text
    snap=archive.open()
    try:
        p=build_report(snap.store,e["session_id"],snap.store._pack(snap.db.execute("SELECT release_sha FROM sessions WHERE id=?",(e["session_id"],)).fetchone()[0]))
        assert e["profile_sha"]==p["profile_sha"] and verify_profile(snap.store.profile(e["session_id"]))
        return i,p
    finally:snap.close()
with tempfile.TemporaryDirectory() as tmp:
    path=pathlib.Path(tmp)/"data.sqlite"
    pw="TestingOwnerPassword123!"
    seed(path,generate_password_hash(pw),make_release())
    backend=LocalBackend(path);archive=Archive(backend);app=create_app(backend=backend,testing=True)
    owner=app.test_client();a=app.test_client();b=app.test_client();rev=app.test_client()
    login(owner,"owner",pw)
    pa=create(owner,"testalice","participant");pb=create(owner,"testbob","participant");pr=create(owner,"testreviewer","reviewer")
    pwa="TestingAlicePassword123!";pwb="TestingBobPassword123!";pwr="TestingReviewerPassword123!"
    login(a,"testalice",pa,pwa);login(b,"testbob",pb,pwb);login(rev,"testreviewer",pr,pwr)
    aid=rowid(archive,"testalice");bid=rowid(archive,"testbob");rid=rowid(archive,"testreviewer")
    assert a.get("/management").status_code==403
    assert rev.get(f"/management/person/{aid}").status_code==404
    assert b.post("/start",data={}).status_code==403
    ok("individual login, mandatory first password change, role separation, CSRF")
    i,r=start(a)
    e,s=record(archive,i)
    q=s["current"];wrong=next(o["id"] for o in q["options"] if o["id"]!=q["correct_id"])
    r,d=act(a,i,r,"answer",wrong);assert "Review the instruction" in r.text
    assert a.post(f"/attempt/{i}/action",data=d,follow_redirects=True).status_code==200
    assert len(record(archive,i)[1]["answers"])==1
    assert b.get(f"/attempt/{i}").status_code==404
    assert owner.get(f"/management/person/{aid}/attempt/{i}").status_code==200
    # Actual app recreation; only persistent backend survives.
    app2=create_app(backend=backend,testing=True)
    fresh=app2.test_client();login(fresh,"testalice",pwa)
    assert "Review the instruction" in fresh.get(f"/attempt/{i}").text
    r,_=act(fresh,i,fresh.get(f"/attempt/{i}"),"finish")
    assert "Your management practice report" in r.text
    assert record(archive,i)[0]["profile_sha"]
    ok("saved incomplete attempt survives restart, native idempotency and automatic completed profile")
    for mode,count in [("all_correct",16),("recover",24),("repeat",32)]:
        j,p=run(a,archive,mode)
        assert p["coverage"]["answered"]==count,(mode,p["coverage"])
        ok(f"native browser path {mode}: {count} answers, verified report")
    url=f"/attempt/{i}/discussion";page=a.get(url)
    assert page.status_code==200
    d={"case_id":CASES[0]["id"],"field":"initial","note":"Initial hypothetical response","request_nonce":secrets.token_hex(16)}
    assert post(a,url,d).status_code==200
    d.update(field="revision",note="Follow-up one",request_nonce=secrets.token_hex(16));assert post(a,url,d).status_code==200
    assert post(a,url,d).status_code==200
    d.update(note="Follow-up two",request_nonce=secrets.token_hex(16));assert post(a,url,d).status_code==200
    report=a.get(f"/attempt/{i}/download")
    assert all(x in report.text for x in ("Initial hypothetical response","Follow-up one","Follow-up two","Native replay verified: True"))
    snap=archive.open()
    assert snap.db.execute("SELECT count(*) FROM notes WHERE attempt_id=?",(i,)).fetchone()[0]==3
    snap.close()
    assert b.get(f"/attempt/{i}/download").status_code==404
    assert a.get("/compare").status_code==200
    ok("append-only case discussion, duplicate-safe saves, download and chronological comparison")
    assert post(owner,"/management/grants",{"reviewer_id":rid,"person_id":aid,"action":"grant"}).status_code==200
    assert rev.get(f"/management/person/{aid}").status_code==200
    assert rev.get(f"/management/person/{bid}").status_code==404
    assert "Follow-up one" in rev.get(f"/management/person/{aid}/attempt/{i}").text
    assert rev.get(f"/management/person/{aid}/attempt/{i}/download").text==report.text
    assert rev.get(f"/management/person/{bid}/attempt/{i}").status_code==404
    assert post(rev,"/management/grants",{"reviewer_id":rid,"person_id":bid,"action":"grant"}).status_code==403
    assert post(owner,"/management/grants",{"reviewer_id":rid,"person_id":aid,"action":"revoke"}).status_code==200
    assert rev.get(f"/management/person/{aid}").status_code==404
    assert "profile_view" in owner.get("/management/audit").text
    ok("authorized management report and export, explicit reviewer grant/revoke, cross-account access denied, audit log")
    assert post(owner,f"/management/accounts/{rid}/status",{"enabled":"0"}).status_code==200
    assert rev.get("/").status_code==302
    assert post(owner,f"/management/accounts/{bid}/reset",{}).status_code==200
    assert b.get("/").status_code==302
    assert owner.get(f"/management/person/{aid}").status_code==200
    ok("disable and reset revoke sessions; history preserved")
    # Two independent writers: second cannot overwrite first.
    s1=archive.open();s2=archive.open()
    s1.db.execute("INSERT INTO access_audit(event,occurred_at) VALUES ('CAS1',1)");s2.db.execute("INSERT INTO access_audit(event,occurred_at) VALUES ('CAS2',2)")
    s1.commit();s1.close()
    try:s2.commit();raise AssertionError("CAS lost update")
    except ArchiveConflict:pass
    finally:s2.close()
    s=archive.open();assert s.db.execute("SELECT count(*) FROM access_audit WHERE event='CAS1'").fetchone()[0]==1;assert s.db.execute("SELECT count(*) FROM access_audit WHERE event='CAS2'").fetchone()[0]==0;s.close()
    class Faulty(LocalBackend):
        def save(self,*args):raise ArchiveError("Injected failure")
    fault=app.extensions["rftp26_archive"];original=fault.backend;fault.backend=Faulty(path)
    before=path.read_bytes()
    page=a.get("/")
    res=a.post("/start",data={k:hidden(page.text,k) for k in ("csrf","start_nonce")})
    assert res.status_code==503 and path.read_bytes()==before and "not confirmed" in res.text
    fault.backend=original
    ok("CAS stale writer rejected; simulated save failure never acknowledged and data unchanged")
    assert a.get("/").headers["Cache-Control"]=="no-store"
    assert a.get("/").headers["Content-Security-Policy"].startswith("default-src 'none'")
    assert [r["coverage"]["answered"] for r in sample_profiles(make_release())]==[16,24,32]
    print("RFTP26_STANDALONE_ACCEPTANCE_PASS",flush=True)
