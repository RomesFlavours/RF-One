"""Human-readable observations from the existing replay-verified AAE profile."""
from statistics import median
import json
from rfone_data_store.training.aae09.engine import runtime

DIMENSIONS = (
    ("initial_knowledge", "Initial response before same-rule feedback", "The rule was not shown in the initial question. Prior exposure, external help and question difficulty are not controlled."),
    ("reformulation_after_feedback", "Reformulation after feedback", "Only observed follow-up responses after a corrected initial answer."),
    ("application_no_feedback", "Application in a changed scenario — no acknowledged feedback", "A changed version of the same practice instruction without acknowledged feedback."),
    ("application_after_feedback", "Application in a changed scenario — after acknowledged feedback", "A changed version of the same instruction after acknowledged feedback; not proof of cause."),
    ("conditional_extension", "Additional practice", "Shown only when the adaptive path calls for it."),
)
SLOT_LABELS = {"B0":"Initial response", "R":"Reformulation", "T":"New scenario", "X":"Additional practice"}
STATUS_LABELS = {"correct":"Correct", "incorrect":"Incorrect", "skipped":"Skipped",
                 "presented_unanswered":"Unanswered", "not_presented":"Not presented"}
LIMITS = (
    "Observed responses, not a psychological profile or an assessment of personality, intelligence or job fit.",
    "Conditional paths have different denominators; do not rank participants or interpret missing evidence as failure.",
    "Time is elapsed wall-clock time, including interruptions and reading; no speed score. The practice is untimed.",
    "Spacing across other exercises is short-term application, not evidence of retention over days. Delayed recall is not enabled in this preview.",
    "The scenarios are hypothetical but grounded in company training materials. Neither the exercise nor these observations is validated for employment decisions.",
)

def build_report(store, sid, pack):
    # The native profile() verifies the pinned release, trace and stored state.
    p=store.profile(sid)
    if p["release_sha256"]!=pack["sha256"]:raise ValueError("Release mismatch")
    trace=store.trace(sid)
    answer_by_seq={e["seq"]:e for e in trace if e["type"]=="answer"}
    dimensions=[]
    for key,label,context in DIMENSIONS:
        d=p["dimensions"][key]
        if not d["answered"]:
            narrative="No answered exercise in this condition."
        elif d["incorrect"]==0:
            narrative=f"Correct on all {d['answered']} answered exercises in this condition."
        elif d["correct"]==0:
            narrative=f"No correct response among {d['answered']} answered exercises in this condition."
        else:
            narrative=f"Mixed responses: {d['correct']} correct and {d['incorrect']} incorrect."
        dimensions.append({"key":key,"label":label,"context":context,"narrative":narrative,
                           **{k:d[k] for k in ("correct","incorrect","answered","skipped","presented","presented_unanswered")}})
    # Observe an initial error followed by a correct/incorrect reformulation.
    # Do not call a non-presented reformulation a failure; no causal inference.
    post_initial={"correct":0,"incorrect":0,"not_observed":0,"initial_errors":0}
    pairs={"uncoached_application":{"correct_both":0,"mixed":0,"incorrect_both":0},
           "post_feedback_application":{"correct_both":0,"mixed":0,"incorrect_both":0}}
    details=[]
    answered_times=[]
    lookup=runtime.family_by_id(pack)
    for f in p["rules"]:
        es={e["slot"]:e for e in f["evidence"]}
        if es["B0"]["status"]=="incorrect":
            post_initial["initial_errors"]+=1
            status=es["R"]["status"]
            # Native R follows feedback acknowledged; if not observed, unknown.
            bucket=status if status in ("correct","incorrect") and es["R"]["prior_feedback_ack_events"] else "not_observed"
            post_initial[bucket]+=1
        for pair in f["paired_observations"]:
            bucket="correct_both" if pair["first"]==pair["second"]=="correct" else "incorrect_both" if pair["first"]==pair["second"]=="incorrect" else "mixed"
            pairs[pair["context"]][bucket]+=1
        fam=lookup[f["family_id"]]
        items={q["slot"]:q for q in fam["items"]}
        slots=[]
        for slot,e in es.items():
            row={"label":SLOT_LABELS[slot],"status":STATUS_LABELS[e["status"]],
                 "status_code":e["status"],"evidence_id":e["evidence_id"],
                 "gap":e["distinct_intervening_rules"],"acknowledged_feedback":len(e["prior_feedback_ack_events"])}
            ans=e["answer_event"]
            if ans and e["status"] in ("correct","incorrect"):
                a=answer_by_seq[ans["seq"]]
                q=items[slot]
                row.update(prompt=q["prompt"],chosen=a["chosen_text"],correct_answer=q["options"][q["correct_index"]],
                           elapsed=a["elapsed_wall_seconds"],answer_seq=a["seq"])
                answered_times.append(a["elapsed_wall_seconds"])
            slots.append(row)
        details.append({"title":f["rule_title"],"rule":fam["lesson"],"sources":fam["source_refs"],"slots":slots,
                        "pattern":f["observed_pattern"]})
    return {"release":p["release_sha256"],"profile_sha":p["profile_sha256"],
            "trace_head":p["integrity"]["trace_head_sha256"],"verified":p["integrity"]["replay_verified"],
            "coverage":p["coverage"],"reason":p["completion_reason"],"dimensions":dimensions,
            "recovery":post_initial,"pairs":pairs,"details":details,
            "elapsed":{"answered":len(answered_times),"median_seconds":round(median(answered_times),1) if answered_times else None},
            "limitations":LIMITS}

class DemoClock:
    def __init__(self):self.now=100000.0
    def __call__(self):
        self.now+=4
        return self.now

def sample_profiles(pack):
    """Real native sessions with scripted responses, no simulated person."""
    s=runtime.Store(":memory:",clock=DemoClock())
    s.register(pack)
    examples=[]
    try:
        for title,mode in (("Correct from the start","all_correct"),("Initial errors, then recovery","recover"),("Repeated errors","repeat")):
            run=s.create(pack["sha256"],4*len(pack["output"]["families"]),seed=137)
            token=run["token"];v=run["view"];i=0
            while v["phase"]!="complete":
                i+=1
                # An example script is intentionally not a user-facing endpoint.
                state=json.loads(s._session(token)["state"])
                if v["phase"]=="feedback":
                    action="ack";body={"feedback_id":v["feedback"]["id"]}
                else:
                    q=state["current"]; correct=(mode=="all_correct" or mode=="recover" and q["slot"]!="B0")
                    choice=q["correct_id"] if correct else next(o["id"] for o in q["options"] if o["id"]!=q["correct_id"])
                    action="answer";body={"item_id":q["id"],"option_id":choice}
                v=s.act(token,v["version"],f"sample-{mode}-{i}",action,body)
            p=build_report(s,run["session_id"],pack)
            # Exclude scripted timings, details and raw evidence from public comparison.
            examples.append({"title":title,"dimensions":p["dimensions"],"recovery":p["recovery"],"coverage":p["coverage"]})
    finally:s.close()
    return examples


def report_text(p,index,cases,records):
    """Participant-controlled, portable report. No session tokens or other people's data."""
    lines=["ROME’S FLAVOURS | RF TALENT PROFILING — REV. 2.6",
           f"Management learning practice — Attempt {index}",
           "Training evidence for the participant and explicitly authorized management; not an employment evaluation.",
           f"Completion: {p['reason']}", f"Rules answered initially: {p['coverage']['rules_with_answered_baseline']}/{p['coverage']['rules_in_release']}",
           f"Responses: {p['coverage']['answered']}; skipped: {p['coverage']['skipped']}; presented unanswered: {p['coverage']['presented_unanswered']}",
           "", "OBSERVATIONS"]
    for d in p["dimensions"]:
        lines.extend([d["label"],f"{d['correct']}/{d['answered']} correct when answered; {d['presented']} presented, {d['skipped']} skipped.",
                      d["narrative"],d["context"],""])
    for detail in p["details"]:
        lines.extend(["",detail["title"],detail["rule"]])
        for ref in detail["sources"]:lines.extend([ref["locator"],"Source excerpt: "+ref["quote"]])
        for slot in detail["slots"]:
            lines.append(f"{slot['label']}: {slot['status']}")
            if "prompt" in slot:
                lines.extend([slot["prompt"],"Response: "+slot["chosen"],"Expected: "+slot["correct_answer"],
                              f"Distinct intervening rules: {slot['gap']}; acknowledged feedback events: {slot['acknowledged_feedback']}"])
            lines.append("Evidence: "+slot["evidence_id"])
    lines.extend(["","OPTIONAL CASE DISCUSSIONS — NOT GRADED"])
    for case in cases:
        record=records.get(case["id"])
        lines.extend([case["title"],case["scenario"],case["prompts"]])
        if record:
            lines.extend(["Participant initial response: "+record["initial"],"Reference reasoning (one approach): "+case["reference"],
                          "Participant follow-up: "+record.get("revision","Not provided"),"Source: "+case["source"]])
        else:lines.append("Not attempted")
    lines.extend(["","LIMITS",*p["limitations"],"","NATIVE EVIDENCE REFERENCES",
        "Release: "+p["release"],"Profile fingerprint: "+p["profile_sha"],"Trace head: "+p["trace_head"],
        "Native replay verified: "+str(p["verified"]), "Open case notes are participant-entered text, outside native quiz replay."])
    return "\n".join(lines)+"\n"
