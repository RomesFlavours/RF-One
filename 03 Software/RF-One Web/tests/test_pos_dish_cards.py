#!/usr/bin/env python
"""HTTP checks for the Training dish cards on the POS: matching screen, cards and photos on the tablet.

Throwaway SQLite database, Flask test client, Clover SIMULATED (never contacted). `main()` returns an exit
code, like the other tests of this app."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
sys.path.insert(0, APP_DIR)
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_cards_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "pos-cards-test-secret"
os.environ["RFONE_POS_CLOVER_MODE"] = "simulated"
os.environ.pop("RFONE_UI_LANGUAGE", None)
sys.path.insert(0, os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store")))

from sqlalchemy import create_engine as _ce  # noqa: E402
from rfone_data_store import models as _m, people_registry as _pr  # noqa: E402,F401
from rfone_data_store.pos import models as _pm  # noqa: E402,F401
try:   # the full tree has Training's code; the website image does not (Training is its own service)
    import rfone_data_store.kitchen, rfone_data_store.kitchen_configuration, rfone_data_store.kitchen_menus  # noqa: E402,F401
    _TRAINING_CODE = True
except ImportError:
    _TRAINING_CODE = False

import app as web_app  # noqa: E402
_eng = _ce(os.environ["RFONE_DATABASE_URL"])
_m.Base.metadata.create_all(_eng)
_eng.dispose()
from db import SessionFactory  # noqa: E402
from sqlalchemy import select  # noqa: E402
from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import rfone_account_service as account_service  # noqa: E402
from rfone_data_store.pos import clover_pos, service  # noqa: E402
from rfone_data_store.pos.clover_pos import CallResult  # noqa: E402
from rfone_data_store.pos.models import PosTableAssignment  # noqa: E402
from rfone_data_store import access_profiles as P  # noqa: E402

CSRF_RE = re.compile(r'id="csrf" value="([^"]+)"|name="csrf_token" value="([^"]+)"')
MD = service.MOUNT_DORA_MERCHANT_ID


def csrf_of(html: bytes) -> str:
    mt = CSRF_RE.search(html.decode("utf-8"))
    return mt.group(1) or mt.group(2)


def login(client, username, password):
    csrf = csrf_of(client.get("/login").data)
    return client.post("/login", data={"username": username, "password": password, "csrf_token": csrf})


import sqlalchemy as sa  # noqa: E402
if _TRAINING_CODE:
    from rfone_data_store.kitchen import menu_cards, menu_links, photos, recipes  # noqa: E402
    from rfone_data_store.kitchen_configuration import items as config_items  # noqa: E402
    from rfone_data_store.kitchen_menus import entries, menus  # noqa: E402
else:   # the same tables, only the columns this test fills
    _md = sa.MetaData()
    _c = lambda n, t=sa.Text: sa.Column(n, t)
    config_items = sa.Table("kitchen_configuration_items", _md, sa.Column("id", sa.Integer, primary_key=True), _c("section"), _c("name"), _c("normalized_name"))
    recipes = sa.Table("kitchen_recipes", _md, sa.Column("id", sa.Integer, primary_key=True), _c("code"), _c("name"), _c("kind"))
    menus = sa.Table("kitchen_menus", _md, sa.Column("id", sa.Integer, primary_key=True), _c("draft_key"), _c("name"), _c("location_id", sa.Integer),
                     sa.Column("active", sa.Boolean), sa.Column("archived", sa.Boolean, server_default=sa.false()))
    entries = sa.Table("kitchen_menu_entries", _md, sa.Column("id", sa.Integer, primary_key=True), _c("menu_id", sa.Integer), _c("area_id", sa.Integer),
                       _c("recipe_id", sa.Integer), _c("label"), _c("position", sa.Integer))
    menu_cards = sa.Table("restaurant_menu_cards", _md, sa.Column("id", sa.Integer, primary_key=True), _c("restaurant_id", sa.Integer), _c("dish_key"),
                          _c("title"), _c("content_version", sa.Integer), _c("validation_status"), _c("content_json"))
    menu_links = sa.Table("kitchen_visual_menu_links", _md, sa.Column("id", sa.Integer, primary_key=True), _c("restaurant_id", sa.Integer),
                          _c("dish_key"), _c("recipe_id", sa.Integer))
    photos = sa.Table("kitchen_recipe_photos", _md, sa.Column("id", sa.Integer, primary_key=True), _c("recipe_id", sa.Integer), _c("asset_uri"),
                      _c("mime_type"), _c("source"))
    _e = sa.create_engine(os.environ["RFONE_DATABASE_URL"]); _md.create_all(_e); _e.dispose()
from rfone_data_store.pos import dish_cards  # noqa: E402
from rfone_data_store.pos.models import PosDishLink  # noqa: E402

# Pretend Mount Dora Clover menu, named the way Clover names the dishes.
R = clover_pos.SAMPLE_RAW
R["categories"].append({"id": "CMAI", "name": "Mains", "sortOrder": 50})
R["category_items"]["CMAI"] = []
for iid, name, price in (("IBOLO", "Bolognese - Fettuccine", 2400), ("IGNOC", "Basil Pesto Gnocchi - Homemade", 2200),
                         ("IBRAN", "Branzino Whole", 3200), ("ISALM", "Salmon Filet", 2900),
                         ("IPZL", "Large - Colosseo Pizza", 2600), ("IPZS", "E-Pizza Colosseo", 1600), ("IMEAT", "Meatball", 1400)):
    R["category_items"]["CMAI"].append(iid)
    R["items"].append({"id": iid, "name": name, "price": price, "modifierGroups": {"elements": []}})
PHOTO_DIR = tempfile.mkdtemp(prefix="rfone_pos_cards_photo_")
web_app.app.config["KITCHEN_PLATING_UPLOAD_DIR"] = PHOTO_DIR
PHOTO = os.path.join(PHOTO_DIR, "bolognese.jpg")
with open(PHOTO, "wb") as fh:
    fh.write(b"\xff\xd8\xff\xe0fake-jpeg-bytes")


def main() -> int:
    passed, failed = [], []

    def check(desc, cond, detail=""):
        (passed if cond else failed).append(desc)
        if not cond:
            print(f"FAILED: {desc}" + (f" ({detail})" if detail else ""))

    with SessionFactory() as s:
        boss = account_service.create_account(s, username="boss", display_name="Shelbi Fox", password="BossPass1!", status="ACTIVE")
        boss.is_admin = True
        waiter = account_service.create_account(s, username="w1", display_name="Mario Rossi", password="Waiter1Pass!", status="ACTIVE")
        for acc in (boss, waiter):
            account_service.set_domain_access(s, account_id=acc.id, domain_code="POS", enabled=True, role_code=None)
        mer = m.Merchant(name="Rome's Flavours - MD", source_merchant_id=MD)
        s.add(mer)
        s.flush()
        md = m.Location(merchant_id=mer.id, name="Rome's Flavours - MD", timezone="America/New_York")
        wp = m.Location(merchant_id=mer.id, name="Rome's Flavours - WP", timezone="America/New_York")
        s.add_all([md, wp])
        s.flush()
        s.add(m.PhysicalTable(location_id=md.id, table_number="In 01", name="In 01", area="Main Dining Room", active=True))
        rest = m.Restaurant(name="Rome's Flavours")
        s.add(rest)
        s.flush()
        area = s.execute(sa.insert(config_items).values(section="MENU_AREA", name="Pasta", normalized_name="pasta")).inserted_primary_key[0]
        rid = {}
        for code, name in (("R1", "Fettuccine Bolognese"), ("R2", "Homemade Gnocchi Pesto"), ("R3", "Whole Branzino"), ("R4", "Velvet Tomato Soup"),
                           ("R5", "Colosseo"), ("R6", "Homemade Meatballs"), ("R7", "Meatballs")):
            rid[name] = s.execute(sa.insert(recipes).values(code=code, name=name, kind="dish")).inserted_primary_key[0]
        menu = s.execute(sa.insert(menus).values(draft_key="wp1", name="WP - Menu", location_id=wp.id, active=True)).inserted_primary_key[0]
        for i, name in enumerate(rid):
            s.execute(sa.insert(entries).values(menu_id=menu, area_id=area, recipe_id=rid[name], label=name, position=i + 1))
        key = "recipe-%d" % rid["Fettuccine Bolognese"]
        s.execute(sa.insert(menu_cards).values(restaurant_id=rest.id, dish_key=key, title="Fettuccine Bolognese", content_version=1,
                  validation_status="validated", content_json=json.dumps({
                      "description_phrases": ["Fresh fettuccine with our slow-cooked meat ragu."],
                      "sales_phrases": ["Our most ordered pasta.", "Pairs well with a Chianti."]})))
        s.execute(sa.insert(menu_links).values(restaurant_id=rest.id, dish_key=key, recipe_id=rid["Fettuccine Bolognese"]))
        s.execute(sa.insert(photos).values(recipe_id=rid["Fettuccine Bolognese"], asset_uri=PHOTO, mime_type="image/jpeg",
                                           source="Kitchen plating upload"))
        s.commit()

    check("same words in another order is a strong match",
          dish_cards.match_score("Fettuccine Bolognese", "Bolognese - Fettuccine") >= dish_cards.STRONG)
    check("'Homemade' and the dash do not stop a match",
          dish_cards.match_score("Homemade Gnocchi Pesto", "Basil Pesto Gnocchi - Homemade") >= dish_cards.STRONG)
    check("a different dish is not a strong match",
          dish_cards.match_score("Velvet Tomato Soup", "Salmon Filet") < dish_cards.STRONG)

    boss_c, waiter_c, anon = web_app.app.test_client(), web_app.app.test_client(), web_app.app.test_client()
    login(boss_c, "boss", "BossPass1!")
    login(waiter_c, "w1", "Waiter1Pass!")
    check("a server cannot open the matching screen", waiter_c.get("/restaurant/pos/dish-links").status_code == 403)
    check("signed out: the matching screen asks for sign-in", anon.get("/restaurant/pos/dish-links").status_code == 302)

    page = boss_c.get("/restaurant/pos/dish-links").data.decode()
    csrf = csrf_of(page.encode())
    check("the matching screen lists every dish card", all(n in page for n in rid), page[:300])
    check("strong matches are pre-selected", all("data-choice='[\"%s\"]'" % i in page for i in ("IBOLO", "IGNOC", "IBRAN", "IMEAT")), page[page.find("data-choice"):][:200])
    check("every size of a pizza is suggested together", "data-choice='[\"IPZS\", \"IPZL\"]'" in page or "data-choice='[\"IPZL\", \"IPZS\"]'" in page)
    with SessionFactory() as s:
        rows = {r["name"]: r for r in dish_cards.link_rows(s, MD, clover_pos.catalog(clover_pos.client_for(MD, database_url=os.environ["RFONE_DATABASE_URL"])))}
    check("an item suggested for two cards goes to the closer one only",
          rows["Homemade Meatballs"]["choice"] == ["IMEAT"] and rows["Meatballs"]["choice"] == [] and rows["Meatballs"]["clash"], (rows["Homemade Meatballs"], rows["Meatballs"]))
    check("a dish without a good match is marked Please check and left unticked",
          "Please check" in page and 'name="use_%d" aria-label="Use Velvet Tomato Soup">' % rid["Velvet Tomato Soup"] in page)
    check("before saving, the tablet has no cards", waiter_c.get("/restaurant/pos/api/cards").json["cards"] == {})
    check("before saving, no dish photo is served",
          waiter_c.get("/restaurant/pos/api/dish-photo/%d" % rid["Fettuccine Bolognese"]).status_code == 404)

    def form(over=None):
        data = {"csrf_token": csrf, "recipe_id": [str(v) for v in rid.values()]}
        picks = {rid["Fettuccine Bolognese"]: ["IBOLO"], rid["Homemade Gnocchi Pesto"]: ["IGNOC"], rid["Whole Branzino"]: ["IBRAN"],
                 rid["Velvet Tomato Soup"]: [""], rid["Colosseo"]: ["IPZL", "IPZS"], rid["Homemade Meatballs"]: [""], rid["Meatballs"]: [""]}
        picks.update(over or {})
        for r, item in picks.items():
            data["item_%d" % r] = item
            if any(item):
                data["use_%d" % r] = "on"
        return data

    r = boss_c.post("/restaurant/pos/dish-links", data=form())
    check("Save all links the confirmed dishes in one go", r.status_code == 200 and "Saved: 5 Clover items now show their dish card" in r.data.decode(), r.data[:200])
    cards = waiter_c.get("/restaurant/pos/api/cards").json["cards"]
    check("the tablet gets the cards on the Clover items", set(cards) == {"IBOLO", "IGNOC", "IBRAN", "IPZL", "IPZS"}, cards)
    c = cards.get("IBOLO", {})
    check("the card carries the Training content", c.get("title") == "Fettuccine Bolognese" and c.get("photo") is True
          and c.get("selling") == ["Our most ordered pasta.", "Pairs well with a Chianti."]
          and c.get("description") == ["Fresh fettuccine with our slow-cooked meat ragu."], c)
    check("a card without content still opens (no photo, no lines)", cards.get("IGNOC", {}).get("photo") is False)
    r = waiter_c.get("/restaurant/pos/api/dish-photo/%d" % rid["Fettuccine Bolognese"])
    check("the dish photo is served to the tablet", r.status_code == 200 and r.data.startswith(b"\xff\xd8") and "max-age" in r.headers.get("Cache-Control", ""))
    with SessionFactory() as s:   # a Training photo in S3 while this server has no bucket set: no photo, no error
        s.execute(sa.insert(photos).values(recipe_id=rid["Homemade Gnocchi Pesto"], asset_uri="s3://rfone-kitchen-media-x/kitchen/g.jpg",
                                           mime_type="image/jpeg", source="Kitchen plating upload"))
        s.commit()
    cards_s3 = waiter_c.get("/restaurant/pos/api/cards").get_json()["cards"]
    check("an S3 photo without a bucket set: the card shows without photo", cards_s3.get("IGNOC", {}).get("photo") is False, cards_s3.get("IGNOC"))
    check("and its photo address answers 404", waiter_c.get("/restaurant/pos/api/dish-photo/%d" % rid["Homemade Gnocchi Pesto"]).status_code == 404)
    check("signed out: no dish photo", anon.get("/restaurant/pos/api/dish-photo/%d" % rid["Fettuccine Bolognese"]).status_code == 302)
    check("a card not linked serves no photo", waiter_c.get("/restaurant/pos/api/dish-photo/%d" % rid["Velvet Tomato Soup"]).status_code == 404)

    page = boss_c.get("/restaurant/pos/dish-links").data.decode()
    check("after saving, the dishes show as Linked", page.count('class="tag linked"') == 4)
    check("the filter counts are right", "To check (2)" in page and "Already linked (4)" in page, page[page.find("data-f="):][:300])
    check("one card on two pizza sizes", cards.get("IPZL", {}).get("recipe_id") == cards.get("IPZS", {}).get("recipe_id") == rid["Colosseo"])

    r = boss_c.post("/restaurant/pos/dish-links", data=form({rid["Velvet Tomato Soup"]: ["IBOLO"]}))
    check("one Clover item for two dishes is refused whole", "Nothing saved" in r.data.decode() and "chosen for two dishes" in r.data.decode())
    with SessionFactory() as s:
        check("after a refusal the links are unchanged", dish_cards.links(s, MD) == {"IBOLO": rid["Fettuccine Bolognese"],
              "IGNOC": rid["Homemade Gnocchi Pesto"], "IBRAN": rid["Whole Branzino"], "IPZL": rid["Colosseo"], "IPZS": rid["Colosseo"]})
    r = boss_c.post("/restaurant/pos/dish-links", data=form({rid["Homemade Gnocchi Pesto"]: [""]}))
    with SessionFactory() as s:
        check("unticking a dish removes only its card", set(dish_cards.links(s, MD)) == {"IBOLO", "IBRAN", "IPZL", "IPZS"})
        who = s.scalars(select(PosDishLink.confirmed_by_id)).all()
        check("every link records who confirmed it", who and all(x == who[0] for x in who))
    r = boss_c.post("/restaurant/pos/dish-links", data={**form(), "csrf_token": "bad"})
    check("saving needs the CSRF token", r.status_code == 400)

    # The tablet order page carries the card window and loads the cards.
    with SessionFactory() as s:
        t1 = s.scalar(select(m.PhysicalTable.id))
    wc = csrf_of(waiter_c.get("/restaurant/pos").data)
    a = waiter_c.post(f"/restaurant/pos/api/tables/{t1}/assign", data={"csrf_token": wc, "guests": "2"}).json
    page = waiter_c.get(a["url"]).data.decode()
    check("the order page has the dish card window", 'id="m-card"' in page and "loadCards()" in page and 'id="mc-listen"' in page)
    lines = [{"item_id": "IBOLO", "modifier_ids": [], "note": "", "pivot": 1}]
    o = waiter_c.post(f"/restaurant/pos/api/assignments/{a['assignment_id']}/submit",
                      data={"csrf_token": wc, "payload": json.dumps(lines), "submission_key": "card-1"}).json["order"]
    sim = clover_pos.client_for(MD, database_url=os.environ["RFONE_DATABASE_URL"])
    ids = [(li.get("item") or {}).get("id") for li in sim.orders[o["clover_order_id"]]["lineItems"]["elements"]]
    check("a dish chosen from its card goes into Clover as that Clover item", o["order_state"] == "CREATED" and ids == ["IBOLO"], ids)

    print(f"{len(passed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    code = main()
    try:
        os.remove(_DB)
    except OSError:
        pass
    sys.exit(code)
