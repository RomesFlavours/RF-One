"""AAE 0.8 Adaptive Learning Orchestrator. Offline synthetic lab, no employment decisions."""
from __future__ import annotations
import json,random,secrets,time,copy,hmac
from .runtime import enc,new_id,hash_token,check_release,family_by_id
from .studio import digest
from .retention import RetentionStore,DAY,number,report as retention_report
from .retention_bank import check_bank,require,SCOPE
REV="learning-0.8.0"; WINDOWS={1:2,7:10}; VALID={"correct","incorrect"}
TERMINAL={"correct","incorrect","skipped","missed_window","expired"}
LIMITS=["Only the last valid observation on the same rule triggers a lesson suggestion if incorrect; missing evidence is not an error.",
        "Acknowledgement is not proof of reading. Checks are distinct authored questions, not calibrated equivalents.",
        "A later correct answer after a lesson is an observed change, not proof of causal effect or mastery; other learning and retrieval practice are uncontrolled.",
        "No person-level score, ranking, employment decision, automatic course assignment, or production integration.",
        "Synthetic local lab; independent editorial audit and real-person validation, accessibility, privacy, and authorization are required before operational use."]
def check_content(c,p,b):
    check_release(p);check_bank(b,p)
    require(c.get("schema")=="aae.learning.content.v1" and c.get("scope")==SCOPE and c.get("revision")==REV,"Unsupported learning content")
    require(c.get("sha256")==digest({k:v for k,v in c.items() if k!="sha256"}),"Learning content digest mismatch")
    require((c["anchor_release_sha256"],c["source_sha256"],c["retention_bank_sha256"],c["language"])==(p["sha256"],p["source"]["sha256"],b["sha256"],p["language"]),"Content release/source/bank mismatch")
    fs=family_by_id(p);rows=c["families"];require(len(rows)==len(fs) and {f["family_id"] for f in rows}==set(fs),"Learning family coverage mismatch")
    require(c["editorial"]["status"]=="local_technical_review" and c["editorial"]["checked_families"]==[f["family_id"] for f in rows],"Local editorial review missing")
    norm=lambda s:" ".join(s.casefold().split())
    seen={norm(i["prompt"]) for f in fs.values() for i in f["items"]}|{norm(i["prompt"]) for f in b["families"] for i in f["items"]}
    ids=set()
    for f in rows:
        a=fs[f["family_id"]];require(f["unit_id"]==a["unit_id"] and f["source_refs"]==a["source_refs"] and f["title"]==a["title"] and f["lesson"]["rule"]==a["lesson"],"Lesson not bound to approved baseline source")
        require(isinstance(f["lesson"]["example"],str) and f["lesson"]["example"].strip(),"Missing lesson example")
        require([i["day"] for i in f["items"]]==list(WINDOWS),"One fresh check per required window")
        for i in f["items"]:
            require(set(i)=={"day","item_id","prompt","options","correct_index"} and isinstance(i["prompt"],str) and i["prompt"].strip() and norm(i["prompt"]) not in seen,"Duplicate or invalid check")
            require(len(i["options"])==4 and all(isinstance(x,str) and x.strip() for x in i["options"]) and len({norm(x) for x in i["options"]})==4 and type(i["correct_index"]) is int and 0<=i["correct_index"]<4,"Invalid check options/key")
            require(i["item_id"]=="LRN-"+digest([f["family_id"],{k:v for k,v in i.items() if k!="item_id"}])[:24] and i["item_id"] not in ids,"Check item identity mismatch")
            seen.add(norm(i["prompt"]));ids.add(i["item_id"])
    return True
def families(c):return {f["family_id"]:f for f in c["families"]}
def item(c,fid,day):return next(i for i in families(c)[fid]["items"] if i["day"]==day)
def draft(p,ret,c):
    rf={f["family_id"]:f for f in ret["rules"]} if ret else {}
    rows=[]
    for f in p["rules"]:
        fid=f["family_id"];evidence=[{"stage":e["slot"],"status":e["status"],"evidence_id":e["evidence_id"],"answer_event":e["answer_event"],"stream":"baseline"} for e in f["evidence"]]
        if fid in rf:evidence.extend({"stage":"D"+str(e["day"]),"status":e["status"],"evidence_id":e["evidence_id"],"answer_event":e["answer_event"],"stream":"retention"} for e in rf[fid]["recalls"])
        valid=[e for e in evidence if e["status"] in VALID];latest=valid[-1] if valid else None
        # Missing later scheduled checks are a coverage issue, not evidence of failure.
        missing=[e["stage"] for e in evidence if e["status"] not in VALID and (e["stage"] in ("B0","T") or e["stream"]=="retention")]
        reason="consolidate_rule" if latest and latest["status"]=="incorrect" else "coverage_review_only" if not latest or missing else "no_lesson_indicated"
        row={"family_id":fid,"unit_id":f["unit_id"],"title":f["rule_title"],"source_refs":copy.deepcopy(f["source_refs"]),"reason":reason,"latest_valid":latest,"coverage_gaps":missing,"observations":evidence}
        if reason=="consolidate_rule":row["micro_lesson"]=copy.deepcopy(families(c)[fid]["lesson"])
        rows.append(row)
    d={"schema":"rfone.aae.learning.draft.v1","scope":SCOPE,"engine":REV,"baseline_session_id":p["session_id"],"baseline_profile_sha256":p["profile_sha256"],"baseline_trace_head_sha256":p["integrity"]["trace_head_sha256"],"release_sha256":p["release_sha256"],"source_sha256":p["source_sha256"],"retention_episode_id":ret["episode_id"] if ret else None,"retention_report_sha256":ret["report_sha256"] if ret else None,"retention_trace_head_sha256":ret["trace_head_sha256"] if ret else None,"content_sha256":c["sha256"],"role":p["role"],"language":p["language"],"rules":rows,"limits":LIMITS}
    d["draft_sha256"]=digest(d);return d
def make_plan(d,c,selected,plan_id,seed,at):
    require(isinstance(selected,list) and len(selected)>0 and len(set(selected))==len(selected),"Select unique suggested rules")
    eligible={x["family_id"]:x for x in d["rules"] if x["reason"]=="consolidate_rule"}
    require(set(selected)<=set(eligible),"Only suggested rules can be approved")
    require(number(at) and at>=d["source_final_event_at"] and type(seed) is int and 0<=seed<2**64,"Invalid approval metadata")
    rows=[]
    for r in d["rules"]:
        if r["family_id"] not in selected:continue
        f=families(c)[r["family_id"]]
        rows.append({"family_id":r["family_id"],"unit_id":r["unit_id"],"title":r["title"],"source_refs":r["source_refs"],"prior_observation":r["latest_valid"],"lesson":f["lesson"],"lesson_sha256":digest(f["lesson"]),"checks":[{"day":day,"open_offset_seconds":day*DAY,"close_offset_seconds":close*DAY,"item_id":item(c,r["family_id"],day)["item_id"],"item_sha256":digest(item(c,r["family_id"],day))} for day,close in WINDOWS.items()]})
    plan={"schema":"aae.learning.plan.v1","scope":SCOPE,"engine":REV,"plan_id":plan_id,"seed":seed,"approved_at":at,"draft":d,"selected_family_ids":[r["family_id"] for r in rows],"rules":rows,"approval":"explicit_local_operator","schedule_anchor":"individual_lesson_acknowledgement","feedback_policy":"no_feedback_during_checks"}
    plan["plan_sha256"]=digest(plan);return plan
def initial(plan):
    return {r["family_id"]:{"lesson_status":"assigned","opened_at":None,"acknowledged_at":None,"checks":{d:{"status":"awaiting_lesson","opened_at":None,"answered_at":None,"closed_at":None,"event":None} for d in WINDOWS}} for r in plan["rules"]}
def question(plan,c,fid,day):
    i=item(c,fid,day);indices=list(range(4));random.Random(digest([plan["seed"],fid,day])).shuffle(indices)
    mapping={ "lopt_"+digest([plan["seed"],fid,day,n])[:32]:n for n in indices}
    return {"id":"lpres_"+digest([plan["seed"],fid,day])[:32],"prompt":i["prompt"],"options":[{"id":k,"text":i["options"][n]} for k,n in mapping.items()]},mapping
def transition(plan,c,state,event):
    kind=event["type"];fid=event["family_id"];now=event["at"];r=state.get(fid);require(r is not None,"Unknown assigned rule")
    if kind in {"open_lesson","ack_lesson","decline_lesson"}:
        require(set(event)=={"type","family_id","at"},"Malformed lesson event")
        if kind=="open_lesson":
            require(r["lesson_status"]=="assigned","Lesson already opened");r.update(lesson_status="opened",opened_at=now)
        elif kind=="ack_lesson":
            require(r["lesson_status"]=="opened","Open lesson before acknowledging");r.update(lesson_status="acknowledged",acknowledged_at=now)
            for w in r["checks"].values():w["status"]="scheduled"
        else:
            require(r["lesson_status"] in ("assigned","opened"),"Lesson already resolved");r["lesson_status"]="declined"
            for w in r["checks"].values():w["status"]="not_scheduled_lesson_declined"
        return
    day=event.get("day");require(type(day) is int and day in WINDOWS and r["lesson_status"]=="acknowledged","Check unavailable")
    w=r["checks"][day];start=r["acknowledged_at"]+day*DAY;end=r["acknowledged_at"]+WINDOWS[day]*DAY
    if kind=="open_check":
        require(set(event)=={"type","family_id","day","at"} and w["status"]=="scheduled" and start<=now<end,"Check not due")
        w.update(status="active",opened_at=now)
    elif kind in ("answer_check","skip_check"):
        q,m=question(plan,c,fid,day)
        require(w["status"]=="active" and start<=now<end and event.get("presentation_id")==q["id"],"Check no longer active")
        if kind=="answer_check":
            require(set(event)=={"type","family_id","day","at","presentation_id","choice_id"} and event["choice_id"] in m,"Invalid choice")
            result="correct" if m[event["choice_id"]]==item(c,fid,day)["correct_index"] else "incorrect"
        else:
            require(set(event)=={"type","family_id","day","at","presentation_id"},"Skip cannot contain choice");result="skipped"
        w.update(status=result,answered_at=now if result in VALID else None,closed_at=now)
    elif kind in ("missed_window","expired"):
        require(set(event)=={"type","family_id","day","at"} and now>=end and w["status"]==("scheduled" if kind=="missed_window" else "active"),"Invalid expiration")
        w.update(status=kind,closed_at=now)
    else:raise ValueError("Unknown learning event")
def replay(plan,c,events):
    state=initial(plan);prev="0"*64;last=plan["approved_at"]
    require(1<=len(events)<=100,"Missing/oversized learning trace")
    for n,event in enumerate(events,1):
        e={k:v for k,v in event.items() if k not in ("seq","sha")}
        require(event["seq"]==n and event["sha"]==digest([plan["plan_id"],n,prev,e]),"Learning event hash/sequence mismatch")
        require(number(e["at"]) and e["at"]>=last,"Learning clock regression")
        last=e["at"];prev=event["sha"]
        if n==1:require(e=={"type":"plan_approved","plan_sha256":plan["plan_sha256"],"at":plan["approved_at"]},"Approval event mismatch");continue
        transition(plan,c,state,e)
        fid=e["family_id"];r=state[fid]
        if "day" in e:
            w=r["checks"][e["day"]]
            if e["type"]=="open_check":w["presented_event"]={"seq":n,"sha256":prev}
            else:w["event"]={"seq":n,"sha256":prev}
        else:r["lesson_event"]={"seq":n,"sha256":prev}
    return state,last
def view(plan,c,state,now,version):
    rows=[]
    for f in plan["rules"]:
        fid=f["family_id"];s=state[fid];r={"family_id":fid,"title":f["title"],"lesson_status":s["lesson_status"],"checks":[]}
        if s["lesson_status"]=="opened":r["lesson"]=f["lesson"]
        for d,w in s["checks"].items():
            ack=s["acknowledged_at"];due=ack+d*DAY if ack is not None else None;exp=ack+WINDOWS[d]*DAY if ack is not None else None
            status=w["status"]
            if status=="scheduled" and due<=now<exp:status="due"
            # No correctness/choice mapping/evidence exposed to learner.
            if status in VALID:status="answered"
            x={"day":d,"status":status,"due_at":due,"expires_at":exp}
            if status=="active":x["question"]=question(plan,c,fid,d)[0]
            r["checks"].append(x)
        rows.append(r)
    return {"plan_id":plan["plan_id"],"version":version,"rules":rows}
def report(plan,c,state,events):
    rows=[]
    for f in plan["rules"]:
        fid=f["family_id"];s=state[fid];row={**copy.deepcopy(f),"lesson_status":s["lesson_status"],"lesson_opened_at":s["opened_at"],"lesson_acknowledged_at":s["acknowledged_at"],"lesson_event":s.get("lesson_event"),"observations":[]}
        for d,w in s["checks"].items():
            ack=s["acknowledged_at"];status=w["status"];i=item(c,fid,d)
            row["observations"].append({"day":d,"status":status,"evidence_id":"LRNEVI-"+digest([plan["plan_sha256"],i["item_id"],w.get("presented_event")])[:24],"item_id":i["item_id"],"item_sha256":digest(i),"actual_elapsed_days":round((w["answered_at"]-ack)/DAY,6) if w["answered_at"] is not None else None,"due_at":ack+d*DAY if ack is not None else None,"expires_at":ack+WINDOWS[d]*DAY if ack is not None else None,"presented_at":w["opened_at"],"answered_at":w["answered_at"],"presented_event":w.get("presented_event"),"terminal_event":w["event"],"observed_change":"earlier_incorrect_later_correct" if status=="correct" else "incorrect_at_both_observations" if status=="incorrect" else "not_observed"})
        latest=[o for o in row["observations"] if o["status"] in VALID]
        pending=any(o["status"] in ("scheduled","active","awaiting_lesson") for o in row["observations"])
        if s["lesson_status"]=="declined":note="lesson_declined_review_only"
        elif pending:note="awaiting_further_observations"
        elif latest and latest[-1]["status"]=="incorrect":note="latest_check_incorrect_review_rule"
        elif len(latest)<len(WINDOWS):note="incomplete_check_coverage_review_only"
        elif all(o["status"]=="correct" for o in latest):note="both_checks_correct_no_further_lesson_indicated"
        else:note="latest_check_correct_after_earlier_incorrect_review_pattern"
        row["training_review_note"]=note
        rows.append(row)
    checks=[o for r in rows for o in r["observations"]]
    complete=all(r["lesson_status"]=="declined" or (r["lesson_status"]=="acknowledged" and all(o["status"] in TERMINAL for o in r["observations"])) for r in rows)
    p={"schema":"rfone.aae.learning.report.v1","scope":SCOPE,"engine":REV,"plan_id":plan["plan_id"],"plan_sha256":plan["plan_sha256"],"draft_sha256":plan["draft"]["draft_sha256"],"baseline_session_id":plan["draft"]["baseline_session_id"],"baseline_profile_sha256":plan["draft"]["baseline_profile_sha256"],"retention_report_sha256":plan["draft"]["retention_report_sha256"],"release_sha256":plan["draft"]["release_sha256"],"source_sha256":plan["draft"]["source_sha256"],"content_sha256":c["sha256"],"status":"complete" if complete else "in_progress","event_count":len(events),"trace_head_sha256":events[-1]["sha"],"rules":rows,"coverage":{"assigned_rules":len(rows),"lessons_acknowledged":sum(r["lesson_status"]=="acknowledged" for r in rows),"lessons_declined":sum(r["lesson_status"]=="declined" for r in rows),"checks_planned":len(checks),"checks_answered":sum(o["status"] in VALID for o in checks),"checks_skipped":sum(o["status"]=="skipped" for o in checks),"checks_missed":sum(o["status"]=="missed_window" for o in checks),"checks_expired":sum(o["status"]=="expired" for o in checks)},"limits":LIMITS}
    p["report_sha256"]=digest(p);return p
class LearningStore(RetentionStore):
    def __init__(self,path,clock=time.time):
        super().__init__(path,clock)
        self.db.executescript("""CREATE TABLE IF NOT EXISTS learning_contents(sha TEXT PRIMARY KEY,bank_sha TEXT NOT NULL REFERENCES retention_banks(sha),payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS learning_plans(id TEXT PRIMARY KEY,baseline_sid TEXT UNIQUE NOT NULL REFERENCES sessions(id),content_sha TEXT NOT NULL REFERENCES learning_contents(sha),token_hash TEXT UNIQUE NOT NULL,plan TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS learning_events(plan_id TEXT NOT NULL REFERENCES learning_plans(id),seq INTEGER NOT NULL,payload TEXT NOT NULL,prev_sha TEXT NOT NULL,sha TEXT NOT NULL,PRIMARY KEY(plan_id,seq));
        CREATE TABLE IF NOT EXISTS learning_requests(plan_id TEXT NOT NULL REFERENCES learning_plans(id),request_id TEXT NOT NULL,payload_sha TEXT NOT NULL,PRIMARY KEY(plan_id,request_id));
        CREATE TABLE IF NOT EXISTS learning_reports(report_sha TEXT PRIMARY KEY,plan_id TEXT NOT NULL REFERENCES learning_plans(id),trace_head_sha TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS learning_no_new_retention AFTER INSERT ON retention_episodes WHEN EXISTS(SELECT 1 FROM learning_plans WHERE baseline_sid=NEW.baseline_sid) BEGIN SELECT RAISE(ABORT,'Learning already approved for baseline'); END;""")
    def enroll(self,baseline_sid,bank_sha,seed=None):
        with self.lock:
            require(not self.db.execute("SELECT 1 FROM learning_plans WHERE baseline_sid=?",(baseline_sid,)).fetchone(),"Learning already approved for baseline; do not mix recall protocol")
            return super().enroll(baseline_sid,bank_sha,seed)
    def register_content(self,p,b,c):
        check_content(c,p,b);self.register_bank(p,b)
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO learning_contents VALUES(?,?,?)",(c["sha256"],b["sha256"],enc(c)))
            require(self.db.execute("SELECT payload FROM learning_contents WHERE sha=?",(c["sha256"],)).fetchone()[0]==enc(c),"Content identity collision")
    def _content(self,sha):
        r=self.db.execute("SELECT * FROM learning_contents WHERE sha=?",(sha,)).fetchone();require(r is not None,"Unknown learning content")
        p,b=self._bank(r["bank_sha"]);c=json.loads(r["payload"]);check_content(c,p,b);require(c["sha256"]==sha,"Learning stored content mismatch");return p,c
    def _draft(self,sid,csha):
        p,c=self._content(csha);profile,t=self._baseline(sid,p);r=self.db.execute("SELECT id FROM retention_episodes WHERE baseline_sid=?",(sid,)).fetchone();ret=None
        now=self.clock();require(number(now) and now>=t,"Clock before baseline")
        if r:
            plan,b,events,w,last=self._episode(eid=r[0]);w=self._refresh(plan,b,events,w,last,now);ret=retention_report(plan,b,events,w)
            require(ret["status"]=="complete","Finish or await expiry of original recall windows before targeted learning")
        d=draft(profile,ret,c)
        # Persist the final observed source timestamp, not the preview wall-clock.
        d.pop("draft_sha256");d["source_final_event_at"]=ret["last_event_at"] if ret else t;d["draft_sha256"]=digest(d)
        return d,c
    def learning_preview(self,sid,csha):
        with self.lock:
            self.tx()
            try:
                d,_=self._draft(sid,csha);self.db.execute("COMMIT");return d
            except Exception:self.db.execute("ROLLBACK");raise
    def _append_learning(self,pid,events,e):
        n=len(events)+1;prev=events[-1]["sha"] if events else "0"*64;sha=digest([pid,n,prev,e])
        self.db.execute("INSERT INTO learning_events VALUES(?,?,?,?,?)",(pid,n,enc(e),prev,sha));events.append({"seq":n,"sha":sha,**e})
    def learning_approve(self,sid,csha,dsha,selected):
        with self.lock:
            self.tx()
            try:
                require(not self.db.execute("SELECT 1 FROM learning_plans WHERE baseline_sid=?",(sid,)).fetchone(),"Learning plan already approved; keep original token")
                d,c=self._draft(sid,csha);require(d["draft_sha256"]==dsha,"Draft changed: review again")
                pid=new_id("learn_");token=secrets.token_urlsafe(32);now=self.clock();plan=make_plan(d,c,selected,pid,secrets.randbits(64),now)
                self.db.execute("INSERT INTO learning_plans VALUES(?,?,?,?,?)",(pid,sid,csha,hash_token(token),enc(plan)))
                events=[];self._append_learning(pid,events,{"type":"plan_approved","plan_sha256":plan["plan_sha256"],"at":now});s,_=replay(plan,c,events);self.db.execute("COMMIT")
                return {"plan_id":pid,"token":token,"view":view(plan,c,s,now,len(events))}
            except Exception:self.db.execute("ROLLBACK");raise
    def _learning(self,token=None,pid=None):
        if token is not None:
            if not isinstance(token,str) or not 1<=len(token)<=200:raise PermissionError("Invalid learning token")
            row=self.db.execute("SELECT * FROM learning_plans WHERE token_hash=?",(hash_token(token),)).fetchone()
            if not row:raise PermissionError("Invalid learning token")
        else:
            row=self.db.execute("SELECT * FROM learning_plans WHERE id=?",(pid,)).fetchone();require(row is not None,"Unknown learning plan")
        plan=json.loads(row["plan"]);d,c=self._draft(row["baseline_sid"],row["content_sha"])
        require(plan==make_plan(d,c,plan["selected_family_ids"],row["id"],plan["seed"],plan["approved_at"]),"Learning plan/source integrity conflict")
        events=[];prev="0"*64
        for n,r in enumerate(self.db.execute("SELECT * FROM learning_events WHERE plan_id=? ORDER BY seq",(row["id"],)),1):
            require(r["seq"]==n and r["prev_sha"]==prev,"Learning stored chain mismatch");e=json.loads(r["payload"]);prev=r["sha"];events.append({"seq":n,"sha":prev,**e})
        s,last=replay(plan,c,events);now=self.clock();require(number(now) and now>=last,"Clock regressed")
        for fid,r in s.items():
            if r["acknowledged_at"] is None:continue
            for day,w in r["checks"].items():
                if w["status"] in ("scheduled","active") and now>=r["acknowledged_at"]+WINDOWS[day]*DAY:
                    self._append_learning(row["id"],events,{"type":"missed_window" if w["status"]=="scheduled" else "expired","family_id":fid,"day":day,"at":now})
        s,_=replay(plan,c,events);return plan,c,events,s,now
    def learning_view(self,token):
        with self.lock:
            self.tx()
            try:
                p,c,e,s,n=self._learning(token=token);v=view(p,c,s,n,len(e));self.db.execute("COMMIT");return v
            except Exception:self.db.execute("ROLLBACK");raise
    def learning_act(self,token,version,request_id,action,body):
        require(type(version) is int and isinstance(request_id,str) and 8<=len(request_id)<=100 and isinstance(body,dict),"Malformed learning request")
        require(action in ("open_lesson","ack_lesson","decline_lesson","open_check","answer_check","skip_check") and not ({"type","at"}&set(body)),"Invalid learning action")
        sig=digest([version,action,body])
        with self.lock:
            self.tx()
            try:
                p,c,e,s,n=self._learning(token=token);pid=p["plan_id"];old=self.db.execute("SELECT payload_sha FROM learning_requests WHERE plan_id=? AND request_id=?",(pid,request_id)).fetchone()
                if old:require(hmac.compare_digest(old[0],sig),"Learning idempotency conflict")
                else:
                    require(version==len(e),"Stale learning version: refresh");ev={"type":action,"at":n,**body}
                    transition(p,c,s,ev);self._append_learning(pid,e,ev);s,_=replay(p,c,e);self.db.execute("INSERT INTO learning_requests VALUES(?,?,?)",(pid,request_id,sig))
                v=view(p,c,s,n,len(e));self.db.execute("COMMIT");return v
            except Exception:self.db.execute("ROLLBACK");raise
    def learning_report(self,pid,trace=False):
        with self.lock:
            self.tx()
            try:
                p,c,e,s,n=self._learning(pid=pid);r=report(p,c,s,e)
                sha=r["report_sha256"];data=enc(r)
                self.db.execute("INSERT OR IGNORE INTO learning_reports VALUES(?,?,?,?)",(sha,pid,r["trace_head_sha256"],data))
                require(self.db.execute("SELECT payload FROM learning_reports WHERE report_sha=?",(sha,)).fetchone()[0]==data,"Learning report snapshot conflict")
                self.db.execute("COMMIT");return {"plan":p,"events":e,"report":r} if trace else r
            except Exception:self.db.execute("ROLLBACK");raise
    def learning_handoff(self,pid):
        r=self.learning_report(pid)
        x={"schema":"rfone.training.learning_handoff.v1","scope":SCOPE,"target":"RF-One Training","operation":"review_only_no_auto_assignment","idempotency_key":r["report_sha256"],"identity_binding":"local_baseline_session_only_no_person_identity","report":r,"requires":["authorized identity binding","content version mapping","human review","privacy and access control","validation before real-person use"]}
        x["handoff_sha256"]=digest(x);return x
