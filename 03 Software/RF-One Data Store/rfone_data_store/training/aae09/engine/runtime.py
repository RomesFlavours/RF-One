"""AAE Adaptive Assessment Runtime 0.5 — local, deterministic practice sandbox.
No applicant data, no automated hiring outcome, no external API in session path.
"""
from __future__ import annotations
import copy, hashlib, hmac, json, random, secrets, sqlite3, threading, time
from pathlib import Path
from .studio import digest
from .semantic import assert_pass
SCHEMA="aae.runtime.release.v1"; REV="runtime-0.5.0"; SLOTS=("B0","R","T","X")
def enc(x):return json.dumps(x,ensure_ascii=False,separators=(",",":"),sort_keys=True)
def hash_token(s):return hashlib.sha256(s.encode()).hexdigest()
def new_id(prefix):return prefix+secrets.token_hex(16)
def check_release(p):
    if p.get("schema")!=SCHEMA or p.get("scope")!="local_synthetic_practice_only" or p.get("revision")!=REV:raise ValueError("Unsupported runtime package")
    payload={k:v for k,v in p.items() if k!="sha256"}
    if p.get("sha256")!=digest(payload):raise ValueError("Package digest mismatch")
    output=p["output"];families=output["families"]
    if not 3<=len(families)<=8 or any(f["protocol"]!="learning" for f in families):raise ValueError("Runtime requires 3–8 distinct learning families")
    if len({f["id"] for f in families})!=len(families) or len({f["unit_id"] for f in families})!=len(families):raise ValueError("Duplicate family or unit")
    if p["editorial"]["scope"]!="technical_lab_only" or p["editorial"]["checked_families"]!=[f["id"] for f in families]:raise ValueError("Missing lab editorial review")
    assert_pass(p["source"],p["units"],output,p["role"],p["language"])
    return True
def build_release(source,units,output,role,language):
    # Caller must have inspected EACH source, item, key and distractor. Not company policy sign-off.
    p={"schema":SCHEMA,"revision":REV,"scope":"local_synthetic_practice_only","source":source,"units":units,"output":output,"role":role,"language":language,
       "editorial":{"scope":"technical_lab_only","checked_families":[f["id"] for f in output["families"]],"note":"Technical review of exact source and question family; NOT company approval or employee/applicant assessment authorization."}}
    p["sha256"]=digest(p);check_release(p);return p
def family_by_id(pack):return {x["id"]:x for x in pack["output"]["families"]}
def initial(pack,seed,budget):
    fams=list(family_by_id(pack));random.Random(seed).shuffle(fams)
    if type(budget) is not int or not len(fams)<=budget<=4*len(fams):raise ValueError("Budget must allow at least one baseline per family")
    return {"phase":"ready","seed":seed,"budget":budget,"order":fams,"answers":[],"lessons":[],"current":None,"feedback":None,"completed_reason":None,"omitted":[],"presented":0}
def by_family(state,fid):return [a for a in state["answers"] if a["family_id"]==fid]
def pending_for(st,fid):
    a=by_family(st,fid);m={x["slot"]:x for x in a}
    if not a:return "B0"
    if m["B0"]["result"]=="skipped":return None
    if m["B0"]["result"]=="incorrect" and "R" not in m:return "R"
    if "T" not in m:return "T"
    if "X" not in m and (m["T"]["result"]=="incorrect" or m.get("R",{}).get("result")=="incorrect"):return "X"
    return None
def gap(st,fid):
    a=by_family(st,fid)
    if not a:return []
    return list(dict.fromkeys(x["family_id"] for x in st["answers"][a[-1]["answer_index"]+1:] if x["family_id"]!=fid and x["result"] in ("correct","incorrect")))
def choose(st):
    pending=[(f,pending_for(st,f)) for f in st["order"]];pending=[(f,k) for f,k in pending if k]
    if not pending:return None,"coverage_complete"
    remaining=st["budget"]-st["presented"]
    if remaining<=0:return None,"question_budget"
    baseline=[(f,k) for f,k in pending if k=="B0"]
    if remaining<=len(baseline):return baseline[0],None
    due=[(f,k) for f,k in pending if k!="B0" and len(gap(st,f))>=2]
    # Interleave eligible first follow-ups with unasked baselines, never let a
    # stream of follow-ups exhaust the other concepts needed for spacing.
    if baseline:
        if not due or not st["answers"] or st["answers"][-1]["slot"]!="B0":return baseline[0],None
        first_due=[(f,k) for f,k in due if len(by_family(st,f))==1]
        if first_due:return min(first_due,key=lambda x:by_family(st,x[0])[-1]["answer_index"]),None
        return baseline[0],None
    # Reserve shallower routes before more trials on already-practised concepts.
    if due:return min(due,key=lambda x:(len(by_family(st,x[0])),by_family(st,x[0])[-1]["answer_index"])),None
    return None,"spacing_unavailable"
def progress(st,pack,now,events):
    pick,reason=choose(st)
    if pick is None:
        st["phase"]="complete";st["current"]=None;st["completed_reason"]=reason
        st["omitted"]=[{"family_id":f,"slot":k,"reason":reason} for f in st["order"] if (k:=pending_for(st,f))]
        events.append({"type":"completed","reason":reason,"presented":st["presented"],"omitted":st["omitted"],"at":now});return
    f,slot=pick;raw=next(i for i in family_by_id(pack)[f]["items"] if i["slot"]==slot)
    item_id=new_id("item_");labels=[new_id("opt_") for _ in raw["options"]];options=[{"id":labels[i],"text":x} for i,x in enumerate(raw["options"])]
    # Stable ordering after persistence; per presentation independent randomization.
    random.Random(digest([st["seed"],f,slot])).shuffle(options)
    st["presented"]+=1;st["phase"]="question"
    st["current"]={"id":item_id,"family_id":f,"slot":slot,"prompt":raw["prompt"],"options":options,"correct_id":labels[raw["correct_index"]],"presented_at":now,"gap_families":gap(st,f)}
    events.append({"type":"presented","item_id":item_id,"family_id":f,"slot":slot,"gap_families":gap(st,f),"at":now,
                   "item_content_sha256":digest(raw),"option_map":[{"id":o["id"],"index":raw["options"].index(o["text"])} for o in options]})
def transition(st,pack,action,body,now):
    events=[]
    if action=="answer" or action=="skip":
        if st["phase"]!="question" or body.get("item_id")!=st["current"]["id"]:raise ValueError("Answer does not match current question")
        q=st["current"];choice=body.get("option_id")
        if action=="answer" and choice not in {o["id"] for o in q["options"]}:raise ValueError("Unknown option")
        if action=="skip" and choice is not None:raise ValueError("Skip cannot contain answer")
        result="skipped" if action=="skip" else "correct" if choice==q["correct_id"] else "incorrect"
        ans={"item_id":q["id"],"family_id":q["family_id"],"slot":q["slot"],"result":result,"choice_id":choice,"chosen_text":next((o["text"] for o in q["options"] if o["id"]==choice),None),"answer_index":len(st["answers"]),"gap_families":q["gap_families"],"prior_lessons":sum(x["family_id"]==q["family_id"] for x in st["lessons"]),"elapsed_wall_seconds":round(max(0,now-q["presented_at"]),3),"at":now}
        st["answers"].append(ans);events.append({"type":"answer",**ans});st["current"]=None
        if result=="incorrect":
            fam=family_by_id(pack)[q["family_id"]]
            st["feedback"]={"id":new_id("lesson_"),"family_id":q["family_id"],"after_slot":q["slot"],"correct_text":next(o["text"] for o in q["options"] if o["id"]==q["correct_id"]),"lesson":fam["lesson"],"shown_at":now}
            st["phase"]="feedback";events.append({"type":"feedback_presented","feedback_id":st["feedback"]["id"],"family_id":q["family_id"],"after_slot":q["slot"],"at":now,
                           "feedback_sha256":digest([st["feedback"]["correct_text"],st["feedback"]["lesson"]])})
        else:progress(st,pack,now,events)
    elif action=="ack":
        if st["phase"]!="feedback" or body.get("feedback_id")!=st["feedback"]["id"]:raise ValueError("Feedback does not match")
        f=st["feedback"];lesson={"feedback_id":f["id"],"family_id":f["family_id"],"after_slot":f["after_slot"],"acknowledged_at":now,"elapsed_wall_seconds":round(max(0,now-f["shown_at"]),3)}
        st["lessons"].append(lesson);events.append({"type":"feedback_acknowledged",**lesson,"at":now});st["feedback"]=None
        progress(st,pack,now,events)
    elif action=="finish":
        if st["phase"]=="complete":raise ValueError("Already completed")
        st["phase"]="complete";st["current"]=None;st["feedback"]=None;st["completed_reason"]="participant_stopped"
        st["omitted"]=[{"family_id":f,"slot":k,"reason":"participant_stopped"} for f in st["order"] if (k:=pending_for(st,f))]
        events.append({"type":"completed","reason":"participant_stopped","at":now})
    else:raise ValueError("Unsupported action")
    return events
def projection(st,version):
    # No future questions, item slots, family identifiers, private answer keys, audit, sources or scoring.
    p={"version":version,"phase":st["phase"],"answered":len(st["answers"]),"presented":st["presented"],"max_questions":st["budget"]}
    if st["phase"]=="question":p["question"]={k:st["current"][k] for k in ("id","prompt","options")}
    if st["phase"]=="feedback":p["feedback"]={k:st["feedback"][k] for k in ("id","lesson","correct_text")}
    if st["phase"]=="complete":p["message"]="Practice session complete. Thank you."
    return p
def obs(st,pack,sid):
    rows=[]
    for fid in st["order"]:
        fam=family_by_id(pack)[fid];a={x["slot"]:x for x in by_family(st,fid)}
        row={"family_id":fid,"unit_id":fam["unit_id"],"title":fam["title"],"source_refs":fam["source_refs"],"slots":{}}
        for k in SLOTS:
            if k in a:
                x=a[k];row["slots"][k]={"status":x["result"],"prior_lessons_acknowledged":x["prior_lessons"],"distinct_intervening_families":len(x["gap_families"]),"elapsed_wall_seconds":x["elapsed_wall_seconds"],"item_id":x["item_id"]}
            else:
                reason="not_presented"
                if k=="R" and a.get("B0",{}).get("result")=="correct":reason="not_required_baseline_correct"
                elif a.get("B0",{}).get("result")=="skipped":reason="baseline_skipped"
                elif k=="X" and a.get("T",{}).get("result")!="incorrect" and a.get("R",{}).get("result")!="incorrect":reason="not_triggered"
                else:reason=next((x["reason"] for x in st["omitted"] if x["family_id"]==fid and x["slot"]==k),reason)
                row["slots"][k]={"status":"not_observed","reason":reason}
        rows.append(row)
    def measure(pred,denom_label):
        found=[x for x in st["answers"] if pred(x)];answered=[x for x in found if x["result"]!="skipped"]
        return {"correct":sum(x["result"]=="correct" for x in answered),"answered":len(answered),"skipped":len(found)-len(answered),"presented_and_answered_or_skipped":len(found),"denominator":denom_label}
    return {"schema":"rfone.aae.observations.v2","runtime":REV,"scope":"synthetic_practice_only","session_id":sid,"source_sha256":pack["source"]["sha256"],"release_sha256":pack["sha256"],"role":pack["role"],"language":pack["language"],"status":st["phase"],"completion_reason":st["completed_reason"],"question_budget":st["budget"],"presented":st["presented"],"lessons_acknowledged":len(st["lessons"]),
        "measures":{"baseline":measure(lambda x:x["slot"]=="B0","initial answers, before any same-rule feedback"),"reformulation_after_lesson":measure(lambda x:x["slot"]=="R" and x["prior_lessons"]>=1,"only initial errors with acknowledged feedback and reformulation answered"),"transfer_uncoached":measure(lambda x:x["slot"]=="T" and x["prior_lessons"]==0,"transfer with no acknowledged same-rule lesson"),"transfer_after_lesson":measure(lambda x:x["slot"]=="T" and x["prior_lessons"]>=1,"transfer after one or more acknowledged same-rule lessons"),"extension_conditional":measure(lambda x:x["slot"]=="X","optional additional practice, not comparable across paths")},
        "families":rows,"limitations":["No IQ/personality/composite score or hiring recommendation.","Conditional denominators differ by route; skipped and unobserved are not incorrect.","Acknowledgement is not proof of reading; wall elapsed includes interruptions and is not scored.","Short in-session spacing does not demonstrate long-term retention.","Lab only: do not connect to real applicants without validation, authorization and review."]}
class Store:
    def __init__(self,path,clock=time.time):
        self.clock=clock;self.lock=threading.RLock();self.db=sqlite3.connect(str(path),isolation_level=None,check_same_thread=False);self.db.row_factory=sqlite3.Row
        self.db.executescript("""PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;
        CREATE TABLE IF NOT EXISTS releases(sha TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, release_sha TEXT NOT NULL REFERENCES releases(sha), version INTEGER NOT NULL, state TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events(session_id TEXT NOT NULL REFERENCES sessions(id), seq INTEGER NOT NULL, payload TEXT NOT NULL, prev_sha TEXT NOT NULL, sha TEXT NOT NULL, PRIMARY KEY(session_id,seq));
        CREATE TABLE IF NOT EXISTS requests(session_id TEXT NOT NULL REFERENCES sessions(id), request_id TEXT NOT NULL, payload_sha TEXT NOT NULL, PRIMARY KEY(session_id,request_id));
        CREATE TABLE IF NOT EXISTS profile_snapshots(profile_sha TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), engine TEXT NOT NULL, release_sha TEXT NOT NULL REFERENCES releases(sha), trace_head_sha TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_profile_session ON profile_snapshots(session_id);""")
    def tx(self):self.db.execute("BEGIN IMMEDIATE")
    def register(self,pack):
        check_release(pack)
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO releases VALUES (?,?)",(pack["sha256"],enc(pack)))
            if self.db.execute("SELECT payload FROM releases WHERE sha=?",(pack["sha256"],)).fetchone()[0]!=enc(pack):raise ValueError("Release collision")
    def _pack(self,sha):
        row=self.db.execute("SELECT payload FROM releases WHERE sha=?",(sha,)).fetchone()
        if not row:raise ValueError("Release not found")
        pack=json.loads(row[0]);check_release(pack);return pack
    def _log(self,sid,events):
        row=self.db.execute("SELECT seq,sha FROM events WHERE session_id=? ORDER BY seq DESC LIMIT 1",(sid,)).fetchone();seq,prev=(row["seq"],row["sha"]) if row else (0,"0"*64)
        for e in events:
            seq+=1;sha=digest([sid,seq,prev,e]);self.db.execute("INSERT INTO events VALUES(?,?,?,?,?)",(sid,seq,enc(e),prev,sha));prev=sha
    def create(self,sha,budget,seed=None):
        with self.lock:
            self.tx()
            try:
                pack=self._pack(sha);seed=secrets.randbits(64) if seed is None else seed;st=initial(pack,seed,budget);sid=new_id("sess_");token=secrets.token_urlsafe(32);now=self.clock();events=[{"type":"session_created","release_sha":sha,"budget":budget,"at":now,"trace_schema":"aae.runtime.trace.v2","seed":seed}];progress(st,pack,now,events)
                self.db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",(sid,hash_token(token),sha,1,enc(st)));self._log(sid,events);self.db.execute("COMMIT")
                return {"session_id":sid,"token":token,"view":projection(st,1)}
            except Exception:self.db.execute("ROLLBACK");raise
    def _session(self,token):
        if not isinstance(token,str) or not token or len(token)>200:raise PermissionError("Invalid session token")
        r=self.db.execute("SELECT * FROM sessions WHERE token_hash=?",(hash_token(token),)).fetchone()
        if not r:raise PermissionError("Invalid session token")
        return r
    def view(self,token):
        with self.lock:
            r=self._session(token);return projection(json.loads(r["state"]),r["version"])
    def act(self,token,version,request_id,action,body):
        if type(version) is not int or not isinstance(request_id,str) or not 8<=len(request_id)<=100 or not isinstance(body,dict):raise ValueError("Malformed request")
        sig=digest([version,action,body])
        with self.lock:
            self.tx()
            try:
                r=self._session(token);sid=r["id"];st=json.loads(r["state"])
                old=self.db.execute("SELECT payload_sha FROM requests WHERE session_id=? AND request_id=?",(sid,request_id)).fetchone()
                if old:
                    if not hmac.compare_digest(old["payload_sha"],sig):raise ValueError("Idempotency conflict")
                    self.db.execute("COMMIT");return projection(st,r["version"])
                if version!=r["version"]:raise ValueError("Stale version: refresh session")
                p=self._pack(r["release_sha"]);events=transition(st,p,action,body,self.clock());v=version+1
                self.db.execute("UPDATE sessions SET version=?,state=? WHERE id=? AND version=?",(v,enc(st),sid,version));self._log(sid,events);self.db.execute("INSERT INTO requests VALUES(?,?,?)",(sid,request_id,sig));self.db.execute("COMMIT");return projection(st,v)
            except Exception:self.db.execute("ROLLBACK");raise
    def report(self,sid):
        with self.lock:
            r=self.db.execute("SELECT * FROM sessions WHERE id=?",(sid,)).fetchone()
            if not r:raise ValueError("Session not found")
            return obs(json.loads(r["state"]),self._pack(r["release_sha"]),sid)
    def trace(self,sid):
        with self.lock:
            rows=self.db.execute("SELECT * FROM events WHERE session_id=? ORDER BY seq",(sid,)).fetchall()
            if not rows:raise ValueError("Session not found")
            prev="0"*64;out=[]
            for i,r in enumerate(rows,1):
                e=json.loads(r["payload"])
                if r["seq"]!=i or r["prev_sha"]!=prev or r["sha"]!=digest([sid,i,prev,e]):raise ValueError("Event integrity mismatch")
                out.append({"seq":i,"sha":r["sha"],**e});prev=r["sha"]
            return out
    def profile(self,sid):
        from .profile_engine import derive_profile
        with self.lock:
            self.tx()
            try:
                r=self.db.execute("SELECT * FROM sessions WHERE id=?",(sid,)).fetchone()
                if not r:raise ValueError("Session not found")
                st=json.loads(r["state"]);pack=self._pack(r["release_sha"])
                result=derive_profile(pack,sid,self.trace(sid),seed=st["seed"],expected_observations=obs(st,pack,sid),expected_state=st)
                sha=result["profile_sha256"];payload=enc(result)
                self.db.execute("INSERT OR IGNORE INTO profile_snapshots VALUES(?,?,?,?,?,?)",(sha,sid,result["engine"],result["release_sha256"],result["integrity"]["trace_head_sha256"],payload))
                if self.db.execute("SELECT payload FROM profile_snapshots WHERE profile_sha=?",(sha,)).fetchone()[0]!=payload:raise ValueError("Stored profile snapshot integrity conflict")
                self.db.execute("COMMIT");return result
            except Exception:self.db.execute("ROLLBACK");raise
    def profile_history(self,sid):
        with self.lock:
            if not self.db.execute("SELECT 1 FROM sessions WHERE id=?",(sid,)).fetchone():raise ValueError("Session not found")
            return [dict(r) for r in self.db.execute("SELECT profile_sha,engine,release_sha,trace_head_sha FROM profile_snapshots WHERE session_id=? ORDER BY profile_sha",(sid,)).fetchall()]
    def close(self):
        with self.lock:self.db.close()
