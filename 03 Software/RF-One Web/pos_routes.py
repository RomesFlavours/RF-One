"""RF-One Web — Restaurant > POS Mount Dora (prototype, POS_MD_PROTOTYPE_001).

Pages (gated by `require_domain_access("POS")`):
  * /restaurant/pos                     tables of Mount Dora; tap a free table, give the guests, open the menu;
  * /restaurant/pos/table/<assignment>  menu (Clover categories left, items right), draft, send to Clover.

JSON calls (same gate, CSRF token as a form field like every POST of this app):
  * GET  /restaurant/pos/api/tables
  * POST /restaurant/pos/api/tables/<table_id>/assign        guests
  * GET  /restaurant/pos/api/catalog
  * GET  /restaurant/pos/api/assignments/<id>/order
  * POST /restaurant/pos/api/assignments/<id>/submit         payload (JSON draft), submission_key
  * POST /restaurant/pos/api/assignments/<id>/release        give back a table, only before any send
  * POST /restaurant/pos/api/assignments/<id>/print          retry the print only
  * POST /restaurant/pos/api/assignments/<id>/print-status   read the print request back
  * POST /restaurant/pos/api/assignments/<id>/add            Add to order: a later round onto the same Clover order
  * POST /restaurant/pos/api/assignments/<id>/round-print    retry the print of one round
  * POST /restaurant/pos/api/assignments/<id>/close          Close table, once Clover reports the order paid

Business rules are in `rfone_data_store.pos.service`; Clover calls in `rfone_data_store.pos.clover_pos`.
Interface language: English on the shared/AWS service, Italian when the local launcher sets
RFONE_UI_LANGUAGE=it (UI_DEVELOPMENT_LANGUAGE_001)."""
from __future__ import annotations

import json
import os

import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from datetime import timedelta

from flask import Response, abort, jsonify, make_response, redirect, render_template, request, send_file, session

from sqlalchemy import select
from rfone_data_store.pos import clover_pos, dish_cards, drafts, service, service_rules, two_bills
from rfone_data_store.pos.service import PosError, TableTaken

DOMAIN_CODE = "POS"

TEXT = {
    "en": {
        "title": "POS Mount Dora", "prototype": "Prototype", "tables": "Tables", "help_home": "How POS works",
        "free": "Free", "mine": "Yours", "guests_n": "{n} guests", "guests_q": "How many guests?",
        "confirm": "Confirm", "cancel": "Cancel", "close": "Close", "table": "Table",
        "no_tables_title": "The Mount Dora table list is missing",
        "no_tables_body": "RF-One has no tables configured for Mount Dora (Physical Tables of the location are empty) and Clover does not publish its table layout through its API. The tables used in recent Clover orders are not a complete list, so none is shown. Once the complete numbering is configured, the tables appear here.",
        "taken": "Table already assigned to {holder}.", "guests_bad": "Enter a number of guests between 1 and 40.",
        "network": "No connection. Nothing was lost: try again.",
        "categories": "Categories", "view_order": "Review order", "send": "Send to Clover",
        "note": "Note", "note_ph": "Note for the kitchen", "pivot": "Guest nbr", "add": "Add to order",
        "save": "Save", "required_n": "Required: choose at least {n}", "max_n": "Up to {n}",
        "choose_pivot": "Choose the guest number.", "group_min": "{g}: choose at least {n}.", "group_max": "{g}: at most {n}.",
        "empty_order": "The order is empty.", "edit": "Edit", "remove": "Remove", "order_title": "Order",
        "pivot_n": "Guest {n}", "unavailable": "Not available", "loading": "Loading the Clover menu…",
        "catalog_error": "The Clover menu could not be loaded.", "retry": "Try again",
        "result_title": "Clover result", "insert": "Insertion in Clover", "print": "Kitchen print",
        "st_SUBMITTING": "Sending…", "st_CREATED": "Order created", "st_UNCERTAIN": "Not confirmed yet",
        "st_FAILED": "Not created", "pr_NONE": "Not requested", "pr_SENDING": "Sending the print request…",
        "pr_REQUESTED": "Print requested", "pr_UNCERTAIN": "Print request not confirmed",
        "pr_FAILED": "Print failed", "pr_PRINTED": "Printed (confirmed by Clover)",
        "retry_send": "Check and send again", "retry_print": "Retry print only", "check_print": "Check print status",
        "uncertain_help": "Clover did not answer clearly. «Check and send again» first looks for the order on Clover and never creates a second one.",
        "requested_help": "Clover accepted the request; printing is not confirmed until Clover reports it.",
        "sent_locked": "This table's order has already been inserted in Clover.",
        "employee_SET": "Waiter set on the Clover order.", "employee_NOT_LINKED": "Your RF-One account is not linked to a Mount Dora Clover employee: the waiter is written in the order title only.",
        "employee_AMBIGUOUS": "More than one Mount Dora Clover employee is linked to you: the waiter is written in the order title only.",
        "employee_FAILED": "Clover did not accept the waiter on the order: it is written in the order title.",
        "clover_off": "Clover is not configured on this server: orders cannot be sent.",
        "card_listen": "Listen", "card_stop": "Stop", "card_add": "Add to order", "card_say": "Say to the guest",
        "card_open": "Dish card", "card_photo": "Photo",
        "kc_title": "Kitchen", "kc_ready": "{label} is ready.", "kc_ready_any": "Your order is ready.", "kc_coming": "Coming",
        "who_title": "Who's taking the order?", "who_hint": "Tap your name.",
        "not_you": "Not you? Change", "no_server": "Tap your name first.",
        "ask_each": "Ask each time", "added": "Added: {item} · {p}", "search": "Find an item",
        "no_match": "No item found.", "release": "Give table back",
        "release_q": "Give back table {table}? Nothing has been sent. The draft on this tablet is erased.",
        "order_exists": "This table has an order: it cannot be given back.", "more": "More than 12",
        "back_tables": "Tables", "order_id": "Clover order", "line_s": "lines",
        "send_more": "Send additions", "already_sent": "Already on Clover", "new_items": "New items",
        "round_n": "Addition {n}", "first_send": "First send", "round_CREATED": "Added to the Clover order", "close_table": "Close table",
        "close_q": "Close table {table}? Do it only after the guests have paid on the Clover station.",
        "not_paid": "Clover does not show this order as paid yet. Take the payment on the Clover station, then close the table.",
        "round_pending": "The last send for this table is not finished. Open «Clover result» and finish it first.",
        "order_pending": "The order of this table is not confirmed on Clover yet.",
        "order_paid": "This order is already paid on Clover: nothing can be added. Ring new items on the Clover station.",
        "clover_read": "Clover could not be read. Nothing was sent: try again.",
        "drop_rest": "Keep only what reached Clover", "dropped": "Not sent: {items}",
        "total_FAILED": "The order total on Clover will be updated by the Clover station when it opens the order.",
        "sent_more_help": "You can keep adding items. «Send additions» sends only the new ones to the same Clover order.",
        "closed_missing": "The order is no longer on Clover. The table is closed.",
        "whole_table": "Whole Table", "tap_whole": "Tap items to add to Whole Table", "tap_guest": "Tap items to add to Guest {n}",
        "qty": "QTY", "custom": "CUSTOM", "subtotal": "Subtotal", "number_guests": "Number of Guests",
        "send_n": "Send ({n})", "send_more_n": "Send additions ({n})", "send_q": "Send {n} items to the kitchen and bar?",
        "nothing_to_send": "Nothing new to send.", "only_waiting": "Only waiting items here: they go when the kitchen releases the food, or tap one and choose Send now.",
        "waiting": "Waits for kitchen release", "sent_tag": "Sent", "remove_item": "Remove",
        "void": "Void", "voided_tag": "Voided", "void_title": "Void a sent item",
        "void_help": "This takes the item off the Clover bill. Tell the kitchen or the bar too.",
        "void_reason_l": "Why", "void_r_mistake": "Entered by mistake", "void_r_changed": "Guest changed their mind",
        "void_r_kitchen": "Kitchen or bar can't make it", "void_r_problem": "Problem with the dish",
        "void_code": "Manager passcode", "void_go": "Void this item", "void_done": "Voided: {item}. Tell the kitchen or the bar.",
        "void_reason": "Choose why first.", "void_unknown": "This item was not found on the order. Reload the page.",
        "void_missing": "This item is not on the Clover order as it was sent. Void it on the Clover station.",
        "void_paid": "This bill already has a payment. Refund it on the Clover station.",
        "void_refused": "Clover did not take the item off. Try again, or void it on the Clover station.",
        "void_unclear": "Clover gave no clear answer. Tap Void again: it finishes this same void.",
        "void_total": "Voided, but Clover did not take the new total. Tap Void again to fix the total.", "modifiers": "Modifiers", "custom_mod": "Custom Modifier",
        "price": "Price", "quantity": "Quantity", "delete": "Delete", "done": "Done", "line_total": "Total",
        "wait_release": "Wait until the kitchen releases the food", "send_with_order": "Send with the order",
        "guest_of_line": "Guest", "left_m": "{m}m left", "late_m": "{m}m late", "released": "Released", "open_m": "{m}m",
        "released_waiting": "Kitchen released the food. Waiting: {items}.", "send_waiting": "Send now",
        "rules_link": "Rules of service", "rules_title": "Rules of service · Mount Dora",
        "rules_intro": "What the tablet does with each Clover category, and the standard time to release an order. The countdown on the tablet starts when the order is sent: the longest preparation time among its dishes (or the standard minutes), plus the extra seconds for every further dish. With no minutes set there is no countdown.",
        "rules_standard": "Standard minutes to release an order", "rules_extra": "Extra seconds for every further dish",
        "rules_cat": "Category", "rules_items": "Items", "rules_timing": "What happens", "rules_minutes": "Preparation minutes",
        "timing_KITCHEN": "Kitchen, with the order", "timing_AFTER_RELEASE": "Waits until the kitchen releases the food",
        "timing_BAR": "Bar (not in the countdown)", "rules_save": "Save the rules", "rules_saved": "Saved. The tablets use the new rules from the next item they add.",
        "rules_bad": "Nothing saved: check {what} (minutes 0 to 180, seconds 0 to 900).", "rules_default": "not saved yet", "taken_short": "Another server",
        "tab_setup_title": "Set up this tablet", "tab_setup_intro": "Do this once on each server tablet. After that the tablet stays ready for a year: servers choose the restaurant and tap their name, with no RF-One sign-in.",
        "tab_setup_go": "Make this a server tablet", "tab_setup_admin": "Only an RF-One administrator can set up a tablet.",
        "tab_setup_wp": "Winter Park: not on tablets yet", "pc_title": "Manager passcode", "pc_intro": "This tablet is signed out. A manager types the tablet passcode to put it back in service. Servers then choose the restaurant and tap their name as usual.", "pc_label": "Tablet passcode", "pc_go": "Put this tablet back in service", "pc_wrong": "That passcode is not right.", "pc_wait": "Too many wrong tries. Wait 15 minutes and try again.", "pc_none": "No tablet passcode has been set yet. An RF-One administrator sets it on the Set up this tablet page.", "pc_set_title": "Manager passcode for the tablets", "pc_set_intro": "When a tablet gets signed out, a manager types this passcode on the tablet to put it back in service. It is the same passcode for every tablet. Changing it does not sign out the tablets already in service.", "pc_set_new": "New passcode", "pc_set_again": "Type it again", "pc_set_go": "Save the passcode", "pc_set_short": "The passcode needs at least 6 characters.", "pc_set_mismatch": "The two passcodes are not the same.", "pc_set_done": "Saved. Managers can now use the new passcode.", "pc_set_state_on": "A passcode is set.", "pc_set_state_off": "No passcode is set yet.", "pc_link": "Server tablet signed out? Manager passcode", "kc_brand": "Kitchen Call", "kc_tag": "Rome's Flavours · RF One",
        "kc_pick_place": "Restaurant", "kc_pick_name": "Your name", "kc_ready_state": "Ready",
        "kc_test": "Test beep", "kc_change": "Change name", "kc_off": "Off shift", "kc_new": "Tables",
        "kc_table": "Table", "kc_drinks": "Drinks", "kc_is_ready": "is ready", "sent_back": "Sent. Back to your tables…",
        "kc_sound_off": "Tap the screen once to turn the sound back on.",
        "bills_unread": "Clover could not be read to check for a bill already open on this table. Nothing was sent: try again.",
        "bills_choose": "This table already has more than one open bill on the Clover station. Choose the bill for these items, or ring them on the Clover station.",
        "bills_changed": "That bill is no longer open on Clover. Nothing was sent: send again.",
        "bill_pick": "Add to", "attached_to": "Added to the bill already open on Clover: {bill}. One bill for this table.",
        "other_bills": "Careful: table {table} also has a bill typed on the Clover station ({bills}). The guests must pay only one. Tell a manager now.",
        "held_tag": "Waiting · on the bill", "waiting_n": "{n} waiting",
        "free_table": "Free this table", "free_title": "Free table {table}", "free_who": "Taken by {holder}.",
        "free_paid": "Paid on Clover.", "free_unpaid": "This bill is not paid on Clover. It stays on Clover as it is.",
        "free_unknown": "Clover could not be read, so it is not known if this bill is paid. It stays on Clover as it is.",
        "free_none": "Nothing was sent to Clover for this table.",
        "free_unsent": "Never sent to the kitchen or bar. Freeing the table drops them: {items}",
        "free_help": "A manager types the manager passcode. Nothing is changed or deleted on Clover.",
        "free_go": "Free the table", "free_done": "Table {table} is free.", "not_taken": "This table is already free.",
        "paid_unsent_n": "Paid · {n} not sent",
        "two_bills_n": "{n} bills",
        "two_bills": "Second bill opened in Dining by {employee} at {time}, {total}. Move it onto one bill or delete the extra one in Clover before the guest pays.",
        "two_bills_someone": "someone",
        "paid_unsent_help": "The guests paid on Clover, but {n} item(s) were never sent to the kitchen or bar. Send them or remove them: then the table frees itself.",
        "send_q_held": "Send {n} items to the kitchen and bar? {w} waiting item(s) go on the bill now and to the kitchen when you tap Send now.",
        "only_waiting_bill": "Put {w} waiting item(s) on the bill now? They go to the kitchen when you tap Send now.",
        "fire_q": "Send now to the kitchen: {items}?", "fire_done": "Sent to the kitchen: {items}.",
        "fire_paper": "Sent to the kitchen screen, but Clover may not print the paper ticket. Tell the kitchen.",
        "held_going": "The waiting items are going on the bill now. They go to the kitchen when you tap Send now.",
        "draft_conflict": "This table was changed on another tablet. You now see the latest order.",
        "draft_offline": "No connection: what you tap in is kept on this tablet and saved as soon as the connection is back.",
    },
    "it": {
        "title": "POS Mount Dora", "prototype": "Prototipo", "tables": "Tavoli", "help_home": "Come funziona il POS",
        "free": "Libero", "mine": "Tuo", "guests_n": "{n} clienti", "guests_q": "Quanti clienti?",
        "confirm": "Conferma", "cancel": "Annulla", "close": "Chiudi", "table": "Tavolo",
        "no_tables_title": "Manca l'elenco dei tavoli di Mount Dora",
        "no_tables_body": "RF-One non ha tavoli configurati per Mount Dora (i Physical Tables della sede sono vuoti) e Clover non pubblica la piantina dei tavoli tramite API. I tavoli comparsi negli ordini Clover recenti non sono un elenco completo, quindi non ne mostro nessuno. Appena la numerazione completa è configurata, i tavoli compaiono qui.",
        "taken": "Tavolo già assegnato a {holder}.", "guests_bad": "Indica un numero di clienti tra 1 e 40.",
        "network": "Connessione assente. Non hai perso nulla: riprova.",
        "categories": "Categorie", "view_order": "Vedi comanda", "send": "Inserisci in Clover",
        "note": "Note", "note_ph": "Nota per la cucina", "pivot": "Ospite n.", "add": "Aggiungi alla comanda",
        "save": "Salva", "required_n": "Obbligatorio: almeno {n}", "max_n": "Fino a {n}",
        "choose_pivot": "Scegli il numero dell'ospite.", "group_min": "{g}: scegli almeno {n}.", "group_max": "{g}: al massimo {n}.",
        "empty_order": "La comanda è vuota.", "edit": "Modifica", "remove": "Togli", "order_title": "Comanda",
        "pivot_n": "Ospite {n}", "unavailable": "Non disponibile", "loading": "Carico il menu Clover…",
        "catalog_error": "Non riesco a caricare il menu Clover.", "retry": "Riprova",
        "result_title": "Esito Clover", "insert": "Inserimento in Clover", "print": "Stampa in cucina",
        "st_SUBMITTING": "Invio in corso…", "st_CREATED": "Ordine creato", "st_UNCERTAIN": "Non ancora confermato",
        "st_FAILED": "Non creato", "pr_NONE": "Non richiesta", "pr_SENDING": "Richiesta di stampa in corso…",
        "pr_REQUESTED": "Stampa richiesta", "pr_UNCERTAIN": "Richiesta di stampa non confermata",
        "pr_FAILED": "Stampa non riuscita", "pr_PRINTED": "Stampata (confermato da Clover)",
        "retry_send": "Verifica e reinvia", "retry_print": "Riprova solo la stampa", "check_print": "Verifica stampa",
        "uncertain_help": "Clover non ha risposto con chiarezza. «Verifica e reinvia» cerca prima l'ordine su Clover e non ne crea mai un secondo.",
        "requested_help": "Clover ha accettato la richiesta; la stampa non è confermata finché Clover non lo comunica.",
        "sent_locked": "La comanda di questo tavolo è già stata inserita in Clover.",
        "employee_SET": "Cameriere associato all'ordine Clover.", "employee_NOT_LINKED": "Il tuo account RF-One non è collegato a un dipendente Clover di Mount Dora: il cameriere è scritto solo nel titolo dell'ordine.",
        "employee_AMBIGUOUS": "Al tuo nome sono collegati più dipendenti Clover di Mount Dora: il cameriere è scritto solo nel titolo dell'ordine.",
        "employee_FAILED": "Clover non ha accettato il cameriere sull'ordine: è scritto nel titolo.",
        "clover_off": "Clover non è configurato su questo server: non si possono inviare ordini.",
        "card_listen": "Ascolta", "card_stop": "Stop", "card_add": "Aggiungi all'ordine", "card_say": "Da dire al cliente",
        "card_open": "Scheda piatto", "card_photo": "Foto",
        "kc_title": "Cucina", "kc_ready": "{label} è pronto.", "kc_ready_any": "Il tuo ordine è pronto.", "kc_coming": "Arrivo",
        "who_title": "Chi prende l'ordine?", "who_hint": "Tocca il tuo nome.",
        "not_you": "Non sei tu? Cambia", "no_server": "Prima tocca il tuo nome.",
        "ask_each": "Chiedi ogni volta", "added": "Aggiunto: {item} · {p}", "search": "Cerca un articolo",
        "no_match": "Nessun articolo trovato.", "release": "Libera il tavolo",
        "release_q": "Liberare il tavolo {table}? Non è stato inviato niente. La bozza su questo tablet viene cancellata.",
        "order_exists": "Questo tavolo ha un ordine: non si può liberare.", "more": "Più di 12",
        "back_tables": "Tavoli", "order_id": "Ordine Clover", "line_s": "righe",
        "send_more": "Invia aggiunte", "already_sent": "Già su Clover", "new_items": "Nuovi articoli",
        "round_n": "Aggiunta {n}", "first_send": "Primo invio", "round_CREATED": "Aggiunto all'ordine Clover", "close_table": "Chiudi tavolo",
        "close_q": "Chiudere il tavolo {table}? Fallo solo dopo che i clienti hanno pagato alla cassa Clover.",
        "not_paid": "Su Clover l'ordine non risulta ancora pagato. Incassa alla cassa Clover, poi chiudi il tavolo.",
        "round_pending": "L'ultimo invio di questo tavolo non è concluso. Apri «Esito Clover» e completalo prima.",
        "order_pending": "L'ordine di questo tavolo non è ancora confermato su Clover.",
        "order_paid": "Questo ordine è già pagato su Clover: non si può aggiungere niente. Batti i nuovi articoli alla cassa Clover.",
        "clover_read": "Non riesco a leggere Clover. Non è stato inviato niente: riprova.",
        "drop_rest": "Tieni solo quello arrivato su Clover", "dropped": "Non inviati: {items}",
        "total_FAILED": "Il totale dell'ordine su Clover sarà aggiornato dalla cassa Clover quando apre l'ordine.",
        "sent_more_help": "Puoi continuare ad aggiungere articoli. «Invia aggiunte» manda solo quelli nuovi allo stesso ordine Clover.",
        "closed_missing": "L'ordine non è più su Clover. Il tavolo è chiuso.",
        "whole_table": "Tutto il tavolo", "tap_whole": "Tocca gli articoli per tutto il tavolo", "tap_guest": "Tocca gli articoli per l'ospite {n}",
        "qty": "QTÀ", "custom": "ALTRO", "subtotal": "Subtotale", "number_guests": "Numero di clienti",
        "send_n": "Invia ({n})", "send_more_n": "Invia aggiunte ({n})", "send_q": "Inviare {n} articoli a cucina e bar?",
        "nothing_to_send": "Niente di nuovo da inviare.", "only_waiting": "Ci sono solo articoli in attesa: partono quando la cucina rilascia i piatti, oppure toccane uno e scegli Invia ora.",
        "waiting": "Aspetta il rilascio della cucina", "sent_tag": "Inviato", "remove_item": "Togli",
        "void": "Annulla piatto", "voided_tag": "Annullato", "void_title": "Annulla un articolo inviato",
        "void_help": "Toglie l'articolo dal conto Clover. Avvisa anche la cucina o il bar.",
        "void_reason_l": "Motivo", "void_r_mistake": "Inserito per errore", "void_r_changed": "Il cliente ha cambiato idea",
        "void_r_kitchen": "La cucina o il bar non può farlo", "void_r_problem": "Problema con il piatto",
        "void_code": "Codice del manager", "void_go": "Annulla questo articolo", "void_done": "Annullato: {item}. Avvisa la cucina o il bar.",
        "void_reason": "Scegli prima il motivo.", "void_unknown": "Articolo non trovato nell'ordine. Ricarica la pagina.",
        "void_missing": "L'articolo non è sull'ordine Clover come inviato. Annullalo alla cassa Clover.",
        "void_paid": "Questo conto ha già un pagamento. Fai il rimborso alla cassa Clover.",
        "void_refused": "Clover non ha tolto l'articolo. Riprova, o annullalo alla cassa Clover.",
        "void_unclear": "Clover non ha risposto con chiarezza. Tocca di nuovo: completa lo stesso annullamento.",
        "void_total": "Annullato, ma Clover non ha preso il nuovo totale. Tocca di nuovo per correggerlo.", "modifiers": "Modificatori", "custom_mod": "Modifica libera",
        "price": "Prezzo", "quantity": "Quantità", "delete": "Elimina", "done": "Fatto", "line_total": "Totale",
        "wait_release": "Aspetta che la cucina rilasci i piatti", "send_with_order": "Invia con l'ordine",
        "guest_of_line": "Ospite", "left_m": "mancano {m}m", "late_m": "{m}m di ritardo", "released": "Rilasciato", "open_m": "{m}m",
        "released_waiting": "La cucina ha rilasciato i piatti. In attesa: {items}.", "send_waiting": "Invia ora",
        "rules_link": "Regole del servizio", "rules_title": "Regole del servizio · Mount Dora",
        "rules_intro": "Cosa fa il tablet con ogni categoria Clover, e il tempo standard per rilasciare un ordine. Il conto alla rovescia sul tablet parte quando l'ordine è inviato: il tempo di preparazione più lungo tra i piatti (o i minuti standard), più i secondi in più per ogni piatto successivo. Senza minuti impostati non c'è conto alla rovescia.",
        "rules_standard": "Minuti standard per rilasciare un ordine", "rules_extra": "Secondi in più per ogni piatto successivo",
        "rules_cat": "Categoria", "rules_items": "Articoli", "rules_timing": "Cosa succede", "rules_minutes": "Minuti di preparazione",
        "timing_KITCHEN": "Cucina, con l'ordine", "timing_AFTER_RELEASE": "Aspetta che la cucina rilasci i piatti",
        "timing_BAR": "Bar (fuori dal conto alla rovescia)", "rules_save": "Salva le regole", "rules_saved": "Salvato. I tablet usano le nuove regole dal prossimo articolo aggiunto.",
        "rules_bad": "Non salvato: controlla {what} (minuti da 0 a 180, secondi da 0 a 900).", "rules_default": "non ancora salvato", "taken_short": "Altro cameriere",
        "tab_setup_title": "Prepara questo tablet", "tab_setup_intro": "Da fare una volta su ogni tablet dei camerieri. Poi il tablet resta pronto per un anno: i camerieri scelgono il ristorante e toccano il loro nome, senza entrare in RF-One.",
        "tab_setup_go": "Rendi questo un tablet dei camerieri", "tab_setup_admin": "Solo un amministratore RF-One può preparare un tablet.",
        "tab_setup_wp": "Winter Park: non ancora sui tablet", "pc_title": "Codice del manager", "pc_intro": "Questo tablet è uscito da RF-One. Un manager digita il codice dei tablet per rimetterlo in servizio. Poi i camerieri scelgono il ristorante e toccano il loro nome come sempre.", "pc_label": "Codice dei tablet", "pc_go": "Rimetti in servizio questo tablet", "pc_wrong": "Il codice non è giusto.", "pc_wait": "Troppi tentativi sbagliati. Aspetta 15 minuti e riprova.", "pc_none": "Il codice dei tablet non è ancora impostato. Lo imposta un amministratore RF-One nella pagina Prepara questo tablet.", "pc_set_title": "Codice del manager per i tablet", "pc_set_intro": "Quando un tablet esce da RF-One, un manager digita questo codice sul tablet per rimetterlo in servizio. È lo stesso codice per tutti i tablet. Cambiarlo non fa uscire i tablet già in servizio.", "pc_set_new": "Nuovo codice", "pc_set_again": "Ripeti il codice", "pc_set_go": "Salva il codice", "pc_set_short": "Il codice deve avere almeno 6 caratteri.", "pc_set_mismatch": "I due codici non sono uguali.", "pc_set_done": "Salvato. I manager possono usare il nuovo codice.", "pc_set_state_on": "Un codice è impostato.", "pc_set_state_off": "Nessun codice impostato.", "pc_link": "Tablet dei camerieri uscito? Codice del manager", "kc_brand": "Kitchen Call", "kc_tag": "Rome's Flavours · RF One",
        "kc_pick_place": "Ristorante", "kc_pick_name": "Il tuo nome", "kc_ready_state": "Pronto",
        "kc_test": "Prova suono", "kc_change": "Cambia nome", "kc_off": "Fine turno", "kc_new": "Tavoli",
        "kc_table": "Tavolo", "kc_drinks": "Bevande", "kc_is_ready": "è pronto", "sent_back": "Inviato. Torno ai tuoi tavoli…",
        "kc_sound_off": "Tocca lo schermo una volta per riattivare il suono.",
        "bills_unread": "Non riesco a leggere Clover per controllare se il tavolo ha già un conto aperto. Non è stato inviato nulla: riprova.",
        "bills_choose": "Questo tavolo ha già più di un conto aperto sulla cassa Clover. Scegli il conto per questi articoli, oppure battili sulla cassa Clover.",
        "bills_changed": "Quel conto non è più aperto su Clover. Non è stato inviato nulla: invia di nuovo.",
        "bill_pick": "Aggiungi a", "attached_to": "Aggiunto al conto già aperto su Clover: {bill}. Un solo conto per questo tavolo.",
        "other_bills": "Attenzione: il tavolo {table} ha anche un conto battuto sulla cassa Clover ({bills}). I clienti devono pagarne uno solo. Avvisa subito un responsabile.",
        "held_tag": "In attesa · sul conto", "waiting_n": "{n} in attesa",
        "free_table": "Libera il tavolo", "free_title": "Libera il tavolo {table}", "free_who": "Occupato da {holder}.",
        "free_paid": "Pagato su Clover.", "free_unpaid": "Questo conto non risulta pagato su Clover. Resta su Clover così com'è.",
        "free_unknown": "Non riesco a leggere Clover, quindi non so se il conto è pagato. Resta su Clover così com'è.",
        "free_none": "Per questo tavolo non è stato inviato nulla a Clover.",
        "free_unsent": "Mai inviati in cucina o al bar. Liberando il tavolo vengono tolti: {items}",
        "free_help": "Un responsabile digita il codice manager. Su Clover non viene cambiato né cancellato nulla.",
        "free_go": "Libera il tavolo", "free_done": "Il tavolo {table} è libero.", "not_taken": "Questo tavolo è già libero.",
        "paid_unsent_n": "Pagato · {n} non inviati",
        "two_bills_n": "{n} conti",
        "two_bills": "Secondo conto aperto in Dining da {employee} alle {time}, {total}. Uniscilo in un solo conto o cancella quello in più su Clover prima che il cliente paghi.",
        "two_bills_someone": "qualcuno",
        "paid_unsent_help": "I clienti hanno pagato su Clover, ma {n} articoli non sono mai stati inviati in cucina o al bar. Inviali o toglili: poi il tavolo si libera da solo.",
        "send_q_held": "Inviare {n} articoli a cucina e bar? {w} articolo/i in attesa vanno subito sul conto e in cucina quando tocchi Invia ora.",
        "only_waiting_bill": "Mettere ora sul conto {w} articolo/i in attesa? Vanno in cucina quando tocchi Invia ora.",
        "fire_q": "Inviare ora in cucina: {items}?", "fire_done": "Inviato in cucina: {items}.",
        "fire_paper": "Inviato allo schermo della cucina, ma Clover potrebbe non stampare lo scontrino. Avvisa la cucina.",
        "held_going": "Gli articoli in attesa vanno ora sul conto. Vanno in cucina quando tocchi Invia ora.",
        "draft_conflict": "Questo tavolo è stato modificato su un altro tablet. Ora vedi la comanda aggiornata.",
        "draft_offline": "Connessione assente: quello che inserisci resta su questo tablet e viene salvato appena torna la connessione.",
    },
}


def _lang() -> str:
    return "it" if os.environ.get("RFONE_UI_LANGUAGE") == "it" else "en"


# Server tablet with no RF-One sign-in (Shelbi, 15 Dec 2026): an RF-One administrator sets each tablet up once;
# from then on it is signed in as the restaurant's tablet account, which may only use the POS, for TABLET_DAYS.
# Each server carries their own tablet, so their name stays on it for the whole shift (TABLET_SHIFT) instead of
# being forgotten after 30 minutes.
TABLET_USERNAME = "pos-tablet-md"
TABLET_DISPLAY = "Server tablet · Mount Dora"
TABLET_DAYS = 365
TABLET_SHIFT = 14 * 60 * 60
# Manager passcode (Shelbi, 15 Dec 2026): when a tablet gets signed out, a manager types the tablet passcode on
# it to put it back in service, with no administrator needed. The passcode is the tablet account's password,
# stored only as a hash; an administrator sets or changes it on the setup page. A tablet account created before
# a passcode was set has a random one, which marks it as "no passcode yet". Wrong tries are limited per device
# address, like a phone lock.
PASSCODE_MIN = 6
PASSCODE_TRIES = 5
PASSCODE_LOCK = 15 * 60
NO_PASSCODE_MARK = "!nopasscode"
# Waiting items on the bill (Shelbi, 18 Dec 2026): on when RFONE_POS_HELD_ON_BILL=1. Off, they stay saved on the
# server (pos_drafts) and go on the bill when sent, as before. Switched on after one real test at Mount Dora
# proves Clover keeps a line added as "printed" off the next ticket and prints it once the mark is cleared.
HELD_ON_BILL_ENV = "RFONE_POS_HELD_ON_BILL"
FINISH_EVERY = 10          # seconds between two looks for unclear sends, per restaurant and web worker
# A table frees itself once Clover shows its bill paid (Shelbi, 18 Dec 2026): looked at from the Tables poll,
# at most every PAID_EVERY seconds per restaurant and web worker, after the answer (see service.free_if_paid).
PAID_EVERY = 10
# Two bills (Shelbi, 18 Dec 2026): a second bill opened in Clover Dining for a table open on the tablet is shown on
# every tablet. Looked at from the Tables poll and the table's own poll, at most every TWO_BILLS_EVERY seconds per
# restaurant and web worker, after the answer; Clover itself is read at most once a minute per restaurant for all
# workers (see rfone_data_store/pos/two_bills.py). RFONE_POS_TWO_BILLS_WARNING=0 switches it off.
TWO_BILLS_EVERY = 10


def held_on_bill() -> bool:
    return os.environ.get(HELD_ON_BILL_ENV, "").strip() == "1"


def register_pos_routes(app, *, SessionFactory, require_domain_access, load_current_account, require_csrf):
    # Only the tablet's session is ever permanent (every sign-in sets permanent=False), so this lifetime
    # applies to set-up tablets only.
    app.permanent_session_lifetime = timedelta(days=TABLET_DAYS)

    def is_tablet() -> bool:
        return bool(session.get("pos_tablet"))

    def texts():
        return TEXT[_lang()]

    def ui(s):
        return {"How this page works": "Come funziona questa pagina", "Close": "Chiudi"}.get(s, s) if _lang() == "it" else s

    def account_and_location(db):
        account = load_current_account(db)
        if account is None:
            abort(403)
        location = service.pos_location(db)
        if location is None:
            abort(404)
        return account, location

    def clover():
        return clover_pos.client_for(service.MOUNT_DORA_MERCHANT_ID,
                                     database_url=os.environ.get("RFONE_DATABASE_URL", ""))

    def clover_ready() -> bool:
        try:
            clover()
            return True
        except clover_pos.CloverNotConfigured:
            return False

    # Kitchen Call (Shelbi, 12 Dec): the tablet also rings when the pass calls the server whose name is
    # tapped. The website asks Kitchen Call for them, under the name Clover puts on their orders (the name
    # the Kitchen Board calls), with its own machine key; the tablet never talks to Kitchen Call itself.
    KC_LOCATION = 2   # Kitchen Call's number for Mount Dora

    def kc_settings():
        url = (os.environ.get("KITCHEN_CALL_URL") or "").strip().rstrip("/")
        key = (os.environ.get("KITCHEN_CALL_POS_TOKEN") or "").strip()
        ok_url = url.startswith("https://") or url.startswith("http://127.0.0.1:")   # 127.0.0.1: tests on this machine
        return (url, key) if ok_url and len(key) >= 32 else (None, None)

    def kc_post(path: str, payload: dict):
        url, key = kc_settings()
        if not url:
            return None
        req = urllib.request.Request(url + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-POS-Token": key})
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return json.loads(resp.read().decode() or "{}")
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return None

    def kc_name(db):
        sid = current_server()
        return service.clover_name(db, sid, service.MOUNT_DORA_MERCHANT_ID) if sid is not None else None

    @app.route("/restaurant/pos/api/kitchen-call")
    @require_domain_access(DOMAIN_CODE)
    def pos_api_kitchen_call():
        with SessionFactory() as db:
            account_and_location(db)
            name = kc_name(db)
        if not name or kc_settings()[0] is None:
            return jsonify({"ok": True, "on": False, "call": None})
        got = kc_post("/api/server/poll", {"name": name, "location": KC_LOCATION})
        if got is None:
            return jsonify({"ok": True, "on": True, "reached": False, "call": None})
        return jsonify({"ok": True, "on": True, "reached": True, "call": got.get("call")})

    @app.route("/restaurant/pos/api/kitchen-call/answer", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_kitchen_call_answer():
        require_csrf()
        with SessionFactory() as db:
            account_and_location(db)
            name = kc_name(db)
        call_id = (request.form.get("id") or "")[:40]
        if not name or not call_id:
            return error("no_server", 409)
        ok = kc_post("/api/server/answer", {"name": name, "id": call_id}) is not None
        return jsonify({"ok": ok})

    def error(code: str, status: int = 400, **extra):
        return jsonify({"ok": False, "error": code, **extra}), status

    # Tap your name (Shelbi, 10 Dec): the tablet stays signed in; the server taps their name, no PIN.
    # The name is forgotten after SERVER_IDLE (30 min) without using the POS, so the next server is asked again.
    SERVER_IDLE = 30 * 60

    def current_server():
        sid, at = session.get("pos_server"), session.get("pos_server_at", 0)
        if sid is None or time.time() - at > (TABLET_SHIFT if is_tablet() else SERVER_IDLE):
            session.pop("pos_server", None)
            return None
        if request.method == "POST" or "/api/" not in request.path:   # taps and page loads keep the name; background refreshes don't
            session["pos_server_at"] = time.time()
        return sid

    def name_needed(db, assignment_id) -> bool:
        """Refused only because no name is tapped (or it timed out) on a table a server opened."""
        a = db.get(service.PosTableAssignment, assignment_id)
        return current_server() is None and a is not None and service.assignment_server(db, a) is not None

    # ---- Dish cards (Training / Visual Menu) on the tablet ----
    @app.route("/restaurant/pos/api/cards")
    @require_domain_access(DOMAIN_CODE)
    def pos_api_cards():
        with SessionFactory() as db:
            account_and_location(db)
            return jsonify({"ok": True, "cards": dish_cards.cards(db, service.MOUNT_DORA_MERCHANT_ID, photo_ok=_photo_ok)})

    def _media_bucket() -> str:
        return (app.config.get("KITCHEN_MEDIA_BUCKET") or os.environ.get("KITCHEN_MEDIA_BUCKET") or "").strip()

    def _photo_ok(uri: str) -> bool:
        """Training's photos: in its S3 bucket (only the kitchen/ folder), or a local upload in development."""
        u = urlsplit(uri or "")
        if u.scheme == "s3":
            return bool(_media_bucket()) and u.netloc == _media_bucket() and u.path.lstrip("/").startswith("kitchen/")
        local = app.config.get("KITCHEN_PLATING_UPLOAD_DIR")
        if not local or len(u.scheme) > 1:   # a local path only ("C:" is a Windows drive, not a scheme)
            return False
        path = Path(uri).resolve()
        return path.is_relative_to(Path(local).resolve()) and path.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") and path.is_file()

    def _serve_photo(uri: str, mime: str | None):
        u = urlsplit(uri)
        if u.scheme == "s3":
            import boto3
            from botocore.exceptions import ClientError
            try:
                obj = boto3.client("s3").get_object(Bucket=u.netloc, Key=u.path.lstrip("/"))
            except ClientError:
                abort(404)
            body = obj["Body"]
            resp = Response(body.iter_chunks(chunk_size=65536), mimetype=mime or obj.get("ContentType") or "image/jpeg")
            resp.call_on_close(body.close)
        else:
            resp = send_file(Path(uri).resolve(), mimetype=mime, conditional=False)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.route("/restaurant/pos/api/dish-photo/<int:recipe_id>")
    @require_domain_access(DOMAIN_CODE)
    def pos_api_dish_photo(recipe_id: int):
        with SessionFactory() as db:
            account_and_location(db)
            photo = dish_cards.linked_photo(db, service.MOUNT_DORA_MERCHANT_ID, recipe_id)
        if photo is None or not _photo_ok(photo[0]):
            abort(404)
        resp = _serve_photo(photo[0], photo[1])
        resp.headers["Cache-Control"] = "private, max-age=3600"   # the tablet keeps dish photos for the shift
        return resp

    @app.route("/restaurant/pos/dish-links", methods=["GET", "POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_dish_links():
        """Confirm once which card goes with which Mount Dora Clover item. RF-One administrators only."""
        message, error_text = "", ""
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            if not account.is_admin:
                abort(403)
            try:
                client = clover()
                catalog = clover_pos.catalog(client, refresh=request.method == "GET" and request.args.get("refresh") == "1")
            except clover_pos.CloverNotConfigured:
                return render_template("pos_dish_links.html", rows=[], items=[], clover_ready=False,
                                       message="", error_text=texts()["clover_off"], lang=_lang(), ui=ui, t=texts())
            if request.method == "POST":
                require_csrf()
                choices = {}
                for rid in request.form.getlist("recipe_id"):
                    try:
                        rid_i = int(rid)
                    except ValueError:
                        abort(400)
                    use = request.form.get(f"use_{rid_i}") == "on"
                    choices[rid_i] = [i for i in request.form.getlist(f"item_{rid_i}") if i] if use else []
                try:
                    n = dish_cards.save_links(db, service.MOUNT_DORA_MERCHANT_ID, account.id, choices, catalog)
                    message = f"Saved: {n} Clover items now show their dish card."
                except dish_cards.LinkError as e:
                    db.rollback()
                    code = str(e)
                    error_text = ("Nothing saved: " + code[6:] + " is chosen for two dishes." if code.startswith("twice:")
                                  else "Nothing saved: the page is out of date. Reload it and try again.")
            rows = dish_cards.link_rows(db, service.MOUNT_DORA_MERCHANT_ID, catalog)
            cats = {iid: c["name"] for c in catalog["categories"] for iid in c["items"]}
            items = sorted(({"id": it["id"], "name": it["name"], "cat": cats.get(it["id"], "")}
                            for it in catalog["items"].values()), key=lambda x: (x["cat"].lower(), x["name"].lower()))
            return render_template("pos_dish_links.html", rows=rows, items=items, clover_ready=True,
                                   message=message, error_text=error_text, strong=dish_cards.STRONG,
                                   lang=_lang(), ui=ui, t=texts())

    @app.route("/restaurant/pos/api/servers")
    @require_domain_access(DOMAIN_CODE)
    def pos_api_servers():
        with SessionFactory() as db:
            account_and_location(db)
            return jsonify({"ok": True, "servers": service.pos_servers(db, service.MOUNT_DORA_MERCHANT_ID),
                            "current": current_server()})

    @app.route("/restaurant/pos/api/server", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_server():
        require_csrf()
        raw = request.form.get("employee_id", "")
        if raw == "":
            session.pop("pos_server", None)
            return jsonify({"ok": True, "current": None})
        with SessionFactory() as db:
            account_and_location(db)
            allowed = {s["employee_id"]: s["name"] for s in service.pos_servers(db, service.MOUNT_DORA_MERCHANT_ID)}
        try:
            sid = int(raw)
        except ValueError:
            return error("server")
        if sid not in allowed:
            return error("server")
        session["pos_server"], session["pos_server_at"] = sid, time.time()
        return jsonify({"ok": True, "current": sid, "name": allowed[sid]})

    wrong_tries: dict[str, list[float]] = {}

    def tablet_account(db, accounts):
        return accounts.get_account_by_username(db, TABLET_USERNAME)

    def ensure_tablet(db, accounts, passcode: str | None = None):
        tablet = tablet_account(db, accounts)
        if tablet is None:
            tablet = accounts.create_account(db, username=TABLET_USERNAME, display_name=TABLET_DISPLAY,
                                             password=secrets.token_urlsafe(32), status="ACTIVE")
            tablet.password_hash = NO_PASSCODE_MARK  # no "$": never matches any password, like the "!" of new staff accounts
            accounts.set_domain_access(db, account_id=tablet.id, domain_code=DOMAIN_CODE, enabled=True, role_code=None)
        if passcode is not None:
            from werkzeug.security import generate_password_hash
            # Written directly (not set_password): changing the passcode must not sign out the tablets in service.
            tablet.password_hash = generate_password_hash(passcode)
        db.flush()
        return tablet

    def sign_in_tablet(tablet_id, version, loc_id):
        import auth
        auth.log_in(tablet_id, version)
        session.permanent = True
        session["pos_tablet"] = loc_id

    def setup_page(location, status=200, **kw):
        from rfone_data_store import rfone_account_service as accounts
        with SessionFactory() as db:
            tablet = tablet_account(db, accounts)
            on = tablet is not None and not tablet.password_hash.startswith(NO_PASSCODE_MARK)
        return render_template("pos_tablet_setup.html", t=texts(), lang=_lang(), ui=ui, allowed=True,
                               location_name=location.name, passcode_on=on, **kw), status

    @app.route("/restaurant/pos/tablet-setup", methods=["GET", "POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_tablet_setup():
        """Once per tablet, by an RF-One administrator: the tablet becomes a server tablet. The administrator's
        own sign-in is replaced on this device by the tablet account (created the first time, POS only), kept
        for TABLET_DAYS. The same page sets the manager passcode."""
        from rfone_data_store import rfone_account_service as accounts
        with SessionFactory() as db:
            account, location = account_and_location(db)
            if not account.is_admin:
                return render_template("pos_tablet_setup.html", t=texts(), lang=_lang(), ui=ui, allowed=False), 403
        if request.method == "GET":
            return setup_page(location)
        require_csrf()
        if request.form.get("action") == "passcode":
            new, again = request.form.get("passcode", ""), request.form.get("passcode_again", "")
            if len(new.strip()) < PASSCODE_MIN:
                return setup_page(location, 400, pc_error=texts()["pc_set_short"])
            if new != again:
                return setup_page(location, 400, pc_error=texts()["pc_set_mismatch"])
            with SessionFactory() as db:
                tablet = ensure_tablet(db, accounts, passcode=new)
                if tablet.status != "ACTIVE" or tablet.is_admin:
                    abort(409)
                db.commit()
            return setup_page(location, pc_done=True)
        with SessionFactory() as db:
            tablet = ensure_tablet(db, accounts)
            db.commit()
            if tablet.status != "ACTIVE" or tablet.is_admin:
                abort(409)
            tablet_id, version, loc_id = tablet.id, tablet.session_version, location.id
        sign_in_tablet(tablet_id, version, loc_id)
        return redirect("/restaurant/pos")

    # Home-screen icon for the tablets (Shelbi, 15 Dec 2026): the Rome's Flavours logo, named Kitchen Call. Public,
    # so a signed-out tablet on the passcode screen can be added to the home screen too.
    @app.route("/restaurant/pos/manifest.webmanifest")
    def pos_manifest():
        body = {
            "name": "Kitchen Call · Rome's Flavours", "short_name": "Kitchen Call",
            "start_url": "/restaurant/pos", "scope": "/", "display": "standalone",
            "background_color": "#ffffff", "theme_color": "#ffffff",
            "icons": [
                {"src": "/static/pos/kc-icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                {"src": "/static/pos/kc-icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                {"src": "/static/pos/kc-icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
            ],
        }
        resp = make_response(json.dumps(body, ensure_ascii=False))
        resp.headers["Content-Type"] = "application/manifest+json; charset=utf-8"
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    # Short address for the tablets (Shelbi, 15 Dec 2026): rfone.romesflavours.com/tablet, in any capitals, and the
    # long address typed with capitals (tablet keyboards capitalise the first letter) both open the passcode screen.
    TABLET_SHORT = ("/tablet", "/restaurant/pos/tablet")

    @app.before_request
    def tablet_short_address():
        if request.method in ("GET", "HEAD") and request.path.lower().rstrip("/") in TABLET_SHORT \
                and request.path != "/restaurant/pos/tablet":
            return redirect("/restaurant/pos/tablet", code=302)
        return None

    @app.route("/restaurant/pos/tablet", methods=["GET", "POST"])
    def pos_tablet_passcode():
        """A signed-out tablet goes back in service with the manager passcode. No RF-One sign-in needed."""
        from rfone_data_store import rfone_account_service as accounts
        if is_tablet() and request.method == "GET":
            return redirect("/restaurant/pos")
        def page(status=200, error=None):
            return render_template("pos_tablet_passcode.html", t=texts(), lang=_lang(), ui=ui, error=error), status
        if request.method == "GET":
            return page()
        require_csrf()
        who = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr or "?")
        now = time.time()
        tries = [x for x in wrong_tries.get(who, []) if now - x < PASSCODE_LOCK]
        wrong_tries[who] = tries
        if len(tries) >= PASSCODE_TRIES:
            return page(429, texts()["pc_wait"])
        code = request.form.get("passcode", "")
        with SessionFactory() as db:
            tablet = tablet_account(db, accounts)
            location = service.pos_location(db)
            if tablet is None or tablet.password_hash.startswith(NO_PASSCODE_MARK):
                return page(400, texts()["pc_none"])
            if location is None or tablet.status != "ACTIVE" or tablet.is_admin:
                abort(409)
            if not code or not accounts.verify_password(tablet, code):
                tries.append(now)
                return page(401, texts()["pc_wrong"])
            tablet_id, version, loc_id = tablet.id, tablet.session_version, location.id
        wrong_tries.pop(who, None)
        sign_in_tablet(tablet_id, version, loc_id)
        return redirect("/restaurant/pos")

    @app.route("/restaurant/pos")
    @require_domain_access(DOMAIN_CODE)
    def pos_tables():
        with SessionFactory() as db:
            account, location = account_and_location(db)
            server = current_server()
            tables = tables_with_kitchen(db, location, account)
            two_bills_soon(db, location.id)
            servers = service.pos_servers(db, service.MOUNT_DORA_MERCHANT_ID)
            server_name = next((s["name"] for s in servers if s["employee_id"] == server), None)
            try:
                clover_pos.warm(clover())   # the menu starts loading now, so it is ready when a table opens
            except clover_pos.CloverNotConfigured:
                pass
            return render_template("pos_tables.html", t=texts(), lang=_lang(), tables=tables,
                                   user_name=server_name or account.display_name or account.username, ui=ui,
                                   servers=servers, server=server if server_name else None,
                                   ask_name=bool(servers) and not server_name,
                                   location_name=location.name, clover_ready=clover_ready(), is_admin=account.is_admin,
                                   tablet=is_tablet())

    @app.route("/restaurant/pos/table/<int:assignment_id>")
    @require_domain_access(DOMAIN_CODE)
    def pos_order_page(assignment_id: int):
        with SessionFactory() as db:
            account, location = account_and_location(db)
            try:
                a = service.assignment_for(db, assignment_id, account, server_id=current_server())
            except LookupError:
                abort(404)
            except PermissionError:
                if name_needed(db, assignment_id):
                    return redirect("/restaurant/pos")  # the name timed out: tap it again
                abort(403)
            table = db.get(service.m.PhysicalTable, a.physical_table_id)
            order = service.order_for_assignment(db, a.id)
            server = service.assignment_server(db, a)
            return render_template("pos_order.html", t=texts(), lang=_lang(), ui=ui,
                                   user_name=service.server_name(db, server) if server else (account.display_name or account.username),
                                   assignment_id=a.id, table_label=service.table_label(table), table_id=a.physical_table_id,
                                   guests=a.guest_count, order=service.order_view(order),
                                   area=(table.area or "").strip(), opened_at=service._aware(a.opened_at).isoformat(),
                                   kitchen=service_rules.kitchen_status(db, location.id, order, service_rules.load(db, location.id)),
                                   clover_ready=clover_ready(), tablet=is_tablet(),
                                   server_draft=drafts.get(db, a.id) if drafts.available(db) else None,
                                   held_on_bill=held_on_bill(),
                                   two_bills=second_bills(db, location.id).get(a.physical_table_id, []))

    finish_last: dict[int, float] = {}
    finish_running: set[int] = set()

    def finish_unclear_soon(db, location_id: int):
        """A send Clover did not answer clearly is finished by the server, without the server's tap, when any
        tablet of the restaurant next asks for its tables or its kitchen status (every 15 seconds during
        service). It runs after the answer, in its own thread, one at a time per restaurant and worker; the
        table row lock makes two workers or instances take turns on the same table."""
        now = time.time()
        if location_id in finish_running or now - finish_last.get(location_id, 0) < FINISH_EVERY:
            return
        finish_last[location_id] = now
        try:
            todo = service.unfinished(db, location_id)
        except Exception:
            db.rollback()
            return
        if not todo:
            return
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return
        finish_running.add(location_id)

        def run():
            try:
                for aid in todo:
                    with SessionFactory() as s2:
                        try:
                            step = service.finish_unclear(s2, client, aid)
                            if step:
                                app.logger.info("POS: unclear send finished by the server (table %s, %s)", aid, step)
                        except Exception as e:
                            s2.rollback()
                            app.logger.warning("POS: could not finish an unclear send (table %s): %s", aid, e)
            finally:
                finish_running.discard(location_id)

        import threading
        threading.Thread(target=run, name=f"pos-finish-{location_id}", daemon=True).start()

    paid_last: dict[int, float] = {}
    paid_running: set[int] = set()

    def free_paid_soon(db, location_id: int):
        """Tables whose bill Clover shows paid are freed for every tablet, without anyone tapping Close table. It
        runs after the answer of a Tables poll, in its own thread, at most every PAID_EVERY seconds per restaurant
        and worker. The reader's copy of the Clover orders answers first; Clover itself is asked only when that copy
        says nothing, at most once a minute per table (service.free_if_paid)."""
        now = time.time()
        if location_id in paid_running or now - paid_last.get(location_id, 0) < PAID_EVERY:
            return
        paid_last[location_id] = now
        try:
            todo = service.paid_candidates(db, location_id)
        except Exception:
            db.rollback()
            return
        if not todo:
            return
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            client = None
        paid_running.add(location_id)

        def run():
            try:
                for aid in todo:
                    with SessionFactory() as s2:
                        try:
                            done = service.free_if_paid(s2, client, aid)
                            if done:
                                app.logger.info("POS: table %s paid on Clover: %s", aid, done)
                        except Exception as e:
                            s2.rollback()
                            app.logger.warning("POS: could not look at a paid table (%s): %s", aid, e)
            finally:
                paid_running.discard(location_id)

        import threading
        threading.Thread(target=run, name=f"pos-paid-{location_id}", daemon=True).start()

    two_last: dict[int, float] = {}
    two_running: set[int] = set()

    def two_bills_soon(db, location_id: int):
        """Reads today's Clover orders for second bills, after the answer, in its own thread, at most every
        TWO_BILLS_EVERY seconds per restaurant and worker (and once a minute for all workers, two_bills.refresh)."""
        if not two_bills.enabled():
            return
        now = time.time()
        if location_id in two_running or now - two_last.get(location_id, 0) < TWO_BILLS_EVERY:
            return
        two_last[location_id] = now
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return
        two_running.add(location_id)

        def run():
            try:
                with SessionFactory() as s2:
                    try:
                        two_bills.refresh(s2, client, location_id)
                    except Exception as e:
                        s2.rollback()
                        app.logger.warning("POS: could not look for second bills: %s", e)
            finally:
                two_running.discard(location_id)

        import threading
        threading.Thread(target=run, name=f"pos-two-bills-{location_id}", daemon=True).start()

    def second_bills(db, location_id: int) -> dict:
        try:
            return two_bills.by_table(db, location_id)
        except Exception as e:
            db.rollback()
            app.logger.warning("POS: second bills not shown: %s", e)
            return {}

    def tables_with_kitchen(db, location, account):
        """The server's own tables carry their countdown and whether the kitchen released the food."""
        tables = service.list_tables(db, location.id, account.id, current_server())
        extra = second_bills(db, location.id)
        for t in tables:
            if t["state"] != "free" and extra.get(t["id"]):
                t["two_bills"] = extra[t["id"]]        # every tablet sees it, not only the table's server
        rules = None
        for t in tables:
            if t.get("assignment_id"):
                rules = rules or service_rules.load(db, location.id)
                t["kitchen"] = service_rules.kitchen_status(db, location.id, service.order_for_assignment(db, t["assignment_id"]), rules)
        return tables

    @app.route("/restaurant/pos/api/tables")
    @require_domain_access(DOMAIN_CODE)
    def pos_api_tables():
        with SessionFactory() as db:
            account, location = account_and_location(db)
            out = tables_with_kitchen(db, location, account)
            finish_unclear_soon(db, location.id)
            free_paid_soon(db, location.id)
            two_bills_soon(db, location.id)
            return jsonify({"ok": True, "tables": out})

    @app.route("/restaurant/pos/api/tables/<int:table_id>/free-check")
    @require_domain_access(DOMAIN_CODE)
    def pos_api_free_check(table_id: int):
        """What the manager sees before freeing a table. Reads only."""
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            client = None
        with SessionFactory() as db:
            _, location = account_and_location(db)
            try:
                info = service.free_check(db, client, location_id=location.id, physical_table_id=table_id)
            except PosError as e:
                db.rollback()
                return error(str(e), 409)
            info["two_bills"] = second_bills(db, location.id).get(table_id, [])
            db.rollback()
            names = {}
            if info["unsent"] and client is not None:
                try:
                    names = {k: v.get("name") for k, v in clover_pos.catalog(client)["items"].items()}
                except Exception:
                    names = {}
            for x in info["unsent"]:
                x["name"] = x["name"] or names.get(x["item_id"]) or x["item_id"]
            return jsonify({"ok": True, **info})

    @app.route("/restaurant/pos/api/tables/<int:table_id>/free", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_free(table_id: int):
        """A manager frees any table with the manager passcode. Nothing is changed or deleted on Clover."""
        require_csrf()
        with SessionFactory() as db:
            account, location = account_and_location(db)
            wrong = manager_ok(db, request.form.get("passcode", ""))
            if wrong:
                db.rollback()
                return error(wrong, 429 if wrong == "pc_wait" else 403)
            sid = current_server()
            by = (service.server_name(db, sid) if sid else (account.display_name or account.username)) + " (manager passcode)"
            bill = request.form.get("bill", "")
            bill = bill if bill in ("paid", "unpaid", "unknown", "none") else ""
            try:
                result = service.free_table(db, location_id=location.id, physical_table_id=table_id, by=by, bill=bill)
            except PosError as e:
                db.rollback()
                return error(str(e), 409)
            app.logger.info("POS: table %s freed with the manager passcode by %s (bill %s)", table_id, by, bill or "?")
            return jsonify({"ok": True, **result})

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/kitchen")
    @require_domain_access(DOMAIN_CODE)
    def pos_api_kitchen(assignment_id: int):
        with SessionFactory() as db:
            account, location = account_and_location(db)
            a = owned(db, assignment_id, account)
            order = service.order_for_assignment(db, a.id)
            out = {"ok": True, "kitchen": service_rules.kitchen_status(db, location.id, order, service_rules.load(db, location.id)),
                   "order": service.order_view(order)}
            if drafts.available(db):
                out["draft_version"] = drafts.get(db, a.id)["version"]
            out["two_bills"] = second_bills(db, location.id).get(a.physical_table_id, [])
            finish_unclear_soon(db, location.id)
            two_bills_soon(db, location.id)
            return jsonify(out)

    @app.route("/restaurant/pos/api/rules")
    @require_domain_access(DOMAIN_CODE)
    def pos_api_rules():
        """What the tablet does with each item: send it with the order, keep it until the kitchen releases
        the food, or treat it as a bar item; and its preparation minutes for the countdown."""
        with SessionFactory() as db:
            _, location = account_and_location(db)
            rules = service_rules.load(db, location.id)
        try:
            cat = clover_pos.catalog(clover())
        except clover_pos.CloverNotConfigured:
            return error("clover_off", 503)
        except Exception as e:
            app.logger.warning("POS catalog read failed: %s", e)
            return error("catalog_error", 502)
        return jsonify({"ok": True, "items": service_rules.item_rules(rules, cat),
                        "standard_minutes": rules["standard_minutes"], "extra_seconds": rules["extra_seconds"]})

    @app.route("/restaurant/pos/rules", methods=["GET", "POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_rules_page():
        """The rules of service, set once by the restaurant. RF-One administrators only."""
        message, error_text = "", ""
        with SessionFactory() as db:
            account, location = account_and_location(db)
            if not account.is_admin:
                abort(403)
            try:
                cat = clover_pos.catalog(clover())
            except clover_pos.CloverNotConfigured:
                return render_template("pos_rules.html", rows=[], rules=None, message="", t=texts(), lang=_lang(), ui=ui,
                                       error_text=texts()["clover_off"], timings=service_rules.TIMINGS)
            if request.method == "POST":
                require_csrf()
                try:
                    service_rules.save(db, location.id, account.id, request.form.to_dict(), cat)
                    message = texts()["rules_saved"]
                except ValueError as e:
                    db.rollback()
                    error_text = texts()["rules_bad"].replace("{what}", str(e))
            rules = service_rules.load(db, location.id)
            return render_template("pos_rules.html", rows=service_rules.effective(rules, cat), rules=rules,
                                   message=message, error_text=error_text, t=texts(), lang=_lang(), ui=ui,
                                   timings=service_rules.TIMINGS)

    @app.route("/restaurant/pos/api/tables/<int:table_id>/assign", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_assign(table_id: int):
        require_csrf()
        with SessionFactory() as db:
            account, location = account_and_location(db)
            server = current_server()
            if server is None and service.pos_servers(db, service.MOUNT_DORA_MERCHANT_ID):
                return error("no_server", 409)          # (with nobody listable, the signed-in account serves)
            try:
                a = service.assign_table(db, account=account, location_id=location.id,
                                         physical_table_id=table_id, guests=request.form.get("guests"),
                                         server_id=server)
            except TableTaken as e:
                return error("taken", 409, holder=e.holder)
            except PosError as e:
                return error(str(e))
            return jsonify({"ok": True, "assignment_id": a.id, "guests": a.guest_count,
                            "url": f"/restaurant/pos/table/{a.id}"})

    @app.route("/restaurant/pos/api/catalog")
    @require_domain_access(DOMAIN_CODE)
    def pos_api_catalog():
        try:
            data = clover_pos.catalog(clover(), refresh=request.args.get("refresh") == "1")
        except clover_pos.CloverNotConfigured:
            return error("clover_off", 503)
        except Exception as e:
            app.logger.warning("POS catalog read failed: %s", e)
            return error("catalog_error", 502)
        return jsonify({"ok": True, "catalog": data})

    def owned(db, assignment_id, account, lock=False):
        try:
            return service.assignment_for(db, assignment_id, account, lock=lock, server_id=current_server())
        except LookupError:
            abort(404)
        except PermissionError:
            if name_needed(db, assignment_id):
                abort(make_response(jsonify({"ok": False, "error": "no_server"}), 409))
            abort(403)

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/order")
    @require_domain_access(DOMAIN_CODE)
    def pos_api_order(assignment_id: int):
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            a = owned(db, assignment_id, account)
            return jsonify({"ok": True, "order": service.order_view(service.order_for_assignment(db, a.id))})

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/draft", methods=["GET", "POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_draft(assignment_id: int):
        """The table's draft on the server. POST saves it if nobody changed it since `base_version`; otherwise
        409 with the newer draft, which the tablet then shows."""
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            a = owned(db, assignment_id, account)
            if not drafts.available(db):
                return error("draft_off", 503)
            if request.method == "GET":
                return jsonify({"ok": True, "draft": drafts.get(db, a.id)})
            require_csrf()
            try:
                body = json.loads(request.form.get("draft") or "{}")
                base = int(request.form.get("base_version") or 0)
                return jsonify({"ok": True, "draft": drafts.save(db, a.id, body, base)})
            except drafts.DraftConflict as c:
                return jsonify({"ok": False, "error": "draft_conflict", "draft": c.draft}), 409
            except (ValueError, TypeError):
                db.rollback()
                return error("bad_payload")

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/fire", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_fire(assignment_id: int):
        """Send now: the items waiting on the bill go to the kitchen and the bar."""
        require_csrf()
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return error("clover_off", 503)
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            a = owned(db, assignment_id, account, lock=True)
            try:
                order = service.fire_held(db, client, assignment=a)
            except PosError as e:
                db.rollback()
                return error(str(e), 409)
            return jsonify({"ok": True, "order": service.order_view(order)})

    def uid_list(name: str) -> list[str]:
        try:
            v = json.loads(request.form.get(name) or "[]")
        except ValueError:
            return []
        return [str(x)[:64] for x in v][:200] if isinstance(v, list) else []

    def hold_later(db, assignment_id: int, key: str, uids: list[str]) -> bool:
        """After a send, the items set to wait go on the same bill as a held round, in the background: the
        server's answer does not wait for them (Shelbi, 18 Dec 2026: seven servers at once). The lines come from
        the server's draft by uid, so a repeated tap never adds a dessert twice. Until Clover has them they stay
        in the draft (the badge counts them, any tablet sees them); an unclear answer is finished by the
        finisher with the round's own key."""
        if not held_on_bill() or not uids or not drafts.available(db):
            return False             # before migration p5d120261218 they stay on the tablet, as before
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return False

        def run():
            with SessionFactory() as db:
                try:
                    a = db.scalars(select(service.PosTableAssignment).where(service.PosTableAssignment.id == assignment_id)
                                   .with_for_update().execution_options(populate_existing=True)).first()
                    order = service.order_for_assignment(db, assignment_id) if a is not None else None
                    if a is None or a.status != service.ASSIGNMENT_OPEN or order is None \
                            or order.order_state != service.ORDER_CREATED \
                            or any(r["state"] != service.ORDER_CREATED for r in (order.payload or {}).get("rounds") or []
                                   if r.get("key") != key + ":held"):
                        db.rollback()
                        return
                    started = service.round_for_key(order, key + ":held")
                    if started is not None:
                        lines, used = started["lines"], started.get("uids")
                    else:
                        raw, used = service.held_to_put(db, a, uids)
                        if not raw:
                            db.rollback()
                            return
                        cat = clover_pos.catalog(client)
                        lines = service_rules.tag_lines(service.validate_lines(cat, raw, a.guest_count),
                                                        service_rules.load(db, a.location_id), cat)
                    service.add_round(db, client, assignment=a, lines=lines, submission_key=key + ":held", held=True, uids=used)
                except Exception as e:                      # the lines stay in the draft: nothing is lost
                    db.rollback()
                    app.logger.warning("POS: waiting items not put on the bill (table %s): %s", assignment_id, e)

        import threading
        threading.Thread(target=run, name=f"pos-hold-{assignment_id}", daemon=True).start()
        return True

    def send_reply(db, assignment_id, order, **extra):
        out = {"ok": True, "order": service.order_view(order), **extra}
        if drafts.available(db):
            out["draft"] = drafts.get(db, assignment_id)
        return jsonify(out)

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/release", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_release(assignment_id: int):
        require_csrf()
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            a = owned(db, assignment_id, account, lock=True)     # serializes with a send on this table
            try:
                service.release_table(db, assignment=a)
            except PosError as e:
                db.rollback()
                return error(str(e), 409)
            return jsonify({"ok": True})

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/submit", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_submit(assignment_id: int):
        require_csrf()
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return error("clover_off", 503)
        try:
            draft = json.loads(request.form.get("payload") or "[]")
        except ValueError:
            return error("bad_payload")
        key = request.form.get("submission_key", "")
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            a = owned(db, assignment_id, account, lock=True)     # serializes taps on this table
            existing = service.order_for_assignment(db, a.id)
            lines = []
            if existing is None or existing.order_state == service.ORDER_FAILED:
                try:
                    cat = clover_pos.catalog(client)
                    lines = service_rules.tag_lines(service.validate_lines(cat, draft, a.guest_count),
                                                    service_rules.load(db, a.location_id), cat)
                except PosError as e:
                    db.rollback()
                    return error("invalid_draft", detail=str(e))
                except Exception as e:
                    db.rollback()
                    app.logger.warning("POS catalog read failed: %s", e)
                    return error("catalog_error", 502)
            elif existing.order_state in (service.ORDER_UNCERTAIN, service.ORDER_SUBMITTING):
                lines = (existing.payload or {}).get("lines") or []
            table = service.table_label(db.get(service.m.PhysicalTable, a.physical_table_id))
            order = service.submit(db, client, assignment=a, account=account, lines=lines,
                                   submission_key=key, table=table,
                                   attach_to=request.form.get("attach_to", "")[:32], uids=uid_list("uids"))
            extra = {}
            if order.order_state == service.ORDER_CREATED and hold_later(db, assignment_id, key, uid_list("held_uids")):
                extra["held_pending"] = True
            return send_reply(db, assignment_id, order, **extra)

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/print", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_print(assignment_id: int):
        require_csrf()
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return error("clover_off", 503)
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            a = owned(db, assignment_id, account)
            order = service.order_for_assignment(db, a.id)
            if order is None or order.order_state != service.ORDER_CREATED:
                return error("no_order", 409)
            order = service.request_print(db, client, order, retry=True)
            return jsonify({"ok": True, "order": service.order_view(order)})

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/print-status", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_print_status(assignment_id: int):
        require_csrf()
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return error("clover_off", 503)
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            a = owned(db, assignment_id, account)
            order = service.order_for_assignment(db, a.id)
            if order is None:
                return error("no_order", 409)
            return jsonify({"ok": True, "order": service.order_view(service.refresh_print(db, client, order))})

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/add", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_add(assignment_id: int):
        require_csrf()
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return error("clover_off", 503)
        try:
            draft = json.loads(request.form.get("payload") or "[]")
        except ValueError:
            return error("bad_payload")
        key = request.form.get("submission_key", "")
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            a = owned(db, assignment_id, account, lock=True)     # one send per table at a time
            order = service.order_for_assignment(db, a.id)
            if order is None or order.order_state != service.ORDER_CREATED:
                db.rollback()
                return error("no_order", 409)
            started = service.round_for_key(order, key)
            held_uids = uid_list("held_uids")
            if held_uids and not draft and started is None:
                # Only waiting items: they go on the bill, nothing goes to the kitchen now.
                db.commit()
                return send_reply(db, assignment_id, order, held_pending=hold_later(db, assignment_id, key, held_uids))
            if started is not None and (started["state"] != service.ORDER_FAILED or any(started["line_ids"]) or not draft):
                lines = started["lines"]           # a retry re-sends what was started, never a changed draft
            else:
                try:
                    cat = clover_pos.catalog(client)
                    lines = service_rules.tag_lines(service.validate_lines(cat, draft, a.guest_count),
                                                    service_rules.load(db, a.location_id), cat)
                except PosError as e:
                    db.rollback()
                    return error("invalid_draft", detail=str(e))
                except Exception as e:
                    db.rollback()
                    app.logger.warning("POS catalog read failed: %s", e)
                    return error("catalog_error", 502)
            try:
                order = service.add_round(db, client, assignment=a, lines=lines, submission_key=key,
                                          drop_rest=request.form.get("drop_rest") == "1", uids=uid_list("uids"))
            except PosError as e:
                db.rollback()
                return error(str(e), 409)
            extra = {}
            r = service.round_for_key(order, key)
            if r is not None and r["state"] == service.ORDER_CREATED and hold_later(db, assignment_id, key, held_uids):
                extra["held_pending"] = True
            return send_reply(db, assignment_id, order, **extra)

    def manager_ok(db, code: str) -> str | None:
        """None when `code` is the manager passcode, else the error to show. Wrong tries count together with
        the ones of the passcode page, per device address."""
        from rfone_data_store import rfone_account_service as accounts
        who = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr or "?")
        now = time.time()
        tries = [x for x in wrong_tries.get(who, []) if now - x < PASSCODE_LOCK]
        wrong_tries[who] = tries
        if len(tries) >= PASSCODE_TRIES:
            return "pc_wait"
        tablet = tablet_account(db, accounts)
        if tablet is None or tablet.password_hash.startswith(NO_PASSCODE_MARK):
            return "pc_none"
        if not code or tablet.status != "ACTIVE" or not accounts.verify_password(tablet, code):
            tries.append(now)
            return "pc_wrong"
        wrong_tries.pop(who, None)
        return None

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/void", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_void(assignment_id: int):
        """One sent item off the Clover order, with the manager passcode."""
        require_csrf()
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return error("clover_off", 503)
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            owned(db, assignment_id, account)
            wrong = manager_ok(db, request.form.get("passcode", ""))
            if wrong:
                db.rollback()
                return error(wrong, 429 if wrong == "pc_wait" else 403)
            a = owned(db, assignment_id, account, lock=True)     # serializes with a send on this table
            sid = service.assignment_server(db, a)
            by = service.server_name(db, sid) if sid else (account.display_name or account.username)
            try:
                order = service.void_line(db, client, assignment=a, ref=request.form.get("ref", ""),
                                          reason=request.form.get("reason", ""), by=by)
            except PosError as e:
                db.rollback()
                return error(str(e), 409)
            app.logger.info("POS void: assignment %s, item %s", assignment_id, request.form.get("ref", "")[:12])
            return jsonify({"ok": True, "order": service.order_view(order)})

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/round-print", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_round_print(assignment_id: int):
        require_csrf()
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return error("clover_off", 503)
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            a = owned(db, assignment_id, account, lock=True)
            order = service.order_for_assignment(db, a.id)
            try:
                n = int(request.form.get("n") or 0)
                order = service.request_round_print(db, client, order, n, retry=True) if order else None
            except (PosError, ValueError):
                order = None
            if order is None:
                db.rollback()
                return error("no_round", 409)
            return jsonify({"ok": True, "order": service.order_view(order)})

    @app.route("/restaurant/pos/api/assignments/<int:assignment_id>/close", methods=["POST"])
    @require_domain_access(DOMAIN_CODE)
    def pos_api_close(assignment_id: int):
        require_csrf()
        try:
            client = clover()
        except clover_pos.CloverNotConfigured:
            return error("clover_off", 503)
        with SessionFactory() as db:
            account, _ = account_and_location(db)
            a = owned(db, assignment_id, account, lock=True)     # serializes with a send on this table
            try:
                result = service.close_table(db, client, assignment=a)
            except PosError as e:
                db.rollback()
                return error(str(e), 409)
            return jsonify({"ok": True, **result})
