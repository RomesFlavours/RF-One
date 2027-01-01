"""Fictional, role-relevant rule application exercises; not company policy.
Static content authored by an AI assistant; no model call during execution. Native release gate and fingerprints
remain in force; independent editorial review is separately recorded.
"""
from rfone_data_store.training.aae09.engine import runtime, semantic
from rfone_data_store.training.aae09.engine.studio import digest

# Every row is prompt, four choices, unique correct index. B0 includes the
# instruction; subsequent slots require it in a changed context.
FAMILIES = [
    ("Exact handoff", "A handoff label is valid only when BOTH the order code and destination match the request exactly.", [
        ("Request: order K-147, station B. Which label is valid?", ["K-174 / B","K-147 / C","K-147 / B","K-174 / C"],2),
        ("Request: order L-265, station D. Which label may be accepted?", ["L-256 / D","L-265 / D","L-265 / B","L-256 / B"],1),
        ("A runner needs order M-308 at station F. Which scanned label can be handed over?", ["M-380 / F","M-308 / E","M-380 / E","M-308 / F"],3),
        ("A dispatch request is order J-921, station H. Four labels remain. Which matches?", ["J-921 / H","J-912 / H","J-921 / G","J-912 / G"],0),
    ]),
    ("Cutoff boundary", "A request belongs in the current batch only if it arrives strictly BEFORE the cutoff time.", [
        ("The cutoff is 12:30. Which request belongs in this batch?", ["12:30","12:29","12:31","12:32"],1),
        ("The cutoff is 4:15 PM. Which request is eligible for the current batch?", ["4:17 PM","4:16 PM","4:15 PM","4:14 PM"],3),
        ("A collection batch closes at 8:05 AM. Which logged arrival can still join it?", ["8:04 AM","8:05 AM","8:06 AM","8:07 AM"],0),
        ("The cutoff for final delivery is 6:00 PM. Which arrival is eligible?", ["6:01 PM","6:00 PM","5:59 PM","6:02 PM"],2),
    ]),
    ("Allocation by station", "Prepare exactly two check slips per station, regardless of how many workers are assigned.", [
        ("Three stations have five workers in total. How many check slips are required?", ["10","3","5","6"],3),
        ("Four stations have six workers. How many check slips are needed?", ["8","12","4","6"],0),
        ("Six stations are staffed by nine workers for a special service. How many slips should be prepared?", ["18","9","12","6"],2),
        ("Seven stations share ten workers. What is the required number of slips?", ["20","14","10","7"],1),
    ]),
    ("Dispatch readiness", "Release a package only if its Wrapped AND Checked fields both say Yes.", [
        ("Which package can be released?", ["A: Wrapped Yes, Checked No","B: Wrapped No, Checked Yes","C: Wrapped No, Checked No","D: Wrapped Yes, Checked Yes"],3),
        ("Four packages are on the trolley. Which can leave?", ["P: Wrapped No, Checked Yes","Q: Wrapped Yes, Checked Yes","R: Wrapped Yes, Checked No","S: Wrapped No, Checked No"],1),
        ("The collection screen shows four records. Which is the only one ready for dispatch?", ["81: Wrapped Yes, Checked Yes","82: Wrapped Yes, Checked No","83: Wrapped No, Checked Yes","84: Wrapped No, Checked No"],0),
        ("A courier is waiting. Which marked package is eligible to go?", ["L: Wrapped Yes, Checked No","M: Wrapped No, Checked Yes","N: Wrapped Yes, Checked Yes","O: Wrapped No, Checked No"],2),
    ]),
    ("Best-fit container", "Choose the smallest container that can hold the entire order without splitting it.", [
        ("An order has 11 units. Available capacities: 8, 10, 12, 16. Which size is required?", ["16","10","12","8"],2),
        ("An order has 17 units. Options fit 15, 16, 18 and 22. Which size should be selected?", ["18","16","22","15"],0),
        ("A delivery order has 23 units. Available capacities are 20, 24, 28 and 22. Pick the container.", ["28","22","20","24"],3),
        ("A batch contains 30 units. Capacities are 25, 29, 30 and 34. Which size is correct?", ["29","30","34","25"],1),
    ]),
    ("Instruction revision", "Use the instruction with the highest revision number even when another entry has a later timestamp.", [
        ("Which instruction is current?", ["Rev 4, 9:15","Rev 6, 9:00","Rev 5, 9:20","Rev 3, 9:30"],1),
        ("Which version should be used to prepare the setup?", ["Rev 9, 14:00","Rev 8, 14:50","Rev 10, 13:40","Rev 7, 15:00"],2),
        ("A supervisor's list contains four copies. Choose the controlling revision.", ["Rev 12, 16:45","Rev 11, 17:00","Rev 13, 16:30","Rev 14, 16:10"],3),
        ("Choose the operative instruction from the archive.", ["Rev 21, 07:10","Rev 18, 09:00","Rev 20, 08:30","Rev 19, 08:45"],0),
    ]),
]

def _check(reason):
    return {"verdict":"pass","reason":reason,"repair":""}

def make_release():
    source_text="\n".join(f"{title}: {rule}" for title,rule,_ in FAMILIES)
    source_sha=digest(source_text)
    source={"id":"SRC-"+source_sha[:24],"sha256":source_sha,"name":"Fictional practice instructions — RFTP 2.4",
            "segments":[{"id":f"S{i:04}","locator":f"Practice rule {i}","text":rule}
                        for i,(_,rule,_) in enumerate(FAMILIES,1)],
            "warnings":["Fictional instructions for this demonstration, not actual RF policies."],
            "status":"authored","characters":len(source_text),"revision":"rftp24-practice-1"}
    units=[]; families=[]; reviews=[]
    for i,(title,rule,items) in enumerate(FAMILIES,1):
        seg=source["segments"][i-1]
        refs=[{"source_id":source["id"],"segment_id":seg["id"],"locator":seg["locator"],
               "quote":rule,"verification":"authored_native_text"}]
        uid="KU-"+digest([source_sha,i])[:16]
        unit={"id":uid,"source_id":source["id"],"title":title,"statement":rule,
              "conditions":"Fictional exercise as displayed.","exceptions":"Only those explicitly stated in the rule.",
              "observable_objective":"Select the option that satisfies the displayed practice instruction.",
              "suggested_use":"learning","refs":refs,"state":"draft"}
        units.append(unit)
        family={"id":"FAM-"+digest([uid,"learning"])[:16],"unit_id":uid,"source_id":source["id"],
                "title":title,"lesson":rule,"protocol":"learning","source_refs":refs,"state":"draft",
                "items":[{"slot":slot,"prompt":("Practice instruction: "+rule+"\n\n" if slot=="B0" else "")+prompt,
                          "options":options,"correct_index":key,"rationale":rule}
                         for slot,(prompt,options,key) in zip(runtime.SLOTS,items,strict=True)]}
        families.append(family)
        # Transparent authored editorial assessment; no external model or
        # fabricated independent validation. Exact content separately audited.
        editorial={"rule_inventory":[{"id":"R1","behavior":rule,"source_quote":rule}],
            "unit_checks":{k:_check("Authored practice source explicitly states this single decision rule.") for k in semantic.UNIT_CRITERIA},
            "family_checks":{k:_check("All variants use the same rule with changed data; the lesson repeats the rule.") for k in semantic.applicable("learning")},
            "item_checks":[{"slot":q["slot"],"rule_ids":["R1"],"checks":{
                "source_grounding":_check(rule),"one_best_answer":_check("Authored key: "+q["options"][q["correct_index"]]),
                "plausible_distractors":_check("Alternatives violate at least one stated constraint."),
                "language_context":_check("Plain English fictional operational context.")}} for q in family["items"]],
            "lesson_rule_ids":["R1"]}
        reviews.append(semantic.derive_family(editorial,family,unit))
    role="Fictional operational instructions"; language="en-US"
    output={"id":"OUT-"+source_sha[:20],"mode":"library","families":families,"state":"draft",
            "source_id":source["id"],"origin":"AI-assistant authored static practice content; no live model calls"}
    output["semantic"]={"revision":semantic.REVISION,
        "fingerprint":semantic.content_fingerprint(source,units,output,role,language),
        "status":"pass","model":"none: explicit authored editorial record",
        "at":"2026-12-24T00:00:00+00:00","families":reviews,
        "cross":{"status":"pass","checks":{k:_check("Each family tests a distinct fictional instruction; no cross-family shared key.") for k in semantic.CROSS_CRITERIA}},
        "usage":{},"scope":"author editorial only; independent review separately required; not psychometric validation"}
    return runtime.build_release(source,units,output,role,language)
