"""RFBank regression check: WHO proposals from stable ACH origin, READ ONLY.

Run from Sviluppo: .\\runtime\\python.exe -B .\\verifica_who_merchant_20261224.py
Does not connect to AWS, import bank data, or modify the SQLite DB.
"""
from __future__ import annotations
import ast
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
import sqlite3

ROOT = Path(__file__).resolve().parent
MODULE = ROOT / 'app' / 'RF-One Web' / 'bank_movements.py'
DB = ROOT / 'prova' / 'rfbank-demo.sqlite3'
assert MODULE.is_file(), MODULE
assert DB.is_file(), DB
source = MODULE.read_text(encoding='utf8')
module = ast.parse(source)
funcs = [n for n in module.body if isinstance(n, ast.FunctionDef) and n.name in
         ('_bank_origin_key', '_who_origin_suggestions')]
assert len(funcs) == 2, 'Missing WHO reuse functions in current Bank'
scope = {}
exec(compile(ast.Module(body=funcs, type_ignores=[]), str(MODULE), 'exec'), scope)
key = scope['_bank_origin_key']
suggest = scope['_who_origin_suggestions']

with sqlite3.connect(DB.as_uri()+'?mode=ro', uri=True) as db:
    db.row_factory = sqlite3.Row
    assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    assert not db.execute('PRAGMA foreign_key_check').fetchmany(1)
    transactions = [SimpleNamespace(**dict(r)) for r in db.execute(
        '''SELECT id,payment_instrument_id,description_original,explanation_id,amount_minor,
        accounting_status,duplicate_status,review_status FROM financial_transactions''')]
    explanations = {r['id']: SimpleNamespace(**dict(r)) for r in db.execute(
        'SELECT id,occurrence_id,decision_source,decision_status FROM bank_transaction_explanations')}
    whos = dict(db.execute("SELECT id,canonical_name FROM bank_occurrences WHERE status='ACTIVE'"))

hints = suggest(transactions, explanations, whos)
merchant = [t for t in transactions if 'MERCHANT BANKCD' in (t.description_original or '').upper()]
missing = [t for t in merchant if t.explanation_id is None]
proposed = [t for t in missing if key(t) in hints and hints[key(t)]['id'] == 156]
assert len(proposed) == len(missing), 'Not all missing merchant rows have one safe WHO candidate'
assert all(hints[key(t)]['status'] == 'PROPOSED_ONLY' for t in proposed)
foreign = SimpleNamespace(**vars(merchant[0])); foreign.payment_instrument_id = -999
assert key(foreign) not in hints, 'Cross-account false positive'
changed = SimpleNamespace(**vars(merchant[0]))
changed.description_original = changed.description_original.replace('G592126793','G592126794')
assert key(changed) not in hints, 'Changed origin must not match'

print('RFBANK WHO PROPOSALS CHECK: PASS')
print('All transactions:',len(transactions))
print('MERCHANT BANKCD:',len(merchant))
print('Missing WHO:',len(missing))
print('WHO safely proposed:',len(proposed))
print('Including negative adjustments:',sum(t.amount_minor < 0 for t in proposed))
print('NO changes to WHY, NO accounting confirmations, NO database writes.')
