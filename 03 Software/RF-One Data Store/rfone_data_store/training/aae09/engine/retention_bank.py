"""Held-out retention items. Authored for the five exact rules, not generated during a session."""
from pathlib import Path
import json,re
from .studio import digest
from .runtime import check_release
from .ai_client import obj,arr,STR,text_content
ROOT=Path(__file__).resolve().parent
DAYS=(1,7,30);REV="retention-bank-0.7.0";SCOPE="local_synthetic_practice_only"
def require(ok,msg):
    if not ok:raise ValueError(msg)
def norm(s):return re.sub(r"\W+"," ",s.casefold()).strip()
# Each tuple: different context, correct choice and three distinct foils.
NEW={
"Authorization for discounts":[
("A table celebrating a birthday requests a discount before paying. No one has authorized one. Which response follows company policy?","Do not apply a discount until it is authorized.","Apply it because it is a special occasion.","Apply a smaller discount without asking.","Apply it and leave a note requesting authorization afterward."),
("Two guests at a table split their checks. One asks for a discount on their portion; there is no authorization. How should you handle that check?","Leave the discount unapplied unless authorization is obtained.","Apply the discount only to that guest's portion.","Apply a small discount to both separate checks.","Apply it if the other guest agrees."),
("A guest presents an expired discount offer. No authorization has been given to honor it. What is permitted?","Wait for authorization before applying any discount.","Apply the offer because the guest brought it.","Honor just part of the expired offer without approval.","Apply it now and request approval at reconciliation.")
],
"Verified information for guests":[
("A guest asks which vintage of a wine is currently being served. You have not checked the bottle. What should you say?","You need to verify the vintage before giving a definite answer.","Name the vintage you remember from last week as today's.","Name the vintage of a similar wine as if it were this one.","State the most likely vintage as a confirmed fact."),
("A guest calls the restaurant to ask whether a particular menu item is available tonight. You have not verified today's availability. What is the appropriate response?","Do not confirm availability until it is verified.","Confirm it because it was available yesterday.","Tell them it is unavailable without checking.","Confirm it if it normally appears on the menu."),
("A diner asks for the exact closing time on a holiday, but you have not verified the holiday hours. Which response complies?","Say you need to verify the hours before giving an exact time.","State the regular closing time as the holiday time.","Use the hours of a different restaurant as the answer.","Give an exact time based on a guess.")
],
"Custody of cash and receipts":[
("After taking a cash payment at the patio table, you have the cash and receipt before returning to serve drinks. The designated bag is available. What is required?","Place the cash and receipt in the designated bag immediately.","Leave both on the host stand until you deliver the drinks.","Put the cash in the bag now and keep the receipt aside.","Wait until you finish serving the patio."),
("At the register, a teammate suggests collecting receipts separately to simplify the end-of-shift count. You have just received cash and a receipt. Which action follows the rule?","Place both the cash and receipt in the designated bag immediately.","Put the receipt aside for the teammate and bag the cash.","Collect both in a temporary tray for the count.","Wait until the teammate is ready to count."),
("At the end of lunch, a final table pays in cash. You are about to hand over the shift and have its receipt. What do you do with the cash and receipt?","Place both into the designated bag immediately.","Hand both to the next server for later placement.","Keep the receipt for your handover and put only cash away.","Set them aside until the handover is finished.")
],
"Safety before operational considerations":[
("A spill in a busy restaurant aisle creates a slip risk just as new guests are ready to be seated. What must take precedence in your decision?","The safety of people in the aisle.","Seating the guests on time.","Keeping the planned table rotation unchanged.","Avoiding a delay in service."),
("A piece of equipment used during service poses a risk of injury, but taking it out of use may delay several orders. Which consideration has priority?","Preventing harm to people.","Getting all orders out on schedule.","Avoiding increased service costs.","Maintaining the expected pace of the kitchen."),
("A service area cannot be used safely because a passage is obstructed. Keeping every table open would increase sales. What should govern your decision?","The safety of people using the area.","Keeping maximum seating capacity available.","Reaching the day's sales target.","Maintaining the normal seating plan.")
],
"Personal credentials must not be shared":[
("A newly hired coworker has not yet received their own account and asks for your personal credentials to complete their orientation. Which response follows the policy?","Do not give them your personal credentials.","Let them use your credentials until their account is ready.","Share them if you are present while they log in.","Share them if the orientation takes only a few minutes."),
("Someone on the phone claims to be helping the restaurant with its software and asks you to disclose your personal password. What does the policy require?","Do not disclose your personal credentials.","Share the password if the caller says they are authorized.","Read the password aloud if the call seems routine.","Send the password after the call in a private message."),
("A colleague asks you to send your individual login details so they can enter a record on a shared restaurant computer later. What is permitted?","Keep your individual credentials private.","Send them only if the computer is shared.","Give the credentials briefly and change them later.","Provide them if the record is urgent.")
]}
def make_bank(anchor):
    check_release(anchor);fams=[]
    for f in anchor["output"]["families"]:
        require(f["title"] in NEW,"No authored retention material for this rule")
        items=[]
        require(len(NEW[f["title"]])==len(DAYS),"Three held-out items required")
        for d,row in zip(DAYS,NEW[f["title"]]):
            raw={"day":d,"prompt":row[0],"options":list(row[1:]),"correct_index":0,"rationale":f["lesson"]}
            raw["item_id"]="RET-"+digest([f["unit_id"],raw])[:24];items.append(raw)
        fams.append({"family_id":f["id"],"unit_id":f["unit_id"],"title":f["title"],"source_refs":f["source_refs"],"items":items})
    return {"schema":"aae.retention.bank.v1","revision":REV,"scope":SCOPE,"anchor_release_sha256":anchor["sha256"],"source_sha256":anchor["source"]["sha256"],"role":anchor["role"],"language":anchor["language"],"families":fams}
def payload(bank):return {k:v for k,v in bank.items() if k not in ("audit","sha256")}
def check_structure(bank,anchor):
    check_release(anchor)
    require(bank["schema"]=="aae.retention.bank.v1" and bank["revision"]==REV and bank["scope"]==SCOPE,"Invalid retention bank")
    require(bank["anchor_release_sha256"]==anchor["sha256"] and bank["source_sha256"]==anchor["source"]["sha256"] and bank["role"]==anchor["role"] and bank["language"]==anchor["language"],"Anchor source/version mismatch")
    f0={f["id"]:f for f in anchor["output"]["families"]};require(len(bank["families"])==len(f0) and {f["family_id"] for f in bank["families"]}==set(f0),"Families mismatch")
    old={norm(i["prompt"]) for f in f0.values() for i in f["items"]};seen=set();ids=set()
    for f in bank["families"]:
        orig=f0[f["family_id"]];require(f["unit_id"]==orig["unit_id"] and f["title"]==orig["title"] and f["source_refs"]==orig["source_refs"],"Rule provenance mismatch")
        require([i["day"] for i in f["items"]]==list(DAYS),"Invalid day mapping")
        for i in f["items"]:
            require(i["prompt"].strip() and norm(i["prompt"]) not in old|seen,"Duplicate question prompt")
            require(len(i["options"])==4 and len({norm(x) for x in i["options"]})==4 and all(x.strip() for x in i["options"]),"Invalid alternatives")
            require(type(i["correct_index"]) is int and 0<=i["correct_index"]<4 and i["rationale"]==orig["lesson"],"Invalid answer or rule rationale")
            require(i["item_id"]=="RET-"+digest([f["unit_id"],{k:v for k,v in i.items() if k!="item_id"}])[:24] and i["item_id"] not in ids,"Item digest mismatch")
            ids.add(i["item_id"]);seen.add(norm(i["prompt"]))
    return True
CRITERIA=("source_support","same_rule","unique_key","distinct_scenario","language_and_context")
def verdict_schema():
    return obj({"item_id":STR,"verdict":{"type":"string","enum":["pass","review","fail"]},"checks":obj({k:{"type":"string","enum":["pass","review","fail"]} for k in CRITERIA}),"reason":STR})
def check_bank(bank,anchor):
    check_structure(bank,anchor)
    require(bank.get("sha256")==digest({k:v for k,v in bank.items() if k!="sha256"}),"Bank digest mismatch")
    a=bank.get("audit",{});require(a.get("fingerprint")==digest(payload(bank)) and a.get("status")=="pass" and a.get("scope")=="technical_editorial_only","Audit absent, stale, or blocked")
    expected={i["item_id"] for f in bank["families"] for i in f["items"]};results=a.get("items",[])
    require(len(results)==len(expected) and {x["item_id"] for x in results}==expected,"Incomplete audit coverage")
    for x in results:
        require(x["verdict"]=="pass" and set(x["checks"])==set(CRITERIA) and all(v=="pass" for v in x["checks"].values()) and bool(x["reason"].strip()),"Blocked item audit")
    require(a.get("cross",{}).get("verdict")=="pass" and bool(a["cross"].get("reason","").strip()),"Cross-family audit blocked")
    return True
def finalize(bank,audit,anchor):
    p={**payload(bank),"audit":audit};p["sha256"]=digest(p);check_bank(p,anchor);return p
def item_for(bank,fid,day):
    return next(i for f in bank["families"] if f["family_id"]==fid for i in f["items"] if i["day"]==day)
