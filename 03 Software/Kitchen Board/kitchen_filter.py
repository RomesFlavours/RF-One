"""Kitchen visibility is based on Clover categories, never product-name guesses."""
import re
from sqlalchemy import select
from rfone_data_store import models as m


def is_beverage(categories):
    for category in categories:
        name = ' '.join(category.casefold().replace('-', ' ').split())
        if name in {'drink', 'drinks', 'beverage', 'beverages', 'beer', 'beers',
                    'wine', 'wines', 'cocktail', 'cocktails', 'spirits',
                    'coffee milk tea'} or name.startswith('wine ') or name.endswith(' wines'):
            # ' wines': Mount Dora's 'BBC Wines' bottles belong to the bar, as on the server tablet (15 Dec 2026).
            return True
        # KITCHEN_NOT_FOOD_CATEGORY_001: Clover's 'Various' holds only cork fees, gift
        # certificates, reservation charges and wine pairings at both restaurants (27 Nov 2026).
        if name in NOT_FOR_KITCHEN:
            return True
    return False


NOT_FOR_KITCHEN = {'various'}


def categories_by_line(db, location_id, order_ids):
    rows = db.execute(select(m.OrderItem.source_line_item_id, m.Category.name)
        .join(m.Order, m.Order.id == m.OrderItem.order_id)
        .join(m.ItemCategory, m.ItemCategory.item_id == m.OrderItem.item_id)
        .join(m.Category, m.Category.id == m.ItemCategory.category_id)
        .where(m.Order.location_id == location_id, m.Order.source_order_id.in_(order_ids)))
    result = {}
    for line_id, category in rows:
        result.setdefault(line_id, []).append(category)
    return result


def timing_by_line(db, location_id, order_ids):
    rows=db.execute(select(m.OrderItem.source_line_item_id, m.OrderItemModifier.name_raw)
        .join(m.Order, m.Order.id==m.OrderItem.order_id)
        .join(m.OrderItemModifier,m.OrderItemModifier.order_item_id==m.OrderItem.id)
        .join(m.Modifier,m.Modifier.id==m.OrderItemModifier.modifier_id)
        .join(m.ModifierGroup,m.ModifierGroup.id==m.Modifier.modifier_group_id)
        .where(m.Order.location_id==location_id,m.Order.source_order_id.in_(order_ids),
               m.ModifierGroup.name=='When Serve'))
    result={}
    for line_id,name in rows:
        if name and name not in result.setdefault(line_id,[]): result[line_id].append(name)
    return result


# Only words the server actually typed in a note or modifier. This highlights
# the line for the cook; it never decides what is safe to serve.
ALLERGY_WORDS = re.compile(r"\b(allerg\w*|anaphyla\w*|epipen|celiac|coeliac|gluten|peanuts?|tree ?nuts?|nuts?|"
                           r"shellfish|crustaceans?|dairy|lactose|sesame|soy|eggs? allergy)\b", re.I)


def mentions_allergy(*texts):
    return any(ALLERGY_WORDS.search(text or '') for text in texts)


# The server tablet signs its Clover orders "RF1-POS-459E9393FC · Anna F. · Table In 01": our own
# reference, nothing for a cook or a bartender (Shelbi, 16 Dec 2026). Anything typed after it stays.
TABLET_NOTE = re.compile(r'^RF1-POS-[0-9A-F]+(?: · [^·\n]*)? · Table [^·\n]*(?:\n|$)')


def shown_note(note):
    return TABLET_NOTE.sub('', note).strip() or None if note else note


def kitchen_payload(payload, category_lookup, timing_lookup=None, bar=False):
    # The bar ticket holds only drinks already (chosen when it was read); nothing is filtered.
    lines = [{**line, 'service_timing':
        (timing_lookup or {}).get(line.get('id'),line.get('service_timing',[]))}
        for line in payload.get('lines', [])
        if bar or not is_beverage(category_lookup.get(line.get('id'), line.get('categories', [])))]
    for line in lines:
        line['allergy'] = mentions_allergy(line.get('note'), *(line.get('modifiers') or []))
    note = shown_note(payload.get('note'))
    note_allergy = mentions_allergy(note)
    return {**payload, 'note': note, 'lines': lines, 'note_allergy': note_allergy,
            'allergy': note_allergy or any(l['allergy'] for l in lines)}
