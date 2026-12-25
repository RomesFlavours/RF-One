"""Fail-closed conversion of the active standalone RF Bank Movimenti flow.

Rewrites no legacy data. It removes the row-confirmation route and dialog,
adds a versioned whole-bank consolidation operation, and makes old confirmation
locks in Movimenti nonblocking while retaining posting/allocation protections.
"""
from pathlib import Path
import sys
import re


def replace_one(src, old, new, filename):
    matches = src.count(old)
    if matches != 1:
        raise AssertionError(f"{filename}: expected one anchor, found {matches}: {old[:130]!r}")
    return src.replace(old, new, 1)


def between(src, start, end, replacement, filename):
    a = src.find(start)
    if a < 0 or src.find(start, a + 1) >= 0:
        raise AssertionError(f"{filename}: start anchor missing or ambiguous: {start}")
    b = src.find(end, a)
    if b < 0:
        raise AssertionError(f"{filename}: end anchor missing: {end}")
    return src[:a] + replacement + src[b:]


def patch_python(source):
    f = "bank_movements.py"
    s = replace_one(source, "import auth\n", "import auth\nimport bank_consolidation\n", f)
    s = replace_one(
        s,
        "        if state != status.NEEDS_REVIEW:\n            locked = 'Già confermato o riconciliato'\n        elif t.accounting_status!='CANONICAL' or t.duplicate_status=='CONFIRMED_DUPLICATE':",
        "        if t.accounting_status!='CANONICAL' or t.duplicate_status=='CONFIRMED_DUPLICATE':", f)
    s = replace_one(
        s, "        elif t.review_status=='ACCEPTED':\n            locked = 'Movimento già accettato'\n", "", f)
    s = replace_one(
        s, "        if locked or t.review_status == 'REVIEWED':\n            who_hint = None",
        "        if locked:\n            who_hint = None", f)
    s = replace_one(
        s,
        "        stale=bool(why and (why not in cats['why'] or not e.accounting_classification_id))",
        "        required_what = cats['why'].get(why, {}).get('what') if why else None\n"
        "        stale = bool(why and (why not in cats['why'] or\n"
        "                      (required_what and not e.accounting_classification_id)))", f)
    s = replace_one(
        s,
        "        confirmed = state in status.EXPORTABLE\n"
        "        label = ('Riconciliato' if confirmed else 'Da verificare' if locked else\n"
        "                 'Da verificare' if stale else 'Da identificare' if not who else 'Manca WHY' if not why else\n"
        "                 'Manca società' if not cid else 'Manca WHAT' if not e.accounting_classification_id else 'Classificato')",
        "        label = ('Da verificare' if locked else\n"
        "                 'Da verificare' if stale else 'Da identificare' if not who else\n"
        "                 'Manca WHY' if not why else 'Manca società' if not cid else\n"
        "                 'Manca WHAT' if required_what and not e.accounting_classification_id else 'Classificato')", f)
    s = replace_one(
        s, "            state=label,locked=locked,origin=e.decision_source if e else None,\n"
           "            assigned=bool(e),reviewed=t.review_status==\"REVIEWED\" and not stale,repair=stale,",
        "            state=label,locked=locked,origin=e.decision_source if e else None,\n"
        "            isCanonical=t.accounting_status=='CANONICAL' and t.duplicate_status!='CONFIRMED_DUPLICATE',\n"
        "            assigned=bool(e),reviewed=False,legacyReviewed=t.review_status=='REVIEWED',repair=stale,", f)
    s = replace_one(
        s, "    return dict(rows=rows,catalog=cats,version=_digest([rows,cats]),catalogVersion=_digest(cats))",
        "    response=dict(rows=rows,catalog=cats,version=_digest([rows,cats]),catalogVersion=_digest(cats))\n"
        "    response['consolidation']=bank_consolidation.inspect_bank(db,response)\n"
        "    return response", f)
    s = replace_one(
        s, "    if payload.get('action') not in (None, 'reconcile', 'apply_who_suggestions'):",
        "    if payload.get('action') not in (None, 'apply_who_suggestions'):", f)
    s = between(s, "    if payload.get('action') == 'reconcile':\n",
                "    edits = payload.get('edits')\n", "", f)
    s = replace_one(
        s,
        "        if r['reviewed'] and any(k in delta for k in ('who','why')):\n"
        "            raise ValueError(f'#{tid} ha una decisione umana già esaminata. Puoi completare solo la società.')\n",
        "", f)
    s = replace_one(
        s, "            # Record an editable proposal. Only the separate confirmation may accept a row.",
        "            # Editable classification; only whole-bank consolidation approves a version.", f)
    # A stale legacy field is a protection against posted accounting, not a UI confirmation.
    anchor = "    @app.post(URL+'/save')\n"
    route = """    @app.get(URL+'/consolidamento')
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

"""
    s = replace_one(s, anchor, route + anchor, f)
    compile(s, f, "exec")
    return s


def patch_html(source):
    f = "bank_movements.html"
    s=replace_one(
        source,
        '<div id="tabs"></div><button id="reload" class="push">Aggiorna</button></header>',
        '<div id="tabs"></div><button id="consolidateBank" class="primary push" '
        'title="Consolida l’intero Bank, non le singole righe">Consolida Bank</button>'
        '<button id="reload">Aggiorna</button></header>',f)
    s=replace_one(source=s,old='<div role="status" id="notice" hidden></div>',
                  new='<div id="consolidationStatus" class="line sub" aria-live="polite"></div>\n'
                      '<div role="status" id="notice" hidden></div>',filename=f)
    s=replace_one(s,
        '<div class="sub">I campi vuoti restano invariati. Il salvataggio non riconcilia il movimento.</div>',
        '<div class="sub">I campi vuoti restano invariati. Le modifiche saranno comprese nel prossimo consolidamento.</div>',f)
    s=replace_one(
        s, '<input type="checkbox" id="replace"> Confermo la sostituzione dei valori indicati',
        '<input type="checkbox" id="replace"> Autorizzo la sostituzione dei valori indicati',f)
    s=between(s,
        '<dialog id="confirmDialog" aria-labelledby="confirmTitle">',
        '<script>\n',"""<dialog id="consolidationDialog" aria-labelledby="consolidationTitle">
  <form id="consolidationForm">
    <h2 id="consolidationTitle">Consolida Bank</h2>
    <p>Il consolidamento approva l’intero archivio classificato e ne conserva una fotografia immutabile.
    Le singole righe restano modificabili; eventuali variazioni richiederanno un nuovo consolidamento.</p>
    <div id="consolidationSummary" aria-live="polite"></div>
    <div id="consolidationIssues" class="sub"></div>
    <label>Nota al consolidamento (facoltativa)
      <input id="consolidationNote" maxlength="500" placeholder="Esempio: Chiusura classificazioni settembre 2026">
    </label>
    <div id="consolidationError" role="alert"></div>
    <div class="line">
      <button type="button" id="consolidationClose">Chiudi</button>
      <button type="submit" id="consolidationSubmit" class="primary push" disabled>Consolida Bank</button>
    </div>
  </form>
</dialog>
""",f)
    if "id=\"confirmDialog\"" in s:
        raise AssertionError("Old confirm dialog not removed")
    return s


def patch_js(source):
    f = "bank-movements.js"
    s = replace_one(
        source,
        "const tabs = {'Tutti':()=>true,'Con spiegazione':r=>r.assigned,'Esaminati':r=>r.reviewed,'Da identificare':r=>!r.whoId&&!r.locked,'Senza WHY':r=>!r.whyId&&!r.locked,\n"
        " 'Da completare':r=>!['Classificato','Riconciliato'].includes(r.state),\n"
        " 'Classificati':r=>r.state==='Classificato','Confermati':r=>r.state==='Riconciliato'};",
        "const tabs = {'Tutti':()=>true,'Con spiegazione':r=>r.assigned,\n"
        " 'Da identificare':r=>!r.whoId&&!r.locked,'Senza WHY':r=>!r.whyId&&!r.locked,\n"
        " 'Da completare':r=>!r.whoId||!r.whyId||!r.companyId||r.repair,\n"
        " 'Classificati':r=>r.state==='Classificato',\n"
        " 'Consolidati':r=>r.consolidated,\n"
        " 'Modificati':r=>r.consolidationState==='Modificato dopo consolidamento'};", f)
    s=replace_one(s,"r.state==='Classificato'||r.state==='Riconciliato'",
                      "r.state==='Classificato'||r.state==='Consolidato'||r.state==='Modificato dopo consolidamento'",f)
    s=replace_one(s,
        " const badge=r.locked?(r.state==='Riconciliato'?'good':'hold'):r.state==='Classificato'?'ready':'';",
        " const badge=r.consolidated?'good':r.locked?'hold':r.state==='Classificato'?'ready':'';",f)
    s=replace_one(s,
        "'<hr><div class=\"line\">'+(!r.locked?'<button class=\"primary\" id=\"editRow\">Classifica</button>':'')+(r.state==='Classificato'&&!r.locked?'<button id=\"reconcile\">Riconcilia…</button>':'')+'<a href=\"/bank/configuration\">Configurazione</a></div>';",
        "'<hr><div class=\"line\">'+(!r.locked?'<button class=\"primary\" id=\"editRow\">Modifica classificazione</button>':'')+'<a href=\"/bank/configuration\">Configurazione</a></div>';",f)
    s=between(s,
        " if($('reconcile'))$('reconcile').onclick=()=>{\n",
        " if($('editRow'))$('editRow').onclick=()=>openEditor([r]);\n","",f)
    s=between(s,
        "async function reconcile(event){\n",
        "// Edit in the selected cell.", "",f)
    s=replace_one(s,
        " $('confirmation').onsubmit=reconcile;\n $('back').onclick=()=>$('confirmDialog').close();\n $('confirmDialog').oncancel=e=>{if(busy)e.preventDefault()};\n",
        "",f)
    s=replace_one(s,
        " if(cell||$('editor').open||$('confirmDialog').open)return;",
        " if(cell||$('editor').open||$('consolidationDialog').open)return;",f)
    s=replace_one(s,
        "  await load(fmt(result.saved)+' movimenti aggiornati nella copia. Conferma contabile separata.'+propagationMessage(result),true,continueId);",
        "  await load(fmt(result.saved)+' movimenti aggiornati. Saranno inclusi nel prossimo consolidamento.'+propagationMessage(result),true,continueId);", f)
    s=replace_one(s,
        " if(!confirm('Applicare '+fmt(rows.length)+' proposte WHO? Non vengono confermati WHY o movimenti contabili.'))return;\n",
        "",f)
    s=replace_one(s,
        "  await load(fmt(result.saved)+' proposte WHO salvate. WHY e conferma contabile restano da verificare.',true);",
        "  await load(fmt(result.saved)+' proposte WHO salvate. Completa i WHY per consolidare.',true);",f)
    s=replace_one(s,
        " const protectedNames=rows.length===1&&rows[0].reviewed;\n"
        " $('setwho').disabled=$('setwhy').disabled=protectedNames;\n"
        " if(protectedNames)key='company';",
        " $('setwho').disabled=$('setwhy').disabled=false;",f)
    s=replace_one(s,
        "  if(r.locked||(r.reviewed&&diff.some(k=>k!=='company'))){",
        "  if(r.locked){",f)
    s=replace_one(s,
        "  if(fields.includes(k)&&!(r.repair&&k==='who')&&!r.locked&&(!r.reviewed||k==='company'))",
        "  if(fields.includes(k)&&!(r.repair&&k==='who')&&!r.locked)",f)
    s=replace_one(s,
        " if(busy||r.locked||r.reviewed||(r.repair&&key==='who'))return;",
        " if(busy||r.locked||(r.repair&&key==='who'))return;",f)
    # The latest all-Bank snapshot status is in the GET response, not user filters.
    s=replace_one(s,
        "  chosen.clear();populate();if(firstLoad){applyLink();firstLoad=false}refresh(!keepPage);notice(message,true);",
        "  chosen.clear();populate();if(firstLoad){applyLink();firstLoad=false}refresh(!keepPage);\n"
        "  showConsolidationStatus();notice(message,true);", f)
    anchor="function resize(){"
    extra=String.raw"""
let currentConsolidation=null;
function showConsolidationStatus(){
 const c=data?.consolidation;
 if(!c)return;
 const latest=c.latest;
 $('consolidationStatus').textContent=latest
   ? 'Consolidamento v'+latest.id+' · '+new Date(latest.consolidated_at).toLocaleString('it-IT')
     +' · '+fmt(c.consolidated)+' invariati · '+fmt(c.modified)+' modificati · '+fmt(c.new)+' nuovi'
   : 'Bank non ancora consolidato · '+fmt(c.missing)+' movimenti da completare';
}
async function openConsolidation(){
 if(busy)return;
 const dlg=$('consolidationDialog');
 $('consolidationError').textContent='';
 $('consolidationSubmit').disabled=true;
 $('consolidationSummary').textContent='Verifica dell’intero Bank…';
 $('consolidationIssues').replaceChildren();
 dlg.showModal();
 try{
  const res=await fetch('/bank/movimenti/consolidamento',{cache:'no-store'});
  const result=await res.json();
  if(!res.ok)throw Error(result.error||'Impossibile verificare Bank');
  currentConsolidation=result;
  const old=result.latest?'Versione precedente: '+result.latest.id+'. ':'Prima versione. ';
  $('consolidationSummary').textContent=old+fmt(result.canonical)+' movimenti canonici, '
     +fmt(result.noncanonical)+' esclusi dalla verifica; '
     +fmt(result.classified)+' classificati, '+fmt(result.missing)+' da completare. '
     +fmt(result.modified)+' modificati dopo il precedente consolidamento.';
  $('consolidationIssues').innerHTML=result.missing
    ? '<b>Consolidamento non possibile:</b> completa WHO, WHY, società e WHAT quando obbligatorio.<ul>'
       +result.examples.map(r=>'<li>#'+r.id+' · '+esc(r.date)+' · '+esc(r.reason)+'</li>').join('')
       +'</ul>'+(result.missing>result.examples.length?'<p>Mostrati i primi '+result.examples.length+'.</p>':'')
    : '<p>Tutti i movimenti canonici hanno le informazioni richieste. Il consolidamento non bloccherà future modifiche.</p>';
  $('consolidationSubmit').disabled=!result.ready;
 }catch(e){$('consolidationError').textContent=e.message}
}
async function submitConsolidation(event){
 event.preventDefault();
 if(busy||!currentConsolidation?.ready)return;
 busy=true;$('consolidationSubmit').disabled=true;
 try{
  const res=await fetch('/bank/movimenti/consolidamento',{
    method:'POST',
    body:new URLSearchParams({
      csrf_token:document.querySelector('meta[name=csrf]').content,
      data:JSON.stringify({fingerprint:currentConsolidation.fingerprint,note:$('consolidationNote').value})
    })
  });
  const result=await res.json();
  if(!res.ok)throw Error(result.error||'Consolidamento non riuscito.');
  $('consolidationDialog').close();currentConsolidation=null;
  await load('Bank consolidato: versione '+result.version+' · '+fmt(result.canonical)+' movimenti canonici.',true);
 }catch(e){$('consolidationError').textContent=e.message}
 finally{busy=false;$('consolidationSubmit').disabled=!currentConsolidation?.ready}
}
"""
    s=replace_one(s,anchor,extra+"\n"+anchor,f)
    s=replace_one(s,
        " $('reload').onclick=()=>load();",
        " $('reload').onclick=()=>load();\n"
        " $('consolidateBank').onclick=openConsolidation;\n"
        " $('consolidationClose').onclick=()=>$('consolidationDialog').close();\n"
        " $('consolidationForm').onsubmit=submitConsolidation;",f)
    if any(fragment in s for fragment in ("$('confirmation')", "$('confirmDialog')", "async function reconcile(event)")):
        raise AssertionError("Per-row confirmation controls still in JS")
    return s


if __name__ == "__main__":
    if len(sys.argv) != 7:
        raise SystemExit("usage: patch.py PY_IN PY_OUT JS_IN JS_OUT HTML_IN HTML_OUT")
    pi, po, ji, jo, hi, ho = map(Path, sys.argv[1:])
    po.write_text(patch_python(pi.read_text(encoding="utf-8")), encoding="utf-8")
    jo.write_text(patch_js(ji.read_text(encoding="utf-8")), encoding="utf-8")
    ho.write_text(patch_html(hi.read_text(encoding="utf-8")), encoding="utf-8")
    print("BANK_CONSOLIDATION_PATCH_OK", po.stat().st_size, jo.stat().st_size, ho.stat().st_size)
