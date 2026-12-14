"""Training dish cards on the server tablet (POS Mount Dora).

The card of a dish (photo, description, selling lines) lives in the Visual Menu, on its kitchen recipe.
The tablet shows it on the Clover item it belongs to. That link is confirmed once by a person on
/restaurant/pos/dish-links, from a suggested match: Clover and the cards name the same dish differently,
so nothing is linked by guessing. A Clover item without a confirmed link works as before, with no card.
"""
from __future__ import annotations

import difflib
import json
import re
import unicodedata
from datetime import datetime, timezone

import sqlalchemy as sa

from .models import PosDishLink

# Training (Kitchen, Visual Menu) runs as its own service on the same database; the POS only reads these
# columns of its tables, so it does not import Training's code.
recipes = sa.table("kitchen_recipes", sa.column("id"), sa.column("name"), sa.column("kind"))
menus = sa.table("kitchen_menus", sa.column("id"), sa.column("active"), sa.column("archived"))
entries = sa.table("kitchen_menu_entries", sa.column("menu_id"), sa.column("recipe_id"), sa.column("label"))
photos = sa.table("kitchen_recipe_photos", sa.column("id"), sa.column("recipe_id"), sa.column("asset_uri"),
                  sa.column("mime_type"), sa.column("source"))
menu_cards = sa.table("restaurant_menu_cards", sa.column("restaurant_id"), sa.column("dish_key"), sa.column("content_json"))
menu_links = sa.table("kitchen_visual_menu_links", sa.column("restaurant_id"), sa.column("dish_key"), sa.column("recipe_id"))

UPLOAD_SOURCE = "Kitchen plating upload"          # same preference as kitchen_plating.current_photo
_FILLER = {"homemade", "the", "and", "with", "di", "de", "del", "della", "alla", "al", "a", "of", "e",
           "side", "appetizer", "app", "entree", "dish", "fresh", "our", "s",
           # sizes and the word pizza: "Large - Colosseo Pizza" and "E-Pizza Via Napoli" are the card "Colosseo"
           "large", "small", "medium", "lg", "sm", "pizza"}


def _words(name: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    words = [w for w in re.split(r"[^a-z0-9]+", plain) if w and w not in _FILLER]
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words]   # Meatballs = Meatball


def match_score(card: str, item: str) -> float:
    """0..1: the same words in any order count most ("Fettuccine Bolognese" = "Bolognese - Fettuccine")."""
    a, b = set(_words(card)), set(_words(item))
    if not a or not b:
        return 0.0
    overlap = len(a & b) / len(a | b)
    order = difflib.SequenceMatcher(None, " ".join(sorted(a)), " ".join(sorted(b))).ratio()
    return round(0.75 * overlap + 0.25 * order, 3)


STRONG = 0.6   # a suggestion at or above this is ticked for confirmation; below it is only offered


def card_dishes(db) -> list[dict]:
    """The dishes that have a Training card: every recipe on an active Visual Menu, once, by name."""
    rows = db.execute(sa.select(entries.c.recipe_id, entries.c.label, recipes.c.name)
                      .join(menus, menus.c.id == entries.c.menu_id)
                      .join(recipes, recipes.c.id == entries.c.recipe_id)
                      .where(menus.c.active.is_(True), menus.c.archived.is_(False), recipes.c.kind == "dish")
                      .order_by(entries.c.label)).all()
    seen, out = set(), []
    for rid, label, name in rows:
        if rid in seen:
            continue
        seen.add(rid)
        out.append({"recipe_id": rid, "name": label or name})
    return sorted(out, key=lambda d: d["name"].lower())


def links(db, merchant_id: str) -> dict[str, int]:
    return {item: rid for item, rid in db.execute(sa.select(PosDishLink.clover_item_id, PosDishLink.recipe_id)
                                                   .where(PosDishLink.merchant_id == merchant_id))}


def link_rows(db, merchant_id: str, catalog: dict) -> list[dict]:
    """One row per card: the Clover items already linked, else the best suggestion(s) and the score. A card
    can go with several Clover items (a pizza in Large, Small and E-Pizza): every item tied at the best
    score is suggested together."""
    items = sorted(catalog.get("items", {}).values(), key=lambda it: it.get("name", "").lower())
    current: dict[int, list[str]] = {}
    for item_id, rid in links(db, merchant_id).items():
        current.setdefault(rid, []).append(item_id)
    rows = []
    for d in card_dishes(db):
        scored = [(match_score(d["name"], it.get("name", "")), it["id"]) for it in items]
        score = max((sc for sc, _ in scored), default=0.0)
        best = [iid for sc, iid in scored if score > 0 and sc == score]
        linked = current.get(d["recipe_id"], [])
        rows.append({**d, "linked": linked, "suggested": best, "score": score, "clash": False,
                     "choice": linked or (best if score >= STRONG else [])})
    # A Clover item suggested for two cards goes to the closer match only; the other card is left to check.
    owner: dict[str, dict] = {}
    for row in rows:
        if row["linked"]:
            for i in row["choice"]:
                owner[i] = row
    for row in sorted((r for r in rows if not r["linked"]), key=lambda r: -r["score"]):
        mine = [i for i in row["choice"] if i not in owner]
        if len(mine) != len(row["choice"]):
            row["clash"] = True
        row["choice"] = mine
        for i in mine:
            owner[i] = row
    return rows


class LinkError(ValueError):
    pass


def save_links(db, merchant_id: str, account_id: int, choices: dict[int, list[str]], catalog: dict) -> int:
    """`choices`: recipe id -> its Clover item ids (empty = no card for it). Replaces the links of those
    recipes in one transaction. Refused whole if a Clover item is given to two cards or does not exist."""
    known = set(catalog.get("items", {}))
    dishes = {d["recipe_id"] for d in card_dishes(db)}
    choices = {rid: list(dict.fromkeys(i for i in (ids or []) if i)) for rid, ids in choices.items()}
    chosen = [i for ids in choices.values() for i in ids]
    if len(chosen) != len(set(chosen)):
        dup = next(i for i in chosen if chosen.count(i) > 1)
        raise LinkError("twice:" + catalog["items"].get(dup, {}).get("name", dup))
    for rid, ids in choices.items():
        if rid not in dishes:
            raise LinkError("dish")
        if any(i not in known for i in ids):
            raise LinkError("item")
    now = datetime.now(timezone.utc)
    db.execute(sa.delete(PosDishLink).where(PosDishLink.merchant_id == merchant_id,
                                            PosDishLink.recipe_id.in_(list(choices))))
    if chosen:   # a Clover item moved from a card not on this page is moved, not duplicated
        db.execute(sa.delete(PosDishLink).where(PosDishLink.merchant_id == merchant_id,
                                                PosDishLink.clover_item_id.in_(chosen)))
    n = 0
    for rid, ids in choices.items():
        for item in ids:
            db.add(PosDishLink(merchant_id=merchant_id, clover_item_id=item, recipe_id=rid,
                               confirmed_by_id=account_id, confirmed_at=now))
            n += 1
    db.commit()
    return n


def _photo(db, recipe_id: int):
    return db.execute(sa.select(photos.c.asset_uri, photos.c.mime_type).where(photos.c.recipe_id == recipe_id)
                      .order_by((photos.c.source == UPLOAD_SOURCE).desc().nulls_last(), photos.c.id.desc())
                      .limit(1)).first()


def _content(db, recipe_id: int) -> dict:
    row = db.execute(sa.select(menu_cards.c.content_json).join(
        menu_links, sa.and_(menu_links.c.restaurant_id == menu_cards.c.restaurant_id,
                            menu_links.c.dish_key == menu_cards.c.dish_key))
        .where(menu_links.c.recipe_id == recipe_id)
        .order_by((menu_cards.c.dish_key == "recipe-" + str(recipe_id)).desc(), menu_cards.c.restaurant_id)
        .limit(1)).first()
    try:
        return json.loads(row[0]) if row and row[0] else {}
    except ValueError:
        return {}


def cards(db, merchant_id: str, photo_ok=lambda uri: True) -> dict[str, dict]:
    """Clover item id -> its card, for every confirmed link. `photo_ok(uri)` says if this server can serve
    that photo; when it cannot, the card shows without one."""
    out = {}
    names = dict(db.execute(sa.select(recipes.c.id, recipes.c.name)).all())
    for item_id, rid in links(db, merchant_id).items():
        c = _content(db, rid)
        out[item_id] = {"recipe_id": rid, "title": names.get(rid, ""),
                        "photo": bool((ph := _photo(db, rid)) and photo_ok(ph[0])),
                        "description": [p for p in c.get("description_phrases", []) if isinstance(p, str) and p.strip()],
                        "selling": [p for p in c.get("sales_phrases", []) if isinstance(p, str) and p.strip()]}
    return out


def linked_photo(db, merchant_id: str, recipe_id: int):
    """(uri, mime) of the photo of a linked card; None when the card is not linked here or has no photo."""
    if db.scalar(sa.select(PosDishLink.id).where(PosDishLink.merchant_id == merchant_id,
                                                 PosDishLink.recipe_id == recipe_id).limit(1)) is None:
        return None
    return _photo(db, recipe_id)
