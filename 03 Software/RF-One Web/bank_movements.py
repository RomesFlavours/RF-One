"""Manual classification in the isolated Bank shell. Never runs an AI job."""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import uuid
from threading import Lock

from flask import request, jsonify, render_template
from sqlalchemy import select, text, inspect
import auth
from db import SessionFactory
from rfone_data_store import models as m
from rfone_data_store.bank_reconciliation import recognition, reconciliation_status as status, row_reconciliation

URL = '/bank/movimenti'
LOCK = Lock()


def _digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def catalog(db):
    whos = {w.id:w.canonical_name for w in db.scalars(select(m.BankOccurrence)) if w.status == 'ACTIVE'}
    accounts = {a.id:a for a in db.scalars(select(m.BankAccountingClassification))}
    reasons = {}
    for reason in db.scalars(select(m.BankTransactionReason)):
        dest = accounts.get(reason.accounting_classification_id)
        if reason.status == "ACTIVE" and (dest is None or dest.is_posting_account):
            reasons[reason.id] = dict(name=reason.name, code=reason.code, what=dest.name if dest else None)
    companies = {e.id: e.name for e in db.scalars(select(m.ReportingEntity)) if e.status == 'ACTIVE'}
    return dict(who=whos, why=reasons, company=companies)


def snapshot(db):
    txns = list(db.scalars(select(m.FinancialTransaction).order_by(
        m.FinancialTransaction.posting_date.desc(), m.FinancialTransaction.id.desc())))
    details = defaultdict(list)
    sources = defaultdict(list)
    if inspect(db.connection()).has_table('bank_enrichment_links'):
        for tid, kind, detail, filename in db.execute(text('''
            SELECT l.transaction_id, f.kind, l.detail, f.filename
            FROM bank_enrichment_links l JOIN bank_enrichment_files f ON f.id=l.file_id
            ORDER BY l.transaction_id, f.id''')):
            details[tid].append(f'{detail}\nFonte: {filename}')
            sources[tid].append(kind)
    allocations = defaultdict(list)
    for a in db.scalars(select(m.BankTransactionAllocation).order_by(m.BankTransactionAllocation.id)):
        allocations[a.financial_transaction_id].append(a)
    accounts = {i.id: i for i in db.scalars(select(m.PaymentInstrument))}
    defaults = row_reconciliation.for_whom_values(db, txns, accounts, allocations)
    files = dict(db.execute(text('select id,original_file_name from bank_import_batches')).all())
    names = dict(db.execute(text('select id,canonical_name from bank_occurrences')).all())
    companies = dict(db.execute(text('select id,name from reporting_entities')).all())
    explanations = {e.id:e for e in db.scalars(select(m.BankTransactionExplanation).where(
        m.BankTransactionExplanation.id.in_(select(m.FinancialTransaction.explanation_id))))}
    cats = catalog(db)
    rows = []
    for t in txns:
        i, e = accounts[t.payment_instrument_id], explanations.get(t.explanation_id)
        assigned = allocations[t.id]
        cid = assigned[0].reporting_entity_id if len(assigned)==1 else None
        who = e.occurrence_id if e else None
        why = e.transaction_reason_id if e else None
        state = status.status_of(t,e,assigned)
        locked = None
        if state != status.NEEDS_REVIEW:
            locked = 'Già confermato o riconciliato'
        elif t.accounting_status!='CANONICAL' or t.duplicate_status=='CONFIRMED_DUPLICATE':
            locked = 'Duplicato o movimento non canonico'
        elif len(assigned)>1 or any(a.status==m.ALLOCATION_COMPLETE or a.transaction_reason_id for a in assigned):
            locked = 'Ripartizione esistente'
        elif e and e.accounting_destination_source=='TRANSACTION':
            locked = 'Destinazione contabile specifica'
        elif (who and who not in cats['who']) or (why and why not in cats['why']):
            locked = 'Voce storica di catalogo'
        elif t.review_status=='ACCEPTED':
            locked = 'Movimento già accettato'
        confirmed = state in status.EXPORTABLE
        label = ('Riconciliato' if confirmed else 'Da verificare' if locked else
                 'Da identificare' if not who else 'Manca WHY' if not why else
                 'Manca società' if not cid else 'Manca WHAT' if not e.accounting_classification_id else 'Classificato')
        rows.append(dict(id=t.id,date=str(t.posting_date or t.transaction_date or ''),account=i.display_name,
            accountId=i.id, currency=i.currency, description=t.description_original or '',amount=t.amount_minor,
            memo=t.source_memo,extra='\n'.join(details[t.id]) or None,enrichers=sources[t.id],batchId=t.import_batch_id,reference=t.reference or t.external_transaction_id,
            file=files.get(t.import_batch_id),line=t.source_row_number,whoId=who,whyId=why,companyId=cid,
            who=names.get(who),why=e.transaction_reason_name_snapshot if why else None,
            what=e.accounting_classification_name_snapshot if e else None,
            company=companies.get(cid) if len(assigned)<2 else 'Più società / ripartizioni',
            suggestion=companies.get(defaults[t.id]['default_for_whom']) if not assigned else None,
            state=label,locked=locked,origin=e.decision_source if e else None,
            assigned=bool(e),reviewed=t.review_status=="REVIEWED",
            version=[t.explanation_id, [a.id for a in assigned]]))
    return dict(rows=rows,catalog=cats,version=_digest([rows,cats]))


def save(db, payload, operator):
    if payload.get('action') not in (None, 'reconcile'):
        raise ValueError('Azione sconosciuta.')
    ids = payload.get('ids')
    if not isinstance(ids,list) or not ids or any(type(n)!=int for n in ids) or len(ids)!=len(set(ids)):
        raise ValueError('Selezione vuota o duplicata.')
    if payload.get('action') == 'reconcile':
        if len(ids)!=1 or payload.get('checked') is not True or payload.get('edits'):
            raise ValueError('Verifica un solo movimento alla volta.')
        data = snapshot(db)
        r = next((x for x in data['rows'] if x['id']==ids[0]),None)
        if (data['version']!=payload.get('version') or not r or r['locked']
                or r['state']!='Classificato' or not r['what'] or not r['companyId']):
            raise ValueError('Movimento cambiato, protetto o incompleto. Aggiorna e verifica i dati.')
        reason=db.get(m.BankTransactionReason,r['whyId'])
        dest=db.get(m.BankAccountingClassification,reason.accounting_classification_id)
        if not dest or dest.name!=r['what']:
            raise ValueError('Destinazione cambiata. Verifica il catalogo.')
        row_reconciliation.save_row(db,transaction_id=r['id'],occurrence_id=r['whoId'],
            reason_id=r['whyId'],destination_id=dest.id,reporting_entity_id=r['companyId'],
            account_id=operator)
        if row_reconciliation._status(db,db.get(m.FinancialTransaction,r['id']))!=status.CONFIRMED:
            raise ValueError('Riconciliazione non completata. Nessun dato modificato.')
        return dict(saved=1,reconciled=True)
    edits = payload.get('edits')
    if not isinstance(edits,dict) or not edits or not edits.keys() <= {'who','why','company'}:
        raise ValueError('Scegli almeno un valore.')
    note = payload.get('note','')
    if not isinstance(note,str) or len(note)>500:
        raise ValueError('La nota può contenere fino a 500 caratteri.')
    data = snapshot(db)
    if data['version']!=payload.get('version'):
        raise ValueError('I movimenti o i cataloghi sono cambiati. Aggiorna la pagina e ricontrolla la selezione.')
    for key,value in edits.items():
        if type(value)!=int or value not in data['catalog'][key]:
            raise ValueError('Valore assente o non utilizzabile nel catalogo.')
    rows = {r['id']:r for r in data['rows']}
    changes = []
    for tid in ids:
        r = rows.get(tid)
        if not r or r['locked']:
            raise ValueError(f'#{tid} non modificabile. Nessuna modifica salvata.')
        before = {k:r[k+'Id'] for k in ('who','why','company')}
        delta = {k:v for k,v in edits.items() if before[k]!=v}
        if not delta:
            continue
        if r['reviewed'] and any(k in delta for k in ('who','why')):
            raise ValueError(f'#{tid} ha una decisione umana già esaminata. Puoi completare solo la società.')
        if 'company' in delta and before['company']:
            raise ValueError(f'#{tid} ha già una società. Usa la revisione Bank.')
        if any(before[k] for k in delta) and (len(ids)>1 or payload.get('replace') is not True):
            raise ValueError(f'#{tid} ha già un valore. Correggilo singolarmente.')
        desc = r['description'].upper()
        if 'who' in delta and 'ADP WAGE' in desc:
            raise ValueError(f'#{tid} è un gruppo paghe ADP. Verifica i singoli pagamenti.')
        if 'who' in delta and 'PAYPAL' in desc and 'PAYPAL' in data['catalog']['who'][delta['who']].upper():
            raise ValueError(f'#{tid} richiede il beneficiario effettivo del pagamento PayPal.')
        changes.append((tid,before,delta))
    if not changes:
        raise ValueError('Tutti i valori selezionati sono già presenti.')
    batch = uuid.uuid4().hex
    message = f'Movimenti · {batch} · {note.strip()}'
    for tid, before, delta in changes:
        after = before | delta
        if 'who' in delta or 'why' in delta:
            # Record an editable proposal. Only the separate confirmation may accept a row.
            recognition._create_decision_row(db, db.get(m.FinancialTransaction,tid),
                occurrence_id=after['who'],transaction_reason_id=after['why'],
                decision_source='HUMAN',decision_status='NEEDS_HUMAN_REVIEW',
                confidence=None,explanation_notes=message,confirmed_by_account_id=operator)
        if 'company' in delta:
            row_reconciliation.set_for_whom(db,transaction_id=tid,
                reporting_entity_id=after['company'],account_id=operator)
    db.execute(text("CREATE TABLE IF NOT EXISTS bank_movement_log (batch TEXT PRIMARY KEY, operator INTEGER, payload TEXT NOT NULL)"))
    db.execute(text("INSERT INTO bank_movement_log(batch,operator,payload) VALUES (:batch,:operator,:payload)"),
               dict(batch=batch,operator=operator,payload=json.dumps(dict(
                   note=note,changes=changes,at=datetime.now(timezone.utc).isoformat()))))
    return dict(saved=len(changes),batch=batch)


def page():
    return render_template('bank_movements.html', token=auth.get_csrf_token())


def install(app,gate,current_account):
    @app.get(URL)
    @gate
    def movements():
        return page()

    @app.get(URL+'/data')
    @gate
    def movement_data():
        with SessionFactory() as db:
            result = jsonify(snapshot(db))
            result.headers["Cache-Control"] = "no-store"
            return result

    @app.post(URL+'/save')
    @gate
    def movement_save():
        auth.require_csrf()
        if not LOCK.acquire(False):
            return jsonify(error='Studio o importazione in corso. Riprova tra poco.'),409
        try:
            payload = json.loads(request.form.get('data','{}'))
            if not isinstance(payload,dict):
                raise ValueError('Richiesta non valida.')
            with SessionFactory() as db, db.begin():
                if db.get_bind().dialect.name == "sqlite":
                    db.execute(text("UPDATE financial_transactions SET id=id WHERE 0"))
                result = save(db,payload,current_account(db).id)
            return jsonify(result)
        except ValueError as exc:
            return jsonify(error=str(exc)),409
        except Exception:
            app.logger.exception('Errore classificazione manuale')
            return jsonify(error='Nessuna modifica salvata. Verifica la selezione e riprova.'),500
        finally:
            LOCK.release()
