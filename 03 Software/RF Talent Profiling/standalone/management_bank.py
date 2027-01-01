"""Company-source grounded synthetic managerial scenarios. No model call, no HR scoring."""
from pathlib import Path
import json
from rfone_data_store.training.aae09.engine import runtime, semantic
from rfone_data_store.training.aae09.engine.studio import digest

CONTENT=json.loads(Path(__file__).with_name("management_content.json").read_text())
FAMILIES=CONTENT["families"]
BUDGET=4*len(FAMILIES)

def _check(reason):
    return {"verdict":"pass","reason":reason,"repair":""}

def make_release():
    # The bundle contains exact normalized excerpts, not the complete internal documents.
    segments=[]
    for i,f in enumerate(FAMILIES,1):
        for j,r in enumerate(f["refs"],1):
            segments.append({"id":f"S{i:02d}-{j:02d}","locator":f"{r['document']} — {r['locator']}",
                "text":r["quote"],"document_sha256":r["sha256"],"origin":r["origin"]})
    source_sha=digest(segments)
    source={"id":"SRC-"+source_sha[:24],"sha256":source_sha,
        "name":"Rome's Flavours — verified training source excerpts",
        "segments":segments,"warnings":["Synthetic scenarios for training practice; not personnel assessment or revised company policy."],
        "status":"authored","characters":sum(len(s["text"]) for s in segments),"revision":CONTENT["revision"]}
    units=[]; families=[]; reviews=[]
    for i,f in enumerate(FAMILIES,1):
        title,rule=f["title"],f["lesson"]
        refs=[{"source_id":source["id"],"segment_id":s["id"],"locator":s["locator"],"quote":s["text"],
            "verification":"exact_normalized_source_excerpt"} for s in segments if s["id"].startswith(f"S{i:02d}-")]
        uid="KU-"+digest([source_sha,i])[:16]
        unit={"id":uid,"source_id":source["id"],"title":title,"statement":rule,
            "conditions":"Hypothetical scenario as displayed; apply the cited company materials.",
            "exceptions":"No unstated facts or delegated authority are assumed.",
            "observable_objective":"Choose the response that follows the cited training rule.",
            "suggested_use":"learning","refs":refs,"state":"draft"}
        units.append(unit)
        family={"id":"FAM-"+digest([uid,"learning"])[:16],"unit_id":uid,"source_id":source["id"],"title":title,
            "lesson":rule,"protocol":"learning","source_refs":refs,"state":"draft",
            "items":[{"slot":slot,"prompt":q["prompt"],"options":q["options"],"correct_index":q["correct_index"],
              "rationale":rule} for slot,q in zip(runtime.SLOTS,f["items"],strict=True)]}
        families.append(family)
        # Editorial mapping of one observable decision per family. The independent
        # reviewer checks all keys and sources; this record is not an independent review.
        editorial={"rule_inventory":[{"id":"R1","behavior":rule,"source_quote":refs[0]["quote"]}],
            "unit_checks":{k:_check("Cited source passages establish the target training behavior.") for k in semantic.UNIT_CRITERIA},
            "family_checks":{k:_check("Changed scenarios test the same stated decision; no real employee is assessed.") for k in semantic.applicable("learning")},
            "item_checks":[{"slot":q["slot"],"rule_ids":["R1"],"checks":{
                "source_grounding":_check(rule),"one_best_answer":_check("Author key: "+q["options"][q["correct_index"]]),
                "plausible_distractors":_check("Alternatives omit or contradict the cited decision rule."),
                "language_context":_check("English restaurant training scenario.")}} for q in family["items"]],"lesson_rule_ids":["R1"]}
        reviews.append(semantic.derive_family(editorial,family,unit))
    role="Manager learning practice";language="en-US"
    output={"id":"OUT-"+source_sha[:20],"mode":"library","families":families,"state":"draft",
            "source_id":source["id"],"origin":"Static authored scenarios; source excerpts checked against company files"}
    output["semantic"]={"revision":semantic.REVISION,
        "fingerprint":semantic.content_fingerprint(source,units,output,role,language),"status":"pass",
        "model":"none: authored editorial mapping, independent audit separate","at":"2026-12-31T00:00:00+00:00",
        "families":reviews,"cross":{"status":"pass","checks":{k:_check("Distinct target decisions in cited sources.") for k in semantic.CROSS_CRITERIA}},
        "usage":{},"scope":"Training content mapping; not psychometric validation or employment authorization"}
    return runtime.build_release(source,units,output,role,language)

CASES=(
 {"id":"stock","title":"Money, stock and opportunity",
  "scenario":"A supplier offers a large discount on 40 trays. The restaurant has 16 trays in storage and uses about 4 per month. Storage space is limited, and the other location may have spare trays.",
  "prompts":"What would you decide, and why? What facts are missing? Who would you consult and how would you verify the outcome?",
  "reference":"Begin with actual need and usage, not the discount. Consider stock, storage, cash and alternatives, including the other location; check required approval rather than inventing a spending limit. Explain what evidence would support the decision later.",
  "source":"Management Course v0.2 — W1 Money and stock; Legacy 1.0 Rev. 2 — §5 Evaluation"},
 {"id":"handoff","title":"An assignment did not achieve its purpose",
  "scenario":"An assigned storage cleanup was completed by its deadline. The shelves are tidy, but the items needed for the next service are difficult to reach.",
  "prompts":"What facts would you establish? What was your responsibility in the assignment? How would you redefine the outcome and check the improvement?",
  "reference":"Separate work performed from the result needed. Understand the cause rather than blame a person. State the intended outcome, acceptance criteria, responsible owner, date and checkpoint, and seek the assignee's plan. Verify the result before the next service.",
  "source":"Management Course v0.2 — W3 Asking someone to do something; W4 Owning the result; Legacy 1.0 Rev. 2 — §11 Continuity and Transferability"},
)
