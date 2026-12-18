"""Importazione separata degli arricchitori di RFBank. Non scrive sui movimenti."""
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import time

from flask import abort, current_app, flash, redirect, render_template, request, url_for
from sqlalchemy import inspect, text

import bank_enrichment_readers as readers
import bank_import_staging as staging

SOURCES = {
    "adp": ("ADP", ".xlsx", "Payroll Summary con totali aziendali"),
    "paypal": ("PayPal", ".csv,.pdf", "Attività CSV o estratto conto PDF testuale"),
    "amazon": ("Amazon", ".csv", "Report ordini Amazon Business"),
    "zelle": ("Zelle", ".pdf", "Attività dei pagamenti Zelle"),
}
LIMIT = 25 * 1024 * 1024
TABLE = 'bank_enrichment_files'


def parse(kind, name, content):
    ext = Path(name).suffix.lower()
    if ext not in SOURCES[kind][1].split(','):
        raise ValueError("Formato previsto: " + SOURCES[kind][1])
    if not content or len(content) > LIMIT:
        raise ValueError("Il file è vuoto o supera 25 MB.")
    if kind == 'adp':
        data = readers.parse_adp(content)
        dates = sorted(r['check_date'] for r in data['lines'])
        n = data['declared_count']
        summary = ("1 pagamento" if n == 1 else f"{n} pagamenti") + " · totali verificati"
    elif kind == 'paypal':
        data = (readers.parse_csv if ext == '.csv' else readers.parse_pdf)(content)
        dates = sorted(r['date'] for r in data['events'])
        summary = ("1 operazione" if len(dates) == 1 else f"{len(dates)} operazioni") + " · importi verificati"
    elif kind == 'amazon':
        data = readers.parse_report(content)
        dates = []
        n, codes = len(data['rows']), data['charges']
        summary = ("1 prodotto" if n == 1 else f"{n} prodotti") + " · " + (
            "1 codice di addebito" if codes == 1 else f"{codes} codici di addebito")
    else:
        from pypdf import PdfReader
        if not content.startswith(b'%PDF-'):
            raise ValueError("Il documento non è un PDF.")
        pdf = PdfReader(BytesIO(content))
        if pdf.is_encrypted or not 1 <= len(pdf.pages) <= 120:
            raise ValueError("Usa un PDF senza password, da 1 a 120 pagine.")
        pages = [page.extract_text() or '' for page in pdf.pages]
        body = '\n'.join(pages).strip().casefold()
        title = str((pdf.metadata or {}).get('/Title') or '').casefold()
        if 'paypal account' in body or ('zelle' not in body + title and not (
                'payment activity' in title and 'chase' in title) and not (
                not body and 'zelle' in name.casefold())):
            raise ValueError("Documento Zelle non riconosciuto. Per una scansione indica Zelle nel nome.")
        data = dict(pages=pages, manual_review=True)
        dates = []
        summary = f"{len(pages)} pagine · verifica manuale" if len(pages)>1 else "1 pagina · verifica manuale"
    if dates:
        a,b = (datetime.fromisoformat(x).strftime('%d/%m/%Y') for x in (dates[0], dates[-1]))
        summary += ' · ' + (a if a == b else f"{a} – {b}")
    return summary, data


def history(db):
    if not inspect(db.connection()).has_table(TABLE):
        return []
    return db.execute(text("""SELECT id,kind,filename,summary,digest,created_at
                              FROM bank_enrichment_files ORDER BY id DESC""")).mappings().all()


def save(db, account, items):
    db.execute(text("""CREATE TABLE IF NOT EXISTS bank_enrichment_files (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL, filename TEXT NOT NULL,
        digest TEXT NOT NULL UNIQUE, summary TEXT NOT NULL, created_at TEXT NOT NULL,
        account_id INTEGER NOT NULL, original BLOB NOT NULL, parsed_json TEXT NOT NULL)"""))
    added = 0
    for row, content, data in items:
        result = db.execute(text("""INSERT INTO bank_enrichment_files
            (kind,filename,digest,summary,created_at,account_id,original,parsed_json)
            VALUES (:kind,:filename,:digest,:summary,:stamp,:account,:content,:parsed)
            ON CONFLICT(digest) DO NOTHING"""), dict(**row, account=account,
            content=content, parsed=json.dumps(data,ensure_ascii=False,allow_nan=False),
            stamp=datetime.now(timezone.utc).isoformat(timespec='seconds')))
        added += result.rowcount
    db.commit()
    return added


def register(app, gate, SessionFactory, current_account, require_csrf):
    def folder():
        base = current_app.config.get('BANK_IMPORT_STAGING_DIR')
        if not base:
            abort(503)
        return staging.staging_root(str(Path(base).parent / 'anteprime-arricchitori'))

    def home():
        return redirect(url_for('bank_enrichments'))

    @app.route('/bank/work/arricchitori', methods=['GET','POST'])
    @gate
    def bank_enrichments():
        modal = request.headers.get('X-RFBank-Modal') == 'enrichments'
        if request.method == 'GET' and not modal:
            return redirect(url_for('bank_work', _anchor='arricchitori'))
        if request.method == 'POST':
            if request.content_length and request.content_length > 51*1024*1024:
                flash("Carica al massimo 50 MB per volta.", "error")
                return home()
            require_csrf()
        with SessionFactory() as db:
            account = current_account(db).id
            saved = history(db)
        rows, valid, seen = [], [], {r['digest'] for r in saved}
        if request.method == 'POST':
            uploads = [(kind,f) for kind in SOURCES for f in request.files.getlist(kind) if f.filename]
            if not uploads or len(uploads) > 20:
                flash("Seleziona da 1 a 20 file.", "error")
                return home()
            size = 0
            for kind, f in uploads:
                name = Path(f.filename.replace('\\','/')).name[:255]
                raw = f.read(LIMIT+1)
                size += len(raw)
                if size > 50*1024*1024:
                    flash("Carica al massimo 50 MB per volta.", "error")
                    return home()
                digest = sha256(raw).hexdigest()
                row = dict(filename=name,kind=kind,digest=digest)
                if digest in seen:
                    rows.append(dict(row,error="Duplicato · escluso"))
                    continue
                try:
                    summary,_ = parse(kind,name,raw)
                except ValueError as exc:
                    rows.append(dict(row,error=str(exc)[:220]))
                except Exception:
                    rows.append(dict(row,error="File illeggibile. Verifica il formato e il contenuto."))
                else:
                    seen.add(digest)
                    row['summary'] = summary
                    valid.append((name,raw))
                    rows.append(row)
        token = None
        if valid:
            token = staging.stage(folder(),account_id=account,files=valid,
                                  options={'rows':[r for r in rows if 'error' not in r]})
        return render_template('bank_enrichments.html', fragment=True, sources=SOURCES, rows=rows,
                               saved=saved,token=token,valid=len(valid))

    @app.route('/bank/work/arricchitori/<token>/<action>',methods=['POST'])
    @gate
    def bank_enrichment_decide(token,action):
        require_csrf()
        if action not in ('confirm','cancel'):
            abort(404)
        with SessionFactory() as db:
            account = current_account(db).id
            staged = staging.claim(folder(),token,account_id=account)
            if not staged:
                flash("Anteprima scaduta o già elaborata.", "error")
                return home()
            try:
                if action == 'cancel':
                    flash("Caricamento annullato.", "success")
                    return home()
                if time.time() - staged.manifest['created_at'] > staging.MAX_AGE_SECONDS:
                    flash("Anteprima scaduta. Seleziona di nuovo i file.", "error")
                    return home()
                items = []
                for row,(name,raw) in zip(staged.manifest['options']['rows'],staged.files(),strict=True):
                    if sha256(raw).hexdigest()!=row['digest'] or name!=row['filename']:
                        raise ValueError("File cambiato")
                    summary,data = parse(row['kind'],name,raw)
                    if summary!=row['summary']:
                        raise ValueError("Anteprima cambiata")
                    items.append((row,raw,data))
                added = save(db,account,items)
                flash(f"File salvati: {added}. Duplicati esclusi: {len(items)-added}.", "success")
            except Exception:
                db.rollback()
                current_app.logger.error("Importazione arricchitori interrotta")
                flash("Salvataggio interrotto. Nessun file aggiunto. Ripeti il controllo.", "error")
            finally:
                staging.discard(staged)
        return home()
