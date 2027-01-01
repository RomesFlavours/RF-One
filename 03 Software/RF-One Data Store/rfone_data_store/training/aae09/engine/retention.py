"""AAE 0.7. Event-sourced longitudinal practice with audited held-out items.
Local synthetic lab only; no estimates of person-level memory or hiring outcomes.
"""
from __future__ import annotations
import copy,json,math,random,secrets,time,hmac
from .runtime import Store,enc,new_id,hash_token,check_release,obs
from .studio import digest
from .profile_engine import derive_profile,ident
from .retention_bank import check_bank,item_for,DAYS,SCOPE,require
DAY=86400;WINDOWS={1:2,7:10,30:37};REV="retention-0.7.0";PLAN_SCHEMA="aae.retention.plan.v1";REPORT_SCHEMA="rfone.aae.retention.v1"
TERMINAL={"completed","participant_stopped","expired","missed_window"}
def number(x):return type(x) in (int,float) and math.isfinite(x)
def iso_round(x):return round(x,3)
def anchor_kind(row):
    a=[x for x in row["evidence"] if x["status"] in ("correct","incorrect")]
    if not a:return {"kind":"no_prior_answer","evidence_id":None,"slot":None,"result":None,"prior_feedback_count":None}
    last=a[-1]
    kind="last_observed_incorrect" if last["status"]=="incorrect" else "last_observed_correct_after_feedback" if last["prior_feedback_ack_events"] else "last_observed_correct_without_feedback"
    return {"kind":kind,"evidence_id":last["evidence_id"],"slot":last["slot"],"result":last["status"],"prior_feedback_count":len(last["prior_feedback_ack_events"])}
def make_plan(anchor,bank,profile,baseline_completed_at,eid,seed):
    require(profile["release_sha256"]==anchor["sha256"] and profile["scope"]==SCOPE,"Baseline release/scope mismatch")
    require(number(baseline_completed_at),"Invalid baseline completion time")
    fids=[x["family_id"] for x in profile["rules"]];require(len(fids)==len(bank["families"]) and set(fids)=={f["family_id"] for f in bank["families"]},"Baseline rule set mismatch")
    rules=[{"family_id":f["family_id"],"unit_id":f["unit_id"],"title":f["rule_title"],"source_refs":f["source_refs"],"anchor":anchor_kind(f)} for f in profile["rules"]]
    windows=[]
    for day in DAYS:
        order=list(fids);random.Random(digest([seed,day])).shuffle(order)
        windows.append({"day":day,"due_at":baseline_completed_at+day*DAY,"expires_at":baseline_completed_at+WINDOWS[day]*DAY,"items":[{"family_id":f,"item_id":item_for(bank,f,day)["item_id"],"item_sha256":digest(item_for(bank,f,day))} for f in order]})
    p={"schema":PLAN_SCHEMA,"engine":REV,"scope":SCOPE,"episode_id":eid,"seed":seed,"baseline_session_id":profile["session_id"],"baseline_profile_sha256":profile["profile_sha256"],"baseline_trace_head_sha256":profile["integrity"]["trace_head_sha256"],"baseline_completed_at":baseline_completed_at,"anchor_release_sha256":anchor["sha256"],"source_sha256":anchor["source"]["sha256"],"retention_bank_sha256":bank["sha256"],"role":anchor["role"],"language":anchor["language"],"rules":rules,"windows":windows,"feedback_policy":"no_feedback_during_followups"}
    p["plan_sha256"]=digest(p);return p
def evref(e):return {"seq":e["seq"],"sha256":e["sha"]}
def bare(e):return {k:v for k,v in e.items() if k not in ("seq","sha")}
def verify_plan(plan,anchor,bank,profile,completed_at):
    require(ident(plan.get("episode_id"),"episode_") and type(plan.get("seed")) is int and 0<=plan["seed"]<2**64,"Invalid plan identity")
    expected=make_plan(anchor,bank,profile,completed_at,plan["episode_id"],plan["seed"]);require(plan==expected,"Plan does not match trusted baseline or bank")
    return True
def replay(plan,bank,events):
    """Rebuild windows, presented items, and answer records from the chain. No mutable outcome table."""
    require(isinstance(events,list) and 1<=len(events)<=120,"Invalid episode event count")
    windows={w["day"]:{"plan":w,"status":"scheduled","presentations":[],"answers":{},"current":None,"opened_at":None,"closed_at":None,"close_event":None} for w in plan["windows"]}
    eid=plan["episode_id"];prev="0"*64;last=plan["baseline_completed_at"];optionids=set();presentationids=set()
    for n,e in enumerate(events,1):
        require(type(e.get("seq")) is int and e["seq"]==n and e.get("sha")==digest([eid,n,prev,bare(e)]),"Retention event hash/sequence mismatch")
        require(number(e.get("at")) and e["at"]>=last,"Clock regression in retention trace")
        last=e["at"];prev=e["sha"];t=e["type"]
        if n==1:
            require(bare(e)=={"type":"episode_created","at":last,"plan_sha256":plan["plan_sha256"]},"Episode creation mismatch");continue
        day=e.get("day");require(day in windows and type(day) is int,"Invalid recall window")
        w=windows[day];wp=w["plan"];within=wp["due_at"]<=last<wp["expires_at"]
        if t=="window_opened":
            require(set(bare(e))=={"type","day","at"} and w["status"]=="scheduled" and within and not any(x["status"]=="active" for x in windows.values()),"Window opening invalid or outside interval")
            # Previous overdue windows must already be closed.
            require(all(x["status"] in TERMINAL for d,x in windows.items() if d<day),"Earlier window not closed")
            w["status"]="active";w["opened_at"]=last
        elif t=="presented":
            require(w["status"]=="active" and w["current"] is None and within,"Unexpected recall presentation")
            idx=len(w["presentations"]);require(idx<len(wp["items"]),"Recall item budget exceeded")
            planned=wp["items"][idx];i=item_for(bank,planned["family_id"],day)
            require(set(bare(e))=={"type","day","at","family_id","item_id","item_sha256","presentation_id","option_map"} and {k:e[k] for k in planned}==planned,"Recall item/order mismatch")
            pid=e["presentation_id"];require(ident(pid,"rpres_") and pid not in presentationids,"Duplicate presentation ID");presentationids.add(pid)
            m=e["option_map"];require(isinstance(m,list) and len(m)==4 and all(isinstance(x,dict) and set(x)=={"id","index"} and ident(x["id"],"ropt_") and type(x["index"]) is int for x in m),"Invalid option mapping")
            order=list(range(4));random.Random(digest([plan["seed"],day,i["item_id"]])).shuffle(order)
            ids={x["id"] for x in m};require(len(ids)==4 and not ids&optionids and [x["index"] for x in m]==order,"Option order/id mismatch")
            optionids.update(ids);w["current"]=e;w["presentations"].append(e)
        elif t=="answered":
            require(w["status"]=="active" and w["current"] is not None and within,"Recall answer outside active window")
            pe=w["current"];require(set(bare(e))=={"type","day","at","presentation_id","item_id","choice_id","result"} and e["presentation_id"]==pe["presentation_id"] and e["item_id"]==pe["item_id"],"Recall answer item mismatch")
            if e["choice_id"] is None:expected="skipped"
            else:
                m={x["id"]:x["index"] for x in pe["option_map"]};require(e["choice_id"] in m,"Recall option not presented")
                i=item_for(bank,pe["family_id"],day);expected="correct" if m[e["choice_id"]]==i["correct_index"] else "incorrect"
            require(e["result"]==expected,"Recall result contradicts key")
            w["answers"][pe["item_id"]]=e;w["current"]=None
        elif t=="window_closed":
            require(set(bare(e))=={"type","day","at","reason"},"Invalid window close event")
            reason=e["reason"]
            if reason=="completed":require(w["status"]=="active" and within and len(w["answers"])==len(wp["items"]) and w["current"] is None,"Invalid completed window")
            elif reason=="participant_stopped":require(w["status"]=="active" and within,"Invalid stopped window")
            elif reason=="expired":require(w["status"]=="active" and last>=wp["expires_at"],"Window not expired")
            elif reason=="missed_window":require(w["status"]=="scheduled" and last>=wp["expires_at"],"Window not missed")
            else:raise ValueError("Unknown close reason")
            w["status"]=reason;w["closed_at"]=last;w["close_event"]=e;w["current"]=None
        else:raise ValueError("Unknown retention event")
    return windows,last
def project(plan,bank,windows,now,version):
    out={"episode_id":plan["episode_id"],"version":version,"windows":[],"phase":"waiting"}
    for d,w in windows.items():
        wp=w["plan"];s=w["status"]
        if s=="scheduled" and wp["due_at"]<=now<wp["expires_at"]:s="due"
        out["windows"].append({"day":d,"due_at":wp["due_at"],"expires_at":wp["expires_at"],"status":s,"answered_or_skipped":len(w["answers"]),"question_count":len(wp["items"])})
        if w["status"]=="active":
            pe=w["current"];require(pe is not None,"Active window without current item")
            i=item_for(bank,pe["family_id"],d);out.update(phase="question",day=d,question={"id":pe["presentation_id"],"prompt":i["prompt"],"options":[{"id":x["id"],"text":i["options"][x["index"]]} for x in pe["option_map"]]})
    if all(w["status"] in TERMINAL for w in windows.values()):out["phase"]="complete"
    return out
def report(plan,bank,events,windows):
    rows=[];metrics=[]
    for r in plan["rules"]:
        row={**copy.deepcopy(r),"recalls":[]};earlier_presented=0;earlier_answered=0
        for d,w in windows.items():
            planned=next(i for i in w["plan"]["items"] if i["family_id"]==r["family_id"])
            pe=next((e for e in w["presentations"] if e["item_id"]==planned["item_id"]),None);a=w["answers"].get(planned["item_id"])
            if a:status=a["result"];reason=None
            elif pe:status="presented_unanswered";reason=w["status"]
            else:status="not_presented";reason=w["status"]
            anchored=r["anchor"]["result"]=="correct"
            if status in ("correct","incorrect"):
                relation=("correct_at_both_observations" if status=="correct" else "earlier_correct_later_incorrect") if anchored else "no_prior_correct_anchor"
            else:relation="not_observed"
            rec={"evidence_id":"RETEVI-"+digest([REV,plan["plan_sha256"],planned["item_id"],pe["sha"] if pe else None])[:24],"day":d,"item_id":planned["item_id"],"item_sha256":planned["item_sha256"],"status":status,"reason":reason,"prior_correct_anchor":anchored,"relation_to_baseline":relation,"presented_event":evref(pe) if pe else None,"answer_event":evref(a) if a else None,"presented_at":pe["at"] if pe else None,"answered_at":a["at"] if a else None,"actual_elapsed_days":round((a["at"]-plan["baseline_completed_at"])/DAY,6) if a else None,"prior_recall_presentations":earlier_presented,"prior_recall_answers":earlier_answered,"feedback_provided":False}
            row["recalls"].append(rec);earlier_presented+=int(pe is not None);earlier_answered+=int(status in ("correct","incorrect"))
        rows.append(row)
    for d,w in windows.items():
        es=[r["recalls"][DAYS.index(d)] for r in rows]
        answered=[e for e in es if e["status"] in ("correct","incorrect")];paired=[e for e in answered if e["prior_correct_anchor"]];unpaired=[e for e in answered if not e["prior_correct_anchor"]]
        metrics.append({"day":d,"window_status":w["status"],"due_at":w["plan"]["due_at"],"expires_at":w["plan"]["expires_at"],"opened_at":w["opened_at"],"closed_at":w["closed_at"],"planned":len(es),"presented":sum(e["presented_event"] is not None for e in es),"answered":len(answered),"skipped":sum(e["status"]=="skipped" for e in es),"presented_unanswered":sum(e["status"]=="presented_unanswered" for e in es),"not_presented":sum(e["status"]=="not_presented" for e in es),"prior_correct_anchor_rules":sum(e["prior_correct_anchor"] for e in es),"paired":{"correct":sum(e["status"]=="correct" for e in paired),"incorrect":sum(e["status"]=="incorrect" for e in paired),"answered":len(paired)},"without_prior_correct_anchor":{"correct":sum(e["status"]=="correct" for e in unpaired),"incorrect":sum(e["status"]=="incorrect" for e in unpaired),"answered":len(unpaired)}})
    p={"schema":REPORT_SCHEMA,"engine":REV,"scope":SCOPE,"episode_id":plan["episode_id"],"plan_sha256":plan["plan_sha256"],"baseline_profile_sha256":plan["baseline_profile_sha256"],"baseline_completed_at":plan["baseline_completed_at"],"anchor_release_sha256":plan["anchor_release_sha256"],"source_sha256":plan["source_sha256"],"retention_bank_sha256":bank["sha256"],"last_event_at":events[-1]["at"],"trace_head_sha256":events[-1]["sha"],"event_count":len(events),"status":"complete" if all(w["status"] in TERMINAL for w in windows.values()) else "in_progress","windows":metrics,"rules":rows,"limitations":["Paired observations compare a prior last observed correct item with a later distinct authored item. Not proof of memory, mastery, forgetting or causal learning.","No feedback during follow-ups; prior retrieval practice and outside study/exposure are not controlled.","Nominal day and actual elapsed time are recorded. One item per rule per window; no calibrated item equivalence or retention-rate estimate.","Skipped, timed-out, not presented and missed windows are not incorrect.","No prior correct anchor: a later answer is new evidence, not retention of demonstrated knowledge.","Synthetic local practice only; no person rankings, traits, hire decision or automatic training."]}
    p["report_sha256"]=digest(p);return p
class RetentionStore(Store):
    def __init__(self,path,clock=time.time):
        super().__init__(path,clock)
        self.db.executescript("""CREATE TABLE IF NOT EXISTS retention_banks(sha TEXT PRIMARY KEY,anchor_sha TEXT NOT NULL REFERENCES releases(sha),payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS retention_episodes(id TEXT PRIMARY KEY,baseline_sid TEXT UNIQUE NOT NULL REFERENCES sessions(id),bank_sha TEXT NOT NULL REFERENCES retention_banks(sha),token_hash TEXT UNIQUE NOT NULL,plan TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS retention_events(episode_id TEXT NOT NULL REFERENCES retention_episodes(id),seq INTEGER NOT NULL,payload TEXT NOT NULL,prev_sha TEXT NOT NULL,sha TEXT NOT NULL,PRIMARY KEY(episode_id,seq));
        CREATE TABLE IF NOT EXISTS retention_requests(episode_id TEXT NOT NULL REFERENCES retention_episodes(id),request_id TEXT NOT NULL,payload_sha TEXT NOT NULL,PRIMARY KEY(episode_id,request_id));
        CREATE TABLE IF NOT EXISTS retention_reports(report_sha TEXT PRIMARY KEY,episode_id TEXT NOT NULL REFERENCES retention_episodes(id),trace_head_sha TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_retention_report_episode ON retention_reports(episode_id);""")
    def register_bank(self,anchor,bank):
        check_bank(bank,anchor);self.register(anchor)
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO retention_banks VALUES(?,?,?)",(bank["sha256"],anchor["sha256"],enc(bank)))
            require(self.db.execute("SELECT payload FROM retention_banks WHERE sha=?",(bank["sha256"],)).fetchone()[0]==enc(bank),"Bank collision")
    def _bank(self,sha):
        r=self.db.execute("SELECT * FROM retention_banks WHERE sha=?",(sha,)).fetchone();require(r is not None,"Unknown retention bank")
        a=self._pack(r["anchor_sha"]);b=json.loads(r["payload"]);check_bank(b,a);return a,b
    def _baseline(self,sid,anchor):
        r=self.db.execute("SELECT * FROM sessions WHERE id=?",(sid,)).fetchone();require(r is not None and r["release_sha"]==anchor["sha256"],"Incompatible baseline session")
        st=json.loads(r["state"]);tr=self.trace(sid);p=derive_profile(anchor,sid,tr,seed=st["seed"],expected_observations=obs(st,anchor,sid),expected_state=st)
        require(tr[-1]["type"]=="completed","Baseline must have terminated")
        # A practice path with no real answers cannot establish a baseline.
        require(p["coverage"]["answered"]>0,"Baseline has no answered items")
        return p,tr[-1]["at"]
    def _events(self,eid):
        rows=self.db.execute("SELECT * FROM retention_events WHERE episode_id=? ORDER BY seq",(eid,)).fetchall();out=[];prev="0"*64
        for n,r in enumerate(rows,1):
            e=json.loads(r["payload"]);require(r["seq"]==n and r["prev_sha"]==prev and r["sha"]==digest([eid,n,prev,e]),"Retention stored event corruption");prev=r["sha"];out.append({"seq":n,"sha":prev,**e})
        return out
    def _append(self,eid,events,e):
        n=len(events)+1;prev=events[-1]["sha"] if events else "0"*64;sha=digest([eid,n,prev,e])
        self.db.execute("INSERT INTO retention_events VALUES(?,?,?,?,?)",(eid,n,enc(e),prev,sha));events.append({"seq":n,"sha":sha,**e})
    def _episode(self,token=None,eid=None):
        if token is not None:
            if not isinstance(token,str) or not 1<=len(token)<=200:raise PermissionError("Invalid recall token")
            r=self.db.execute("SELECT * FROM retention_episodes WHERE token_hash=?",(hash_token(token),)).fetchone()
            if not r:raise PermissionError("Invalid recall token")
        else:
            r=self.db.execute("SELECT * FROM retention_episodes WHERE id=?",(eid,)).fetchone();require(r is not None,"Unknown episode")
        a,b=self._bank(r["bank_sha"]);p,t=self._baseline(r["baseline_sid"],a);plan=json.loads(r["plan"]);verify_plan(plan,a,b,p,t)
        require(plan["episode_id"]==r["id"],"Episode record mismatch")
        snap=self.db.execute("SELECT payload FROM profile_snapshots WHERE profile_sha=?",(p["profile_sha256"],)).fetchone()
        require(snap is not None and snap[0]==enc(p),"Baseline profile snapshot integrity conflict")
        events=self._events(r["id"]);w,last=replay(plan,b,events)
        require(all(x["status"]!="active" or x["current"] is not None for x in w.values()),"Incomplete stored recall transaction")
        return plan,b,events,w,last
    def _refresh(self,plan,bank,events,w,last,now):
        require(number(now) and now>=last,"Clock regressed; cannot authorize a recall")
        for d,x in w.items():
            if now>=x["plan"]["expires_at"] and x["status"] in ("scheduled","active"):
                reason="missed_window" if x["status"]=="scheduled" else "expired"
                self._append(plan["episode_id"],events,{"type":"window_closed","day":d,"reason":reason,"at":now})
        return replay(plan,bank,events)[0]
    def _present(self,plan,bank,events,w,d,now):
        p=w[d]["plan"]["items"][len(w[d]["presentations"])];i=item_for(bank,p["family_id"],d);order=list(range(4));random.Random(digest([plan["seed"],d,i["item_id"]])).shuffle(order)
        self._append(plan["episode_id"],events,{"type":"presented","day":d,"at":now,**p,"presentation_id":new_id("rpres_"),"option_map":[{"id":new_id("ropt_"),"index":idx} for idx in order]})
    def enroll(self,baseline_sid,bank_sha,seed=None):
        with self.lock:
            self.tx()
            try:
                a,b=self._bank(bank_sha);p,t=self._baseline(baseline_sid,a);now=self.clock()
                require(number(now) and now>=t,"Clock before baseline completion")
                require(self.db.execute("SELECT 1 FROM retention_episodes WHERE baseline_sid=?",(baseline_sid,)).fetchone() is None,"Baseline already enrolled; keep original token")
                sha=p["profile_sha256"];content=enc(p)
                self.db.execute("INSERT OR IGNORE INTO profile_snapshots VALUES(?,?,?,?,?,?)",(sha,baseline_sid,p["engine"],p["release_sha256"],p["integrity"]["trace_head_sha256"],content))
                require(self.db.execute("SELECT payload FROM profile_snapshots WHERE profile_sha=?",(sha,)).fetchone()[0]==content,"Baseline profile snapshot integrity conflict")
                eid=new_id("episode_");token=secrets.token_urlsafe(32);seed=secrets.randbits(64) if seed is None else seed
                require(type(seed) is int and 0<=seed<2**64,"Invalid seed");plan=make_plan(a,b,p,t,eid,seed)
                self.db.execute("INSERT INTO retention_episodes VALUES(?,?,?,?,?)",(eid,baseline_sid,bank_sha,hash_token(token),enc(plan)))
                events=[];self._append(eid,events,{"type":"episode_created","at":now,"plan_sha256":plan["plan_sha256"]});w,last=replay(plan,b,events);w=self._refresh(plan,b,events,w,last,now)
                self.db.execute("COMMIT");return {"episode_id":eid,"token":token,"view":project(plan,b,w,now,len(events))}
            except Exception:self.db.execute("ROLLBACK");raise
    def retention_view(self,token):
        with self.lock:
            self.tx()
            try:
                plan,b,events,w,last=self._episode(token=token);now=self.clock();w=self._refresh(plan,b,events,w,last,now)
                p=project(plan,b,w,now,len(events));self.db.execute("COMMIT");return p
            except Exception:self.db.execute("ROLLBACK");raise
    def retention_act(self,token,version,request_id,action,body):
        require(type(version) is int and isinstance(request_id,str) and 8<=len(request_id)<=100 and isinstance(body,dict),"Malformed recall request")
        sig=digest([version,action,body])
        with self.lock:
            self.tx()
            try:
                plan,b,events,w,last=self._episode(token=token);eid=plan["episode_id"];now=self.clock();w=self._refresh(plan,b,events,w,last,now)
                old=self.db.execute("SELECT payload_sha FROM retention_requests WHERE episode_id=? AND request_id=?",(eid,request_id)).fetchone()
                if old:
                    require(hmac.compare_digest(old["payload_sha"],sig),"Retention idempotency conflict");p=project(plan,b,w,now,len(events));self.db.execute("COMMIT");return p
                require(version==len(events),"Stale recall version: refresh")
                d=body.get("day");require(type(d) is int and d in w,"Invalid recall day")
                x=w[d];within=x["plan"]["due_at"]<=now<x["plan"]["expires_at"]
                require(within,"Recall not available in this window")
                if action=="open":
                    require(set(body)=={"day"} and x["status"]=="scheduled" and not any(y["status"]=="active" for y in w.values()),"Recall already opened or closed")
                    self._append(eid,events,{"type":"window_opened","day":d,"at":now})
                    w,_=replay(plan,b,events);self._present(plan,b,events,w,d,now)
                elif action in ("answer","skip"):
                    pe=x["current"];require(x["status"]=="active" and pe and body.get("presentation_id")==pe["presentation_id"],"Recall item no longer current")
                    if action=="skip":
                        require(set(body)=={"day","presentation_id"},"Skip cannot carry a choice");choice=None;result="skipped"
                    else:
                        require(set(body)=={"day","presentation_id","choice_id"},"Missing choice")
                        choice=body["choice_id"];mapping={o["id"]:o["index"] for o in pe["option_map"]};require(choice in mapping,"Invalid recall choice")
                        result="correct" if mapping[choice]==item_for(b,pe["family_id"],d)["correct_index"] else "incorrect"
                    self._append(eid,events,{"type":"answered","day":d,"at":now,"presentation_id":pe["presentation_id"],"item_id":pe["item_id"],"choice_id":choice,"result":result})
                    w,_=replay(plan,b,events)
                    if len(w[d]["answers"])==len(x["plan"]["items"]):self._append(eid,events,{"type":"window_closed","day":d,"reason":"completed","at":now})
                    else:self._present(plan,b,events,w,d,now)
                elif action=="finish":
                    require(set(body)=={"day"} and x["status"]=="active","Cannot finish inactive recall")
                    self._append(eid,events,{"type":"window_closed","day":d,"reason":"participant_stopped","at":now})
                else:raise ValueError("Unknown recall action")
                w,_=replay(plan,b,events);self.db.execute("INSERT INTO retention_requests VALUES(?,?,?)",(eid,request_id,sig));p=project(plan,b,w,now,len(events));self.db.execute("COMMIT");return p
            except Exception:self.db.execute("ROLLBACK");raise
    def retention_report(self,eid):
        with self.lock:
            self.tx()
            try:
                p,b,events,w,last=self._episode(eid=eid);now=self.clock();w=self._refresh(p,b,events,w,last,now);r=report(p,b,events,w)
                sha=r["report_sha256"];data=enc(r);self.db.execute("INSERT OR IGNORE INTO retention_reports VALUES(?,?,?,?)",(sha,eid,r["trace_head_sha256"],data))
                require(self.db.execute("SELECT payload FROM retention_reports WHERE report_sha=?",(sha,)).fetchone()[0]==data,"Retention report snapshot conflict")
                self.db.execute("COMMIT");return r
            except Exception:self.db.execute("ROLLBACK");raise
    def retention_trace(self,eid):
        with self.lock:
            self.tx()
            try:
                p,b,events,w,last=self._episode(eid=eid);now=self.clock();self._refresh(p,b,events,w,last,now);self.db.execute("COMMIT");return {"plan":p,"events":events}
            except Exception:self.db.execute("ROLLBACK");raise
