"""Validate the independent blind semantic audit for the exact synthetic 0.8 content.
A local integrity gate, not a provider signature or a production-use certification.
"""
from __future__ import annotations
import json
from .studio import digest
from .learning import check_content

ITEM_CHECKS={"source_support","same_rule","unique_key","distinct_scenario","language_context"}
LESSON_CHECKS={"fidelity","example","language"}
def require(condition,message):
    if not condition:raise ValueError(message)

def blind_payload(p,b,c):
    return {"source_sha256":p["source"]["sha256"],"content_sha256":c["sha256"],
            "families":[{"family_id":f["family_id"],"title":f["title"],
                         "source_quotes":[x["quote"] for x in f["source_refs"]],
                         "lesson":f["lesson"],
                         "baseline_prompts":[i["prompt"] for g in p["output"]["families"] if g["id"]==f["family_id"] for i in g["items"]],
                         "retention_prompts":[i["prompt"] for g in b["families"] if g["family_id"]==f["family_id"] for i in g["items"]],
                         "new_items":[{k:v for k,v in i.items() if k!="correct_index"} for i in f["items"]]}
                        for f in c["families"]]}

def extract_review(response):
    require(response.get("stopReason")=="end_turn","Independent response incomplete")
    blocks=response["output"]["message"]["content"]
    raw="".join(x["text"] for x in blocks if "text" in x).strip()
    if raw.startswith("```json") and raw.endswith("```"):raw=raw[7:-3].strip()
    x=json.loads(raw)
    require(isinstance(x,dict),"Invalid reviewer JSON")
    return x

def check_independent_audit(c,p,b,a):
    check_content(c,p,b)
    require(a.get("schema")=="aae.learning.independent_semantic_audit.v1","Unsupported independent audit")
    require(a.get("audit_sha256")==digest({k:v for k,v in a.items() if k!="audit_sha256"}),"Independent audit digest mismatch")
    require(a.get("scope")=="synthetic_learning_content_only" and a.get("candidate_data") is False and a.get("independent_model") is True and a.get("blind_answer_keys") is True,"Unexpected audit scope or method")
    require(a.get("content_sha256")==c["sha256"] and a.get("source_sha256")==p["source"]["sha256"],"Audit does not cover this content/source")
    require(a.get("input")==blind_payload(p,b,c),"Blind audit input differs from pinned source/content")
    response=a["model_response"];require(a.get("model")==response.get("model") and a.get("provider")=="Amazon Bedrock" and a.get("model")=="us.anthropic.claude-sonnet-4-6","Unexpected reviewer model")
    require(any(x.get("service")=="bedrock-runtime" and x.get("operation")=="Converse" and x.get("status")=="success" for x in a["api_calls"]),"Missing successful independent inference receipt")
    usage=response["usage"];require(type(usage.get("inputTokens")) is int and usage["inputTokens"]>0 and type(usage.get("outputTokens")) is int and usage["outputTokens"]>0,"Missing independent model token usage")
    review=extract_review(response);require(a["review"]==review,"Parsed findings disagree with raw independent response")
    require(review.get("cross",{}).get("verdict")=="pass","Cross-family audit has not passed")
    families={f["family_id"]:f for f in c["families"]}
    rfs=review["families"];require(len(rfs)==len(families) and {f["family_id"] for f in rfs}==set(families),"Independent lesson coverage incomplete or duplicate")
    lessons=items=0
    for f in rfs:
        original=families[f["family_id"]];lesson=f["lesson"]
        require(lesson["verdict"]=="pass" and all(lesson.get(k)=="pass" for k in LESSON_CHECKS) and lesson.get("proposed_revision") is None,"Independent lesson revision required")
        lessons+=1
        keys={i["item_id"]:i["correct_index"] for i in original["items"]}
        require(len(f["items"])==len(keys) and {i["item_id"] for i in f["items"]}==set(keys),"Independent question coverage incomplete or duplicate")
        for i in f["items"]:
            require(i["verdict"]=="pass" and set(i["checks"])==ITEM_CHECKS and all(v=="pass" for v in i["checks"].values()) and i.get("proposed_revision") is None,"Independent item revision required")
            require(type(i.get("chosen_index")) is int and i["chosen_index"]==keys[i["item_id"]],"Independent blind answer key disagrees with bank")
            items+=1
    result={"status":"pass","lessons":lessons,"items":items,"blind_keys_matching":items,"cross":"pass","content_sha256":c["sha256"],"source_sha256":p["source"]["sha256"],"model":a["model"]}
    require(a.get("validation")==result,"Local validation summary mismatch")
    return result
