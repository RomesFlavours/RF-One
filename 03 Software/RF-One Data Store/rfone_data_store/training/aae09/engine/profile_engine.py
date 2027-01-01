"""AAE Evidence Engine 0.6. Rebuild observations from a pinned release and event trail.
Scope: synthetic local practice only. No ranking, personal traits, or decisions about people.
"""
from __future__ import annotations
import json, math, re, random, copy
from .studio import digest
from .runtime import check_release, family_by_id, initial, choose, gap, pending_for, obs, SLOTS
REV="profile-0.6.0"; SCHEMA="rfone.aae.profile.v1"; HANDOFF="rfone.aae.evidence.v1"
LIMITATIONS=[
    "Only task-specific responses in this short practice session; no latent competence, IQ, personality, or hiring outcome.",
    "One item per stage and conditional exposure: counts are descriptive, not comparable scores, proficiency thresholds or calibrated probabilities.",
    "Feedback acknowledgement is not proof of reading. Response after feedback does not establish causation; short spacing is not long-term retention.",
    "Transfer means a different authored scenario, not validated generalization to real job performance.",
    "Skip, interruption, insufficient spacing and budget limits are not incorrect responses.",
    "Wall-clock elapsed is diagnostic only and is not used for evidence patterns, ratings or decisions.",
    "Local synthetic practice only; company sign-off, accessibility, human review, validity and production controls are prerequisites to any real-person use."
]
def require(ok,msg):
    if not ok:raise ValueError(msg)
def is_time(x):return type(x) in (int,float) and math.isfinite(x)
def ident(s,p):return isinstance(s,str) and re.fullmatch(p+r"[0-9a-f]{32}",s) is not None
def event_payload(e):return {k:v for k,v in e.items() if k not in ("seq","sha")}
def evref(e):return {"seq":e["seq"],"sha256":e["sha"]}
def raw_item(pack,fid,slot):return next(i for i in family_by_id(pack)[fid]["items"] if i["slot"]==slot)
def end_omissions(st,reason):return [{"family_id":f,"slot":k,"reason":reason} for f in st["order"] if (k:=pending_for(st,f))]
def replay(pack,sid,trace,seed=None,expected_observations=None,expected_state=None):
    check_release(pack)
    require(ident(sid,"sess_"),"Invalid session identifier")
    require(isinstance(trace,list) and 2<=len(trace)<=150,"Missing or oversized event trail")
    prev="0"*64
    for i,e in enumerate(trace,1):
        require(isinstance(e,dict) and type(e.get("seq")) is int and e["seq"]==i and isinstance(e.get("sha"),str) and e["sha"]==digest([sid,i,prev,event_payload(e)]),"Event hash/sequence mismatch")
        require(is_time(e.get("at")),"Invalid event timestamp")
        prev=e["sha"]
    c=trace[0];require(c.get("type")=="session_created" and c.get("release_sha")==pack["sha256"],"Session creation release mismatch")
    schema=c.get("trace_schema","aae.runtime.trace.v1")
    require(schema in ("aae.runtime.trace.v1","aae.runtime.trace.v2"),"Unknown trace schema")
    modern=schema.endswith("v2")
    require(set(event_payload(c))==({"type","release_sha","budget","at","trace_schema","seed"} if modern else {"type","release_sha","budget","at"}),"Invalid creation event")
    if modern:
        require(type(c["seed"]) is int and 0<=c["seed"]<2**64,"Invalid seed")
        require(seed is None or seed==c["seed"],"Seed mismatch")
        seed=c["seed"]
    require(type(seed) is int and 0<=seed<2**64,"Legacy trace requires trusted external seed")
    st=initial(pack,seed,c["budget"]);current=None;pending_feedback=None;last_wrong=None
    records={};presented_ids=set();option_ids=set();feedback_ids=set();choice_ids=set();phase="ready";terminal=None;feedback_events=[]
    for e in trace[1:]:
        require(terminal is None,"Events after completion")
        kind=e.get("type")
        if kind=="presented":
            require(phase=="ready","Presentation out of sequence")
            pick,reason=choose(st)
            require(pick is not None and pick==(e.get("family_id"),e.get("slot")),"Presentation contradicts scheduler")
            fid,slot=pick;item=raw_item(pack,fid,slot);itemid=e.get("item_id")
            require(ident(itemid,"item_") and itemid not in presented_ids and (fid,slot) not in records,"Duplicate or invalid presentation")
            require(e.get("gap_families")==gap(st,fid),"Intervening family mismatch")
            if slot!="B0":require(len(e["gap_families"])>=2,"Spacing violated")
            expectkeys={"type","item_id","family_id","slot","gap_families","at"}
            has_map="option_map" in e or "item_content_sha256" in e
            # Upgrade compatibility: old sessions may accumulate mapped presentations
            # after server upgrade. All new trace-v2 sessions must carry the map.
            if modern or has_map:
                require(set(event_payload(e))==expectkeys|{"item_content_sha256","option_map"} and e["item_content_sha256"]==digest(item),"Item content digest mismatch")
                m=e["option_map"]
                require(isinstance(m,list) and len(m)==len(item["options"]) and all(isinstance(x,dict) and set(x)=={"id","index"} and ident(x["id"],"opt_") and type(x["index"]) is int for x in m),"Invalid option map")
                require({x["index"] for x in m}==set(range(len(item["options"]))) and len({x["id"] for x in m})==len(m) and not ({x["id"] for x in m}&option_ids),"Option map duplicated")
                mapping={x["id"]:x["index"] for x in m};option_ids.update(mapping)
                ordered=list(range(len(item["options"])));random.Random(digest([seed,fid,slot])).shuffle(ordered)
                require([x["index"] for x in m]==ordered,"Presentation order mismatch")
            else:
                require(set(event_payload(e))==expectkeys,"Invalid legacy presentation")
                mapping=None
            presented_ids.add(itemid);st["presented"]+=1;phase="question"
            current={"event":e,"raw":item,"mapping":mapping};records[(fid,slot)]={"presented":e,"answer":None,"feedback_presented":None,"feedback_ack":None,"option_mapping_verified":mapping is not None}
        elif kind=="answer":
            require(phase=="question" and current is not None,"Answer without a current question")
            pe=current["event"];raw=current["raw"];fid=pe["family_id"];slot=pe["slot"];rec=records[(fid,slot)]
            keys={"type","item_id","family_id","slot","result","choice_id","chosen_text","answer_index","gap_families","prior_lessons","elapsed_wall_seconds","at"}
            require(set(event_payload(e))==keys and (e["item_id"],e["family_id"],e["slot"])==(pe["item_id"],fid,slot),"Answer item mismatch")
            require(type(e["answer_index"]) is int and e["answer_index"]==len(st["answers"]) and e["gap_families"]==gap(st,fid),"Answer order or spacing mismatch")
            require(type(e["prior_lessons"]) is int and e["prior_lessons"]==sum(x["family_id"]==fid for x in st["lessons"]),"Prior feedback count mismatch")
            if e["result"]=="skipped":
                require(e["choice_id"] is None and e["chosen_text"] is None,"Skip carries a choice")
            else:
                require(ident(e["choice_id"],"opt_") and e["choice_id"] not in choice_ids and e["chosen_text"] in raw["options"],"Choice not in pinned item")
                choice_ids.add(e["choice_id"]); require(e["result"]==("correct" if e["chosen_text"]==raw["options"][raw["correct_index"]] else "incorrect"),"Result contradicts pinned answer key")
                if current["mapping"] is not None:
                    require(current["mapping"].get(e["choice_id"])==raw["options"].index(e["chosen_text"]),"Choice ID/text mismatch")
            require(is_time(e["elapsed_wall_seconds"]) and e["elapsed_wall_seconds"]==round(max(0,e["at"]-pe["at"]),3),"Elapsed wall time mismatch")
            ans={k:v for k,v in event_payload(e).items() if k!="type"};st["answers"].append(ans);rec["answer"]=e
            current=None
            if e["result"]=="incorrect":last_wrong=(fid,slot,e);phase="await_feedback"
            else:phase="ready"
        elif kind=="feedback_presented":
            require(phase=="await_feedback" and last_wrong is not None,"Unexpected feedback")
            fid,slot,wrong=last_wrong;fbid=e.get("feedback_id");require((e.get("family_id"),e.get("after_slot"))==(fid,slot) and ident(fbid,"lesson_") and fbid not in feedback_ids and e["at"]==wrong["at"],"Feedback not linked to error")
            keys={"type","feedback_id","family_id","after_slot","at"}
            raw=raw_item(pack,fid,slot);expected=digest([raw["options"][raw["correct_index"]],family_by_id(pack)[fid]["lesson"]])
            if modern or "feedback_sha256" in e:require(set(event_payload(e))==keys|{"feedback_sha256"} and e["feedback_sha256"]==expected,"Feedback text digest mismatch")
            else:require(set(event_payload(e))==keys,"Invalid legacy feedback")
            rec=records[(fid,slot)];rec["feedback_presented"]=e;feedback_ids.add(fbid);pending_feedback=e;feedback_events.append(e);phase="feedback"
        elif kind=="feedback_acknowledged":
            require(phase=="feedback" and pending_feedback is not None,"Feedback acknowledgement without presentation")
            f=pending_feedback;keys={"type","feedback_id","family_id","after_slot","acknowledged_at","elapsed_wall_seconds","at"}
            require(set(event_payload(e))==keys and all(e[k]==f[k] for k in ("feedback_id","family_id","after_slot")) and e["acknowledged_at"]==e["at"],"Acknowledgement does not match feedback")
            require(is_time(e["elapsed_wall_seconds"]) and e["elapsed_wall_seconds"]==round(max(0,e["at"]-f["at"]),3),"Feedback elapsed mismatch")
            lesson={k:v for k,v in event_payload(e).items() if k not in ("type","at")};st["lessons"].append(lesson)
            records[(f["family_id"],f["after_slot"])]["feedback_ack"]=e;pending_feedback=None;last_wrong=None;phase="ready"
        elif kind=="completed":
            reason=e.get("reason")
            if reason=="participant_stopped":
                require(phase in ("question","feedback") and set(event_payload(e))=={"type","reason","at"},"Invalid early completion")
            else:
                require(phase=="ready","Automatic completion out of sequence")
                pick,why=choose(st);require(pick is None and reason==why and set(event_payload(e))=={"type","reason","presented","omitted","at"} and e["presented"]==st["presented"] and e["omitted"]==end_omissions(st,reason),"Completion contradicts scheduler")
            st["phase"]="complete";st["completed_reason"]=reason;st["omitted"]=end_omissions(st,reason);terminal=e
        else:raise ValueError("Unrecognized event type")
    require(terminal is not None,"Profile requires a completed or voluntarily stopped session")
    require(st["presented"]<=st["budget"],"Question budget exceeded")
    rebuilt=obs(st,pack,sid)
    if expected_observations is not None:require(rebuilt==expected_observations,"Stored observation summary does not agree with replay")
    if expected_state is not None:require(st==expected_state,"Stored runtime state does not agree with replay")
    return st,records,{"trace_schema":schema,"event_count":len(trace),"trace_head_sha256":trace[-1]["sha"],"release_verified":True,"replay_verified":True,"summary_reconciled":expected_observations is not None,"state_reconciled":expected_state is not None,
                       "mapped_presentations":sum(r["option_mapping_verified"] for r in records.values()),"presentations":len(records),"legacy_mapping_limit":any(not r["option_mapping_verified"] for r in records.values())}
def evidence_id(sid,release,fid,slot,rec):
    return "EVI-"+digest([REV,sid,release,fid,slot,rec["presented"]["sha"] if rec else None])[:24]
def interpret(row):
    e={x["slot"]:x for x in row["evidence"]};b,r,t,x=[e[k]["status"] for k in SLOTS]
    answered={"correct","incorrect"}
    if b not in answered:return "baseline_not_answered"
    if b=="correct":
        if t=="correct":return "initial_and_uncoached_transfer_correct"
        if t=="incorrect":return "initial_correct_transfer_incorrect"
        return "initial_correct_transfer_not_answered"
    if r=="correct":
        if t=="correct":return "initial_incorrect_reformulation_and_transfer_correct"
        if t=="incorrect":return "initial_incorrect_reformulation_correct_transfer_incorrect"
        return "initial_incorrect_reformulation_correct_transfer_not_answered"
    if r=="incorrect":
        if t=="correct":return "initial_and_reformulation_incorrect_later_transfer_correct"
        if t=="incorrect":return "initial_reformulation_transfer_incorrect"
        return "initial_and_reformulation_incorrect_transfer_not_answered"
    if t in answered:return "initial_incorrect_reformulation_not_answered_transfer_"+t
    return "initial_incorrect_followup_not_answered"
def derive_profile(pack,sid,trace,seed=None,expected_observations=None,expected_state=None):
    st,records,integrity=replay(pack,sid,trace,seed,expected_observations,expected_state)
    families=[]
    for fid in st["order"]:
        f=family_by_id(pack)[fid];row={"family_id":fid,"unit_id":f["unit_id"],"rule_title":f["title"],"source_refs":copy.deepcopy(f["source_refs"]),"evidence":[]}
        for slot in SLOTS:
            rec=records.get((fid,slot));a=rec["answer"] if rec else None;pe=rec["presented"] if rec else None;eid=evidence_id(sid,pack["sha256"],fid,slot,rec)
            if a:
                status=a["result"];reason=None
            elif pe:
                status="presented_unanswered";reason="participant_stopped"
            else:
                status="not_presented"
                prev={k:records.get((fid,k),{}).get("answer") for k in SLOTS}
                b0=prev["B0"];rr=prev["R"];tt=prev["T"]
                if slot=="B0":reason=next((x["reason"] for x in st["omitted"] if x["family_id"]==fid and x["slot"]==slot),"baseline_not_reached")
                elif not b0:reason="baseline_not_answered"
                elif b0["result"]=="skipped":reason="baseline_skipped"
                elif slot=="R" and b0["result"]=="correct":reason="not_required_baseline_correct"
                elif slot=="T" and b0["result"]=="incorrect" and not rr:reason="reformulation_not_reached"
                elif slot=="X" and not tt:reason="application_not_reached"
                elif slot=="X" and tt["result"]!="incorrect" and (not rr or rr["result"]!="incorrect"):reason="not_triggered"
                else:reason=next((x["reason"] for x in st["omitted"] if x["family_id"]==fid and x["slot"]==slot),"not_presented")
            prior=[evref(r["feedback_ack"]) for r in records.values() if r["feedback_ack"] and r["feedback_ack"]["family_id"]==fid and pe and r["feedback_ack"]["seq"]<pe["seq"]]
            row["evidence"].append({"evidence_id":eid,"slot":slot,"status":status,"reason":reason,"item_id":pe["item_id"] if pe else None,"item_content_sha256":digest(raw_item(pack,fid,slot)),
              "presented_event":evref(pe) if pe else None,"answer_event":evref(a) if a else None,"feedback_presented_event":evref(rec["feedback_presented"]) if rec and rec["feedback_presented"] else None,
              "feedback_ack_event":evref(rec["feedback_ack"]) if rec and rec["feedback_ack"] else None,
              "prior_feedback_ack_events":prior,"distinct_intervening_rules":len(pe["gap_families"]) if pe else None,
              "option_mapping_verified":rec["option_mapping_verified"] if rec else None})
        row["observed_pattern"]=interpret(row)
        valid=[e for e in row["evidence"] if e["status"] in ("correct","incorrect")]
        # No labels of personal ability; counts describe how many observable responses support a task-level pattern.
        row["coverage"]={"answered":len(valid),"presented":sum(e["presented_event"] is not None for e in row["evidence"]),"skipped":sum(e["status"]=="skipped" for e in row["evidence"]),"presented_unanswered":sum(e["status"]=="presented_unanswered" for e in row["evidence"]),"possible_slots":4,"is_conditional":True}
        b,r,t,x=row["evidence"];pairs=[]
        for name,p,q in (("uncoached_application",b,t),("post_feedback_application",r,t)):
            if p["status"] in ("correct","incorrect") and q["status"] in ("correct","incorrect"):
                same_exposure=p["prior_feedback_ack_events"]==q["prior_feedback_ack_events"]
                qualifies=(not p["prior_feedback_ack_events"] and not q["prior_feedback_ack_events"]) if name=="uncoached_application" else bool(p["prior_feedback_ack_events"]) and same_exposure
                if qualifies:pairs.append({"context":name,"first":p["status"],"second":q["status"],"evidence_ids":[p["evidence_id"],q["evidence_id"]],"same_feedback_exposure":True})
        row["paired_observations"]=pairs
        families.append(row)
    all_e=[e for f in families for e in f["evidence"]]
    def metric(slot,pred=lambda e:True):
        found=[e for e in all_e if e["slot"]==slot and pred(e) and e["presented_event"]]
        answered=[e for e in found if e["status"] in ("correct","incorrect")]
        return {"correct":sum(e["status"]=="correct" for e in answered),"incorrect":sum(e["status"]=="incorrect" for e in answered),"answered":len(answered),
          "skipped":sum(e["status"]=="skipped" for e in found),"presented_unanswered":sum(e["status"]=="presented_unanswered" for e in found),"presented":len(found),
          "evidence_ids":[e["evidence_id"] for e in found],"interpretation":"descriptive counts; conditional, not a score"}
    dims={"initial_knowledge":metric("B0"),"reformulation_after_feedback":metric("R",lambda e:bool(e["prior_feedback_ack_events"])),"application_no_feedback":metric("T",lambda e:not e["prior_feedback_ack_events"]),
          "application_after_feedback":metric("T",lambda e:bool(e["prior_feedback_ack_events"])),"conditional_extension":metric("X")}
    pairs=[{"family_id":f["family_id"],**p} for f in families for p in f["paired_observations"]]
    review=[]
    for f in families:
        e=f["evidence"];valid=[x for x in e if x["status"] in ("correct","incorrect")]
        # These are UNASSIGNED content-review notes, not candidate judgments or decisions.
        if not valid:kind="no_answered_item_for_rule"
        elif valid[-1]["status"]=="incorrect":kind="last_observed_response_incorrect_review_rule"
        elif e[2]["status"] not in ("correct","incorrect"):kind="application_not_observed_review_coverage"
        else:continue
        review.append({"family_id":f["family_id"],"unit_id":f["unit_id"],"reason":kind,"evidence_ids":[x["evidence_id"] for x in e],"action":"human_review_only_no_auto_assignment"})
    p={"schema":SCHEMA,"engine":REV,"scope":"local_synthetic_practice_only","session_id":sid,"release_sha256":pack["sha256"],"source_sha256":pack["source"]["sha256"],"role":pack["role"],"language":pack["language"],"completion_reason":st["completed_reason"],
       "integrity":integrity,"coverage":{"rules_in_release":len(families),"rules_with_answered_baseline":dims["initial_knowledge"]["answered"],"presented":st["presented"],"answered":sum(e["status"] in ("correct","incorrect") for e in all_e),"skipped":sum(e["status"]=="skipped" for e in all_e),"presented_unanswered":sum(e["status"]=="presented_unanswered" for e in all_e),"not_presented":sum(e["status"]=="not_presented" for e in all_e),"question_budget":st["budget"],"feedback_acknowledged":len(st["lessons"])},
       "dimensions":dims,"paired_observations":pairs,"rules":families,"training_content_review":review,"limitations":LIMITATIONS}
    p["profile_sha256"]=digest(p);return p
def verify_profile(p):
    require(isinstance(p,dict) and p.get("schema")==SCHEMA and p.get("engine")==REV and p.get("scope")=="local_synthetic_practice_only","Invalid profile")
    require(p.get("profile_sha256")==digest({k:v for k,v in p.items() if k!="profile_sha256"}),"Profile digest mismatch")
    return True
def export_handoff(p,target):
    verify_profile(p);require(target in ("selection","training"),"Invalid handoff target")
    # Restricted synthetic practice envelope. No hire, rank, assignment, or real RF-One write.
    if target=="selection":
        entries=[{"unit_id":f["unit_id"],"family_id":f["family_id"],"source_refs":f["source_refs"],"observation":e,"uncertainty":"specific authored item, conditional exposure; not validated","epistemic_status":"observation"} for f in p["rules"] for e in f["evidence"] if e["status"] in ("correct","incorrect","skipped","presented_unanswered")]
    else:
        entries=copy.deepcopy(p["training_content_review"])
    payload={"schema":HANDOFF,"engine":REV,"scope":"local_synthetic_practice_only","target":target,"profile_sha256":p["profile_sha256"],"release_sha256":p["release_sha256"],"source_sha256":p["source_sha256"],"session_id":p["session_id"],"idempotency_key":"aae:"+target+":"+p["profile_sha256"],"entries":entries,
      "guardrails":{"human_review_required":True,"automatic_assignment":False,"automatic_hiring_decision":False,"lab_only":True}}
    payload["payload_sha256"]=digest(payload);return payload
