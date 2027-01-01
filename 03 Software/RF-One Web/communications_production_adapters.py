"""Authorized, read-only adapters to RF-One's canonical Kitchen and Registry.

Called only inside authenticated RF-One Web in PRODUCTION. No secrets or staff
roster are sent to a model. Only the names explicitly mentioned in a review
are locally matched; no blame or responsibility is assigned to individuals.
"""
from __future__ import annotations
import re
import unicodedata
from sqlalchemy import select

def norm(s):
    s = unicodedata.normalize("NFKD",str(s or "").casefold())
    return " ".join(re.findall(r"[a-z]+","".join(c for c in s if not unicodedata.combining(c))))

def live_kitchen_catalog(SessionFactory):
    from rfone_data_store.kitchen import recipes
    with SessionFactory() as db:
        rows=db.execute(
            select(recipes.c.id,recipes.c.name,recipes.c.validation_status)
            .where(recipes.c.kind=="dish")
            .order_by(recipes.c.name)
            .limit(500)
        ).all()
    result=[]
    for rid,name,status in rows:
        if not name or len(name)>150:
            continue
        aliases=[]
        # Purely spelling/ordering variants of a *real* Kitchen dish;
        # do not invent new dishes or imply active-menu availability.
        base=re.sub(r"\s*\([^)]*\)\s*$","",name).strip()
        if base and norm(base)!=norm(name):
            aliases.append(base)
        if "via napoli" in norm(name):
            aliases.extend(["Via Napoli pizza","Pizza Via Napoli"])
        result.append({
            "id":str(rid),"name":str(name),"aliases":aliases,
            "source":"RF-One Kitchen; validation="+str(status or "unknown"),
            "validation_status":status or "unknown",
        })
    return result

def live_registry_matches(SessionFactory, mentions, review_text, location=None):
    from rfone_data_store import models as m
    from rfone_data_store.employee_directory import canonical_employees
    names=[]
    with SessionFactory() as db:
        for employee in db.scalars(canonical_employees().order_by(m.Employee.id).limit(1000)):
            if employee.display_name:
                names.append((int(employee.id), str(employee.display_name), employee.active))
    normalized=" "+norm(review_text)+" "
    output=[]
    seen=set()
    for mention in (mentions or [])[:12]:
        text=str(mention).strip()[:100]
        q=norm(text)
        if not q or q in seen or " "+q+" " not in normalized:
            continue
        seen.add(q)
        candidates=[]
        for eid,full,active in names:
            fullnorm=norm(full)
            if q==fullnorm or (len(q)>=3 and q==fullnorm.split(" ")[0]):
                candidates.append((eid,full,active))
        chosen=candidates[0] if len(candidates)==1 else None
        output.append({
            "mentioned":text,
            "registry_name":chosen[1] if chosen else "",
            "registry_id":str(chosen[0]) if chosen else "",
            "registry_role":"",
            "registry_area":"",
            "match_status":"registry_name_match" if chosen else
                           ("ambiguous_name" if len(candidates)>1 else "not_found"),
            "reviewer_note":"Name-only match; location and individual accountability not established.",
        })
    return output
