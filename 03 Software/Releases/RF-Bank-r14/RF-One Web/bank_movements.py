"""Manual classification in the isolated Bank shell. Never runs an AI job."""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import re
import uuid
from threading import Lock

from flask import request, jsonify, render_template, redirect
from sqlalchemy import select, text, inspect
import auth
import bank_consolidation
import bank_why_ai
from db import SessionFactory
from rfone_data_store import models as m
from rfone_data_store.bank_reconciliation import (recognition, reconciliation_status as status,
    row_reconciliation, manual_reconciliation, why_catalog)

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
            reasons[reason.id] = dict(name=reason.name, code=reason.code, description=reason.description, what=dest.name if dest else None)
    companies = {e.id: e.name for e in db.scalars(select(m.ReportingEntity)) if e.status == 'ACTIVE'}
    return dict(who=whos, why=reasons, company=companies)



# Bank-origin WHO proposals: strict, account-scoped and never an accounting confirmation.
# WHO may be proposed from a consistent earlier RULE proposal, but remains
# explicitly unreviewed until a person saves/validates the movement.
def _bank_origin_key(transaction):
    import re
    original = (transaction.description_original or '').upper()
    match = re.search(
        r"\bORIG\s+CO\s+NAME\s*:\s*(.{4,180}?)\s+ORIG\s+ID\s*:\s*([A-Z0-9_-]{5,40})(?=\s|$)",
        original,
    )
    if match is None:
        return None
    name = ' '.join(match.group(1).split())
    source_id = match.group(2)
    # Neither variable-length payment trace nor the human-readable entire memo
    # becomes an identity rule. Use the ACH origin identity within ONE account.
    if not name or not any(c.isalpha() for c in name):
        return None
    return (transaction.payment_instrument_id, name, source_id)


def _who_origin_suggestions(transactions, explanations, whos):
    from collections import defaultdict
    evidence = defaultdict(list)
    for transaction in transactions:
        if transaction.accounting_status != 'CANONICAL' or transaction.duplicate_status == 'CONFIRMED_DUPLICATE':
            continue
        key = _bank_origin_key(transaction)
        if key is None:
            continue
        explanation = explanations.get(transaction.explanation_id)
        if explanation is None or explanation.occurrence_id is None:
            continue
        valid = explanation.occurrence_id in whos
        human = (explanation.decision_source == 'HUMAN' and
                 explanation.decision_status in ('HUMAN_CONFIRMED', 'HUMAN_OVERRIDDEN'))
        tentative = (explanation.decision_source in ('RULE', 'HUMAN') and
                     explanation.decision_status == 'NEEDS_HUMAN_REVIEW')
        # A conflicting, inactive or otherwise unsupported source also blocks
        # the group; it never licenses a silent WHO assignment.
        evidence[key].append((explanation.occurrence_id if valid and (human or tentative) else None, human))
    hints = {}
    for key, matches in evidence.items():
        candidates = {item for item, _ in matches}
        if None in candidates or len(candidates) != 1:
            continue
        if len(matches) < 2 and not any(is_human for _, is_human in matches):
            continue
        who_id = next(iter(candidates))
        hints[key] = dict(id=who_id, name=whos[who_id], examples=len(matches),
                          humanEvidence=any(human for _,human in matches),
                          status='PROPOSED_ONLY')
    return hints


def snapshot(db, ids=None):
    stmt=select(m.FinancialTransaction)
    if ids is not None:stmt=stmt.where(m.FinancialTransaction.id.in_(ids))
    txns=list(db.scalars(stmt.order_by(m.FinancialTransaction.posting_date.desc(),m.FinancialTransaction.id.desc())))
    details = defaultdict(list)
    sources = defaultdict(list)
    if inspect(db.connection()).has_table('bank_enrichment_links'):
        only='' if ids is None else ' AND l.transaction_id IN ('+','.join(str(int(v)) for v in ids)+')'
        for tid, kind, detail, filename in db.execute(text('''
            SELECT l.transaction_id, f.kind, l.detail, f.filename
            FROM bank_enrichment_links l JOIN bank_enrichment_files f ON f.id=l.file_id
            WHERE f.kind!='adp' '''+only+''' ORDER BY l.transaction_id, f.id''')):
            details[tid].append(f'{detail}\nFonte: {filename}')
            sources[tid].append(kind)
    aggregated=set()
    if inspect(db.connection()).has_table('bank_enrichment_links'):
        aggregated=set(db.scalars(text("SELECT transaction_id FROM bank_enrichment_links GROUP BY transaction_id,file_id HAVING count(distinct source_ref)>1")))
    allocations = defaultdict(list)
    query=select(m.BankTransactionAllocation)
    if ids is not None:query=query.where(m.BankTransactionAllocation.financial_transaction_id.in_(ids))
    for a in db.scalars(query.order_by(m.BankTransactionAllocation.id)):
        allocations[a.financial_transaction_id].append(a)
    accounts = {i.id: i for i in db.scalars(select(m.PaymentInstrument))}
    defaults = row_reconciliation.for_whom_values(db, txns, accounts, allocations)
    files = dict(db.execute(text('select id,original_file_name from bank_import_batches')).all())
    names = dict(db.execute(text('select id,canonical_name from bank_occurrences')).all())
    companies = dict(db.execute(text('select id,name from reporting_entities')).all())
    explanations={e.id:e for e in db.scalars(select(m.BankTransactionExplanation).where(m.BankTransactionExplanation.id.in_([t.explanation_id for t in txns if t.explanation_id])))}
    cats = catalog(db)
    # The visual WHO suggestion is not an explanation: it is never written on GET.
    who_hints = _who_origin_suggestions(txns, explanations, cats['who']) if ids is None else {}
    legal_names = dict(db.execute(text("select l.id,coalesce((select min(r.name) from reporting_entities r where r.legal_entity_id=l.id and r.status='ACTIVE'),l.legal_name) from legal_entities l")).all())
    currencies={i.currency for i in accounts.values() if i.currency}
    fallback=(next(iter(currencies))+'*') if len(currencies)==1 else None
    rows = []
    for t in txns:
        i, e = accounts[t.payment_instrument_id], explanations.get(t.explanation_id)
        assigned = allocations[t.id]
        cid = assigned[0].reporting_entity_id if len(assigned)==1 else None
        allocation = assigned[0] if len(assigned)==1 else None
        payer_id = allocation.payer_legal_entity_id if allocation else None
        payer = legal_names.get(payer_id) if allocation else companies.get(defaults[t.id]['default_for_whom'])
        who = e.occurrence_id if e else None
        why = e.transaction_reason_id if e else None
        who_hint = who_hints.get(_bank_origin_key(t)) if not who and e is None else None
        state = status.status_of(t,e,assigned)
        locked = None
        if t.accounting_status!='CANONICAL' or t.duplicate_status=='CONFIRMED_DUPLICATE':
            locked = 'Duplicato o movimento non canonico'
        elif len(assigned)>1 or any(a.status==m.ALLOCATION_COMPLETE or a.transaction_reason_id for a in assigned):
            locked = 'Ripartizione esistente'
        elif e and e.accounting_destination_source=='TRANSACTION':
            locked = 'Destinazione contabile specifica'
        elif (who and who not in cats['who']) or (why and why not in cats['why']):
            locked = 'Voce storica di catalogo'
        if locked=='Voce storica di catalogo' and state==status.NEEDS_REVIEW and t.review_status!='ACCEPTED' and who in cats['who']:
            locked=None
        required_what = cats['why'].get(why, {}).get('what') if why else None
        stale = bool(why and (why not in cats['why'] or
                      (required_what and not e.accounting_classification_id)))
        if locked:
            who_hint = None
        label = ('Da verificare' if locked else
                 'Da verificare' if stale else 'Da identificare' if not who else
                 'Manca WHY' if not why else 'Manca società' if not cid else
                 'Manca WHAT' if required_what and not e.accounting_classification_id else 'Classificato')
        rows.append(dict(id=t.id,date=str(t.posting_date or t.transaction_date or ''),account=i.display_name,
            aggregate=t.id in aggregated,accountId=i.id, currency=i.currency or fallback, description=t.description_original or '',amount=t.amount_minor,
            memo=t.source_memo,extra='\n'.join(details[t.id]) or None,enrichers=sources[t.id],batchId=t.import_batch_id,reference=t.reference or t.external_transaction_id,
            file=files.get(t.import_batch_id),line=t.source_row_number,whoId=who,whyId=why,companyId=cid,
            payer=payer,payerId=payer_id,
            intercompany=allocation.intercompany_outcome if allocation else None,
            dueFrom=allocation.intercompany_due_from_code_snapshot if allocation else None,
            dueTo=allocation.intercompany_due_to_code_snapshot if allocation else None,
            who=names.get(who),whoHint=who_hint,why=e.transaction_reason_name_snapshot if why else None,
            what=e.accounting_classification_name_snapshot if e else None,
            company=companies.get(cid) if len(assigned)<2 else 'Più società / ripartizioni',
            suggestion=companies.get(defaults[t.id]['default_for_whom']) if not assigned else None,
            state=label,locked=locked,origin=e.decision_source if e else None,
            isCanonical=t.accounting_status=='CANONICAL' and t.duplicate_status!='CONFIRMED_DUPLICATE',
            assigned=bool(e),reviewed=False,legacyReviewed=t.review_status=='REVIEWED',repair=stale,
            version=[t.explanation_id, [a.id for a in assigned]]))
    for row in rows:
        row['stamp']=_digest({k:v for k,v in row.items() if k!='whoHint'})
    response=dict(rows=rows,catalog=cats,version=_digest([rows,cats]),catalogVersion=_digest(cats))
    response['consolidation']=bank_consolidation.inspect_bank(db,response)
    return response


def save(db, payload, operator):
    if payload.get('action') not in (None, 'apply_who_suggestions', 'create_who_and_assign'):
        raise ValueError('Azione sconosciuta.')
    ids = payload.get('ids')
    if not isinstance(ids,list) or not ids or any(type(n)!=int for n in ids) or len(ids)!=len(set(ids)):
        raise ValueError('Selezione vuota o duplicata.')
    if payload.get('action') == 'apply_who_suggestions':
        # Explicit user action; stores WHO as RULE / NEEDS_HUMAN_REVIEW,
        # never as a human-confirmed reconciliation and never copies WHY.
        if payload.get('edits'):
            raise ValueError('Non combinare il riconoscimento WHO con altre modifiche.')
        data = snapshot(db)
        if data['version'] != payload.get('version'):
            raise ValueError('Dati cambiati. Aggiorna e riprova.')
        index = {row['id']:row for row in data['rows']}
        for tid in ids:
            row = index.get(tid)
            if not row or row['locked'] or row['whoId'] or not row.get('whoHint'):
                raise ValueError(f'#{tid}: proposta WHO non più disponibile; nessuna modifica salvata.')
        for tid in ids:
            row = index[tid]
            hint = row['whoHint']
            recognition._create_decision_row(db, db.get(m.FinancialTransaction, tid),
                occurrence_id=hint['id'], transaction_reason_id=None,
                decision_source='RULE', decision_status='NEEDS_HUMAN_REVIEW',
                confidence=None, explanation_notes=(
                    'Proposta WHO da ORIG CO NAME + ORIG ID sullo stesso conto. '
                    f"{hint['examples']} precedenti coerenti; conferma umana e WHY ancora necessari."))
        return dict(saved=len(ids), who_only=True, confirmed=False)
    if payload.get('action') == 'create_who_and_assign':
        # Exactly one bank movement, one catalog WHO, one selected existing WHY,
        # all in the SAME SQLite transaction as the normal Movimenti save.
        ids = payload.get('ids')
        if not isinstance(ids,list) or len(ids)!=1 or type(ids[0]) is not int:
            raise ValueError('Seleziona un solo movimento per creare il WHO.')
        tid=ids[0]
        data=snapshot(db,[tid])
        row=next((r for r in data['rows'] if r['id']==tid),None)
        if (data['catalogVersion']!=payload.get('version') or not row
                or row['stamp']!=payload.get('stamp')):
            raise ValueError('Movimento o catalogo cambiato. Aggiorna la pagina.')
        if row['locked']:
            raise ValueError(f"Movimento #{tid} protetto: nessun dato salvato.")
        if row['whoId'] and payload.get('replace') is not True:
            raise ValueError('Per sostituire un WHO già assegnato serve una scelta esplicita.')
        why_id=payload.get('whyId')
        if type(why_id) is not int or why_id not in data['catalog']['why']:
            raise ValueError('Scegli un WHY attivo prima di creare il WHO.')
        name=payload.get('name')
        if not isinstance(name,str):
            raise ValueError('Inserisci il nome del nuovo WHO.')
        created=manual_reconciliation.create_who(db,name=name)
        who=created.occurrence
        why_catalog.associate(
            db,occurrence_id=who.id,transaction_reason_id=why_id,
            source='HUMAN',confirm=False)
        # Reuse the SAME existing save path for audit trail and propagation.
        # Recompute stamps after updating the catalog in this transaction.
        fresh=snapshot(db,[tid])
        item=fresh['rows'][0]
        changes={}
        if item['whoId']!=who.id:
            changes['who']=who.id
        if item['whyId']!=why_id:
            changes['why']=why_id
        if changes:
            result=save(db,{
                'ids':[tid],'version':fresh['catalogVersion'],
                'stamps':{str(tid):item['stamp']},
                'edits':changes,
                'replace':True,
                'note':f"WHO {'riutilizzato' if created.reused else 'creato'} e WHY assegnato insieme"
            },operator)
        else:
            result={'saved':0,'propagated':0}
        result.update(
            whoId=who.id,whoName=who.canonical_name,
            whyId=why_id,reused=created.reused,
            created=not created.reused)
        return result
    edits = payload.get('edits')
    if not isinstance(edits,dict) or not edits or not edits.keys() <= {'who','why','company'}:
        raise ValueError('Scegli almeno un valore.')
    note = payload.get('note','')
    if not isinstance(note,str) or len(note)>500:
        raise ValueError('La nota può contenere fino a 500 caratteri.')
    stamps=payload.get('stamps',{})
    data=snapshot(db,ids)
    if data['catalogVersion']!=payload.get('version') or len(data['rows'])!=len(ids) or any(stamps.get(str(r['id']))!=r['stamp'] for r in data['rows']):
        raise ValueError('Movimento o catalogo cambiato. Ricarica e riprova.')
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
        if r.get('repair') and 'why' in edits and not r['what']:
            delta['why']=edits['why']
        if not delta:
            continue
        if r.get('repair') and ('who' in delta or ('why' in delta and len(ids)>1)):
            raise ValueError('Correggi singolarmente il WHY storico.')
        if any(before[k] for k in delta) and payload.get('replace') is not True:
            raise ValueError(f'#{tid}: conferma la sostituzione prima di salvare.')
        if 'who' in delta and r.get('aggregate'):
            raise ValueError(f'#{tid}: più beneficiari documentati. Verifica le singole quote.')
        changes.append((tid,before,delta))
    if not changes:
        raise ValueError('Tutti i valori selezionati sono già presenti.')
    batch = uuid.uuid4().hex
    message = f'Movimenti · {batch} · {note.strip()}'
    transfers=[]
    for tid, before, delta in changes:
        after = before | delta
        if 'who' in delta or 'why' in delta:
            # Editable classification; only whole-bank consolidation approves a version.
            recognition._create_decision_row(db, db.get(m.FinancialTransaction,tid),
                occurrence_id=after['who'],transaction_reason_id=after['why'],
                decision_source='HUMAN',decision_status='NEEDS_HUMAN_REVIEW',
                confidence=None,explanation_notes=message,confirmed_by_account_id=operator)
        if 'company' in delta:
            row_reconciliation.set_for_whom(db,transaction_id=tid,
                reporting_entity_id=after['company'],account_id=operator)
            a=db.scalars(select(m.BankTransactionAllocation).where(m.BankTransactionAllocation.financial_transaction_id==tid)).one()
            transfers.append(dict(transaction=tid,account=rows[tid]['accountId'],amount=rows[tid]['amount'],
                payer=a.payer_legal_entity_id,previous=before['company'],beneficiary=after['company'],
                outcome=a.intercompany_outcome,dueFrom=a.intercompany_due_from_code_snapshot,dueTo=a.intercompany_due_to_code_snapshot))
    db.execute(text("CREATE TABLE IF NOT EXISTS bank_movement_log (batch TEXT PRIMARY KEY, operator INTEGER, payload TEXT NOT NULL)"))
    db.execute(text("INSERT INTO bank_movement_log(batch,operator,payload) VALUES (:batch,:operator,:payload)"),
               dict(batch=batch,operator=operator,payload=json.dumps(dict(
                   note=note,changes=changes,competenza=transfers,at=datetime.now(timezone.utc).isoformat()))))
    propagated = []
    if any('who' in delta or 'why' in delta for _,_,delta in changes):
        scope=None if any('who' in delta for _,_,delta in changes) else {tid:before['who'] for tid,before,delta in changes}
        propagated=recognition.learn_confirmed(db,affected=scope)
    return dict(saved=len(changes),batch=batch,propagated=len(propagated))


def page():
    return render_template('bank_movements.html', token=auth.get_csrf_token())


def install(app,gate,current_account):
    @app.before_request
    def legacy_row_confirmation_retired():
        # Block the old per-row and selected-row CONFIRM/SAVE workflow,
        # not import confirmation, matching of transfers or other Bank tasks.
        path = request.path
        if request.method == 'GET' and path == '/bank/reconciliation':
            return redirect('/bank/movimenti', code=303)
        if request.method != 'POST':
            return None
        obsolete = (
            re.fullmatch(r'/bank/reconciliation/\d+/(confirm|save|for-whom|reopen)', path)
            or re.fullmatch(r'/bank/transactions/\d+/(who-why|reclassify)', path)
            or path == '/bank/transactions/who-why/bulk'
        )
        if obsolete:
            return jsonify(
                error='Le conferme per singolo movimento o selezione non esistono più. '
                      'Modifica i dati in Movimenti; poi usa Consolida Bank.'
            ),410
        return None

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

    @app.get(URL+'/consolidamento')
    @gate
    def consolidation_preview():
        with SessionFactory() as db:
            result = jsonify(snapshot(db)['consolidation'])
            result.headers['Cache-Control'] = 'no-store'
            return result

    @app.post(URL+'/consolidamento')
    @gate
    def consolidation_post():
        auth.require_csrf()
        if not LOCK.acquire(False):
            return jsonify(error='Bank è già in aggiornamento. Riprova.'),409
        try:
            payload=json.loads(request.form.get('data','{}'))
            if not isinstance(payload,dict):
                raise ValueError('Richiesta non valida.')
            with SessionFactory() as db, db.begin():
                if db.get_bind().dialect.name == 'sqlite':
                    db.execute(text('UPDATE financial_transactions SET id=id WHERE 0'))
                result=bank_consolidation.consolidate(
                    db,snapshot(db),operator_id=current_account(db).id,
                    expected_fingerprint=payload.get('fingerprint'),
                    note=payload.get('note',''))
            return jsonify(result)
        except ValueError as exc:
            return jsonify(error=str(exc)),409
        except Exception:
            app.logger.exception('Consolidamento Bank fallito')
            return jsonify(error='Consolidamento non salvato; nessun dato modificato.'),500
        finally:
            LOCK.release()

    @app.post(URL+'/why-ai-suggest')
    @gate
    def why_ai_suggest():
        """Only suggest ACTIVE catalog IDs. No transaction data or database writes."""
        auth.require_csrf()
        question = request.form.get('query', '')
        if not isinstance(question, str) or not 3 <= len(question.strip()) <= 500:
            return jsonify(error='Scrivi una frase da 3 a 500 caratteri.'), 400
        with SessionFactory() as db:
            cats = catalog(db)
        fingerprint = _digest(cats)
        if request.form.get('catalogVersion') != fingerprint:
            return jsonify(error='Catalogo WHY aggiornato. Ricarica la pagina.'), 409
        try:
            suggestions = bank_why_ai.suggest_why(question, cats['why'])
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except bank_why_ai.WhyAIUnavailable as exc:
            return jsonify(error=str(exc)), 503
        return jsonify(suggestions=suggestions, catalogVersion=fingerprint)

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
