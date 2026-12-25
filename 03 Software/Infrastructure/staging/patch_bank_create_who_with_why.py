"""Atomic inline creation of a WHO together with an existing catalog WHY.

Patch active Bank Movimenti code; reuse existing WHO validation, reconciliation,
manual audit and learning paths. No second WHO archive or special-purpose WHY.
"""
from pathlib import Path
import sys


def replace_once(source, old, new, name):
    n=source.count(old)
    if n!=1:
        raise AssertionError(f"{name}: expected unique anchor; got {n}: {old[:140]}")
    return source.replace(old,new,1)


def patch_backend(source):
    f="bank_movements.py"
    s=replace_once(source,
        "from rfone_data_store.bank_reconciliation import recognition, reconciliation_status as status, row_reconciliation",
        "from rfone_data_store.bank_reconciliation import (recognition, reconciliation_status as status,\n"
        "    row_reconciliation, manual_reconciliation, why_catalog)",
        f)
    s=replace_once(s,
        "if payload.get('action') not in (None, 'apply_who_suggestions'):",
        "if payload.get('action') not in (None, 'apply_who_suggestions', 'create_who_and_assign'):",
        f)
    anchor="    edits = payload.get('edits')\n"
    additional="""    if payload.get('action') == 'create_who_and_assign':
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
"""
    s=replace_once(s,anchor,additional+anchor,f)
    compile(s,f,"exec")
    return s


def patch_html(source):
    f="bank_movements.html"
    markup="""<dialog id="newWhoDialog" aria-labelledby="newWhoTitle">
 <form id="newWhoForm">
  <div class="line"><h2 id="newWhoTitle">Nuovo WHO e WHY</h2>
    <button type="button" id="newWhoCancel" class="push">Chiudi</button></div>
  <p class="sub">Crea la controparte nel catalogo WHO e salva il movimento insieme alla
     causale WHY selezionata. Se il WHO esiste già, verrà riutilizzato.</p>
  <div id="newWhoContext" class="sub"></div>
  <label>Nome WHO <input id="newWhoName" maxlength="200"
       autocomplete="off" spellcheck="false" required></label>
  <label>WHY <select id="newWhoWhy" required></select></label>
  <p class="sub" id="newWhoWhat"></p>
  <div id="newWhoError" role="alert"></div>
  <div class="line"><button type="submit" id="newWhoSubmit" class="primary push">
    Crea WHO e salva WHO + WHY
  </button></div>
 </form>
</dialog>
"""
    s=replace_once(source,
        '<dialog id="consolidationDialog" aria-labelledby="consolidationTitle">',
        markup+'<dialog id="consolidationDialog" aria-labelledby="consolidationTitle">',
        f)
    s=replace_once(s,
        '#choices button,#choices span{',
        '#createWhoInline{border-top:1px solid var(--olive-300)!important;'
        'color:var(--olive-900);background:var(--olive-050);font-weight:700}'
        '#choices button,#choices span{',
        f)
    return s


def patch_js(source):
    f="bank-movements.js"
    s=source
    extra=r"""
// WHO + WHY: a single atomic catalog-and-movement operation.
let newWhoTarget=null;
let decoratingNewWho=false;
function decorateNewWhoChoices(){
 if(decoratingNewWho||!cell||cell.button?.dataset.field!=='who'||!data)return;
 const candidate=(cell.input?.value||'').trim();
 const list=$('choices');
 const old=list.querySelector('#createWhoInline');
 if(!candidate||candidate.length>200||
    Object.values(data.catalog.who).some(n=>norm(n)===norm(candidate))){
  if(old)old.remove();
  return;
 }
 if(old){
  old.textContent='＋ Crea WHO «'+candidate+'» e assegna WHY';
  return;
 }
 decoratingNewWho=true;
 try{
  const button=document.createElement('button');
  button.type='button';
  button.id='createWhoInline';
  button.textContent='＋ Crea WHO «'+candidate+'» e assegna WHY';
  button.setAttribute('aria-label','Crea nuovo WHO '+candidate+' e assegna WHY');
  list.appendChild(button);
  if(list.hidden)list.hidden=false;
 }finally{decoratingNewWho=false}
}
function openNewWhoDialog(row,typed){
 if(!row||row.locked||busy)return;
 newWhoTarget=row;
 $('newWhoError').textContent='';
 $('newWhoName').value=typed;
 const opts=Object.entries(data.catalog.why)
   .map(([id,v])=>[Number(id),v])
   .sort((a,b)=>cmp(a[1].name,b[1].name));
 $('newWhoWhy').innerHTML='<option value="">Scegli WHY…</option>'+
   opts.map(([id,v])=>'<option value="'+id+'">'+esc(v.name)+' · '+esc(v.code)+'</option>').join('');
 $('newWhoWhy').value=row.whyId?String(row.whyId):'';
 $('newWhoContext').textContent='Movimento #'+row.id+' · '+date(row.date)+' · '+amount(row)
   +(row.whoId?' · Il WHO attuale verrà sostituito.':'');
 updateNewWhoWhat();
 $('newWhoDialog').showModal();
 $('newWhoName').focus();
}
function updateNewWhoWhat(){
 const id=Number($('newWhoWhy').value);
 $('newWhoWhat').textContent=id
   ? 'WHAT: '+(data.catalog.why[id]?.what||'Nessun WHAT richiesto per questa causale')
   : 'Seleziona la causale WHY da associare.';
}
async function saveNewWhoWithWhy(event){
 event.preventDefault();
 if(!newWhoTarget||busy)return;
 const row=newWhoTarget;
 const name=$('newWhoName').value.trim();
 const whyId=Number($('newWhoWhy').value);
 if(!name||!whyId){
  $('newWhoError').textContent='Inserisci WHO e scegli un WHY.';
  return;
 }
 busy=true;
 $('newWhoSubmit').disabled=true;
 $('newWhoError').textContent='';
 try{
  const response=await fetch('/bank/movimenti/save',{
   method:'POST',
   body:new URLSearchParams({
    csrf_token:document.querySelector('meta[name=csrf]').content,
    data:JSON.stringify({
      action:'create_who_and_assign',
      ids:[row.id], name, whyId,
      version:data.catalogVersion,stamp:row.stamp,
      replace:!!row.whoId
    })
   })
  });
  const result=await response.json();
  if(!response.ok)throw Error(result.error||'WHO e WHY non salvati.');
  $('newWhoDialog').close();
  newWhoTarget=null;
  // The row would otherwise disappear from "Da identificare"/"Manca WHY".
  // Display the newly classified WHO immediately after the atomic save.
  tab='Tutti';
  if($('state'))$('state').value='';
  $('search').value=result.whoName;
  await load('WHO '+result.whoName+(result.reused?' riutilizzato':' creato')
       +' e WHY salvato insieme per il movimento #'+row.id+'.',false);
 }catch(error){$('newWhoError').textContent=error.message}
 finally{busy=false;$('newWhoSubmit').disabled=false}
}
"""
    s=replace_once(s,"function init(){",extra+"\nfunction init(){",f)
    # Do not alter the existing matching, searching, or inline picker.
    anchor=" $('viewport').addEventListener('scroll',closeCell);\n"
    init=""" $('newWhoForm').onsubmit=saveNewWhoWithWhy;
 $('newWhoCancel').onclick=()=>$('newWhoDialog').close();
 $('newWhoDialog').oncancel=e=>{if(busy)e.preventDefault();else newWhoTarget=null};
 $('newWhoWhy').onchange=updateNewWhoWhat;
 new MutationObserver(()=>decorateNewWhoChoices()).observe($('choices'),{childList:true});
 document.addEventListener('input',e=>{
  if(cell&&e.target===cell.input)
    queueMicrotask(decorateNewWhoChoices);
 },true);
 document.addEventListener('pointerdown',e=>{
  const target=e.target.closest('#createWhoInline');
  if(!target)return;
  e.preventDefault();e.stopImmediatePropagation();
  if(!cell||cell.button?.dataset.field!=='who')return;
  const tr=cell.host?.closest('tr[data-id]');
  const row=tr?byId.get(Number(tr.dataset.id)):null;
  const typed=cell.input.value.trim();
  closeCell();
  openNewWhoDialog(row,typed);
 },true);
"""
    s=replace_once(s,anchor,anchor+init,f)
    s=replace_once(s,
        " if(cell||$('editor').open||$('consolidationDialog').open)return;",
        " if(cell||$('editor').open||$('consolidationDialog').open||$('newWhoDialog').open)return;",
        f)
    return s


if __name__=='__main__':
    if len(sys.argv)!=7:
        raise SystemExit('usage: patch PY_IN PY_OUT HTML_IN HTML_OUT JS_IN JS_OUT')
    pi,po,hi,ho,ji,jo=map(Path,sys.argv[1:])
    po.write_text(patch_backend(pi.read_text(encoding='utf8')),encoding='utf8')
    ho.write_text(patch_html(hi.read_text(encoding='utf8')),encoding='utf8')
    jo.write_text(patch_js(ji.read_text(encoding='utf8')),encoding='utf8')
    print('BANK_NEW_WHO_WHY_PATCH_OK',po.stat().st_size,ho.stat().st_size,jo.stat().st_size)
