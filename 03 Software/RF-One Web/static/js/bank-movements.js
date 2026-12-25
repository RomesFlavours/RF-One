'use strict';
const $ = id => document.getElementById(id);
const esc = v => String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const norm = v => String(v??'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toUpperCase().trim();
const cmp = new Intl.Collator('it',{numeric:true,sensitivity:'base'}).compare;
const fmt = n => n.toLocaleString('it-IT');
const money = n => (n/100).toLocaleString('it-IT',{minimumFractionDigits:2,maximumFractionDigits:2});
const date = v => v?v.slice(0,10).split('-').reverse().join('/'):'—';
const amount = r => (r.amount>0?'+':'')+money(r.amount)+(r.currency?' '+r.currency:'');
const fields = ['who','why','company'];
const labels = {account:'Conto',who:'WHO',why:'WHY',what:'WHAT',company:'Società',state:'Stato',currency:'Valuta'};
const columns = [
 ['select','',36],['date','Data',92],['account','Conto',128],['description','Descrizione originale',305],
 ['amount','Importo',114],['who','WHO',142],['why','WHY',152],['company','Società',106],
 ['state','Stato',121],['what','WHAT',145],['memo','Memo',175],['id','ID',70]
];
const sourceNames={adp:'ADP',paypal:'PayPal',amazon:'Amazon',zelle:'Zelle'};
const filters=['search','enricher','direction','from','until','min','max',...Object.keys(labels)];
const tabs = {'Tutti':()=>true,'Con spiegazione':r=>r.assigned,'Esaminati':r=>r.reviewed,'Da identificare':r=>!r.whoId&&!r.locked,'Senza WHY':r=>!r.whyId&&!r.locked,
 'Da completare':r=>!['Classificato','Riconciliato'].includes(r.state),
 'Classificati':r=>r.state==='Classificato','Confermati':r=>r.state==='Riconciliato'};

function recurring(description){
 // A display key only. Never assign a WHO or merge transactions from this text.
 let text=norm(description).replace(/\s+/g,' ');
 text=text.replace(/^ORIG CO NAME:\s*/,'').split(/\s+(?:ORIG ID|IND ID|CO ENTRY DESCR|TRACE #|SEC):/)[0];
 const family=text.match(/^(AMZN|AMAZON|PAYPAL|INSTACART)(?=\W|$)/);
 if(family) return family[1]==='AMZN'?'AMAZON':family[1];
 return text.replace(/\s*[*#]\s*[A-Z0-9-]*\d[A-Z0-9-]*.*$/,'')
   .replace(/\s+\d{4,}\b.*$/,'').trim()||text||'Senza descrizione';
}
function totals(rows){
 const out=new Map();
 for(const r of rows){
  const key=r.currency||'Valuta n.d.';
  if(!out.has(key))out.set(key,{income:0,out:0});
  const t=out.get(key);
  if(r.amount<0)t.out-=r.amount;else t.income+=r.amount;
 }
 return [...out].map(([key,t])=>key+' · Entrate '+money(t.income)+'  /  Uscite '+money(t.out)).join('   |   ');
}
function searchChoices(lookup,text){
 const words=norm(text).split(/\s+/);
 return [...lookup].filter(([name])=>words.every(s=>norm(name).includes(s)));
}
function matches(r,f){
 const sources=r.enrichers||[];
 if(f.enricher && !(f.enricher==='any'?sources.length:f.enricher==='none'?!sources.length:sources.includes(f.enricher)))return false;
 return f.search.every(s=>r.index.includes(s)) &&
   Object.keys(labels).every(k=>!f[k]||(f[k]==='~'?!r[k]:r[k]===f[k])) &&
   (!f.direction||(f.direction==='in'?r.amount>0:r.amount<0)) &&
   (!f.from||r.date>=f.from)&&(!f.until||r.date<=f.until)&&
   (f.min===''||r.amount>=Math.round(Number(f.min)*100))&&
   (f.max===''||r.amount<=Math.round(Number(f.max)*100));
}
function grouped(rows,key){
 const groups=new Map();
 for(const r of rows){
  const label=r[key]||'Non assegnato';
  if(!groups.has(label))groups.set(label,[]);
  groups.get(label).push(r);
 }
 return [...groups].map(([label,items])=>({label,items,open:items.filter(r=>!r.locked),
  done:items.filter(r=>r.state==='Classificato'||r.state==='Riconciliato').length,
  amount:items.reduce((a,r)=>a+r.amount,0),currency:new Set(items.map(r=>r.currency)).size===1?items[0].currency:'mixed'}));
}
function plan(rows,edits){
 const changes=[],same=[],conflicts=[];
 for(const r of rows){
  const diff=fields.filter(k=>edits[k]&&edits[k]!==r[k+'Id']);
  if(!diff.length){same.push(r);continue}
  const overwrite=diff.some(k=>r[k+'Id']);
  if(r.locked||(r.reviewed&&diff.some(k=>k!=='company'))||(overwrite&&rows.length>1)||(diff.includes('company')&&r.companyId)){
   conflicts.push(r);continue
  }
  changes.push({r,diff,overwrite});
 }
 return {changes,same,conflicts};
}

let data,byId,filtered=[],groups=[],pageItems=[],tab='Tutti',page=0,sort='date',sign=-1;
let groupSort='count',groupSign=-1,current=null,chosen=new Set(),expanded=new Set(),editing=[],busy=false;
// Keep the one unfinished WHO -> WHY transaction visible until its WHY is saved.
// This is display-only; the server's rules, version checks and writes are unchanged.
let classificationPin=null;
function pinPendingClassification(baseRows,row,pin){
 if(!pin||!row||row.whyId||row.locked||baseRows.some(r=>r.id===row.id))
  return {rows:baseRows,pending:false};
 const rows=baseRows.slice();
 rows.splice(Math.max(0,Math.min(pin.index,rows.length)),0,row);
 return {rows,pending:true};
}
function continueWithWhy(id){
 const row=byId.get(id);
 if(!row||row.whyId||row.locked)return;
 const button=document.querySelector('tr[data-id="'+id+'"] button[data-field="why"]');
 if(button)button.click(); // Reuse the existing descriptive WHY modal.
 else pickWhy(row); // Grouped/paginated view: the same modal, no duplicate editor.
}
let widths=columns.map(c=>c[2]);
let lookup={};
let scope=null,firstLoad=true;
function applyLink(){
 const args=new URLSearchParams(location.search);
 const batch=Number(args.get('batch_id')),account=Number(args.get('payment_instrument_id'));
 const y=Number(args.get('year')),m=Number(args.get('month'));
 const view=args.get('view');
 if(args.get('q'))$('search').value=args.get('q');
 if(y>1900&&y<2200&&m>=1&&m<=12){
  const ym=y+'-'+String(m).padStart(2,'0')+'-';
  $('from').value=ym+'01';$('until').value=ym+new Date(y,m,0).getDate();
  $('advanced').hidden=false;$('more').setAttribute('aria-expanded','true');
 }
 const target=Number(location.hash.match(/^#t-(\d+)$/)?.[1]);
 const labels=[];
 if(target)labels.push('Movimento #'+target);
 if(batch)labels.push('File #'+batch);
 if(account)labels.push(data.rows.find(r=>r.accountId===account)?.account||'Conto #'+account);
 if(view==='reconciled')labels.push('Con spiegazione');
 if(view==='open'||view==='to_reconcile')labels.push('Da riconciliare');
 if(labels.length){
  scope=r=>(!target||r.id===target)&&(!batch||r.batchId===batch)&&(!account||r.accountId===account)&&
    (view!=='reconciled'||r.assigned)&&(!['open','to_reconcile'].includes(view)||!r.assigned);
  $('scope').hidden=false;$('scope').textContent=labels.join(' · ')+' · Azzera filtri per vedere tutto';
 }
}
const editable=r=>!r.locked;
function notice(msg='',ok=false){
 $('notice').textContent=msg;$('notice').hidden=!msg;$('notice').className=ok?'ok':'';
}
function options(items){return items.map(([value,label])=>'<option value="'+esc(value)+'">'+esc(label)+'</option>').join('')}
function populate(){
 for(const [key,label] of Object.entries(labels)){
  const old=$(key).value;
  const choices=[...new Set(data.rows.map(r=>r[key]).filter(Boolean))].sort(cmp);
  $(key).innerHTML=options([['',label+' · tutti'],['~','Senza '+label],...choices.map(v=>[v,v])]);
  if(old&&!choices.includes(old)&&old!=='~') $(key).add(new Option(old,old));
  $(key).value=old;
 }
 for(const k of fields){
  const items=Object.entries(data.catalog[k]).map(([id,v])=>[Number(id),k==='why'?v.name+' · '+v.code:v]).sort((a,b)=>cmp(a[1],b[1]));
  const unique=new Map();
  for(const [,name] of items) unique.set(norm(name),(unique.get(norm(name))||0)+1);
  lookup[k]=new Map(items.map(([id,name])=>[unique.get(norm(name))>1?name+' · #'+id:name,id]));
  if(k==='company')$('setcompany').innerHTML=options([['','Lascia invariata'],...items]);
  else if(k!=='why') $(k+'s').innerHTML=[...lookup[k].keys()].map(v=>'<option value="'+esc(v)+'"></option>').join('');
 }
}
async function load(message='',keepPage=false,continueId=null){
 if(continueId)classificationPin={id:continueId,index:Math.max(0,filtered.findIndex(r=>r.id===continueId))};
 $('reload').disabled=true;
 try{
  const res=await fetch('/bank/movimenti/data',{cache:'no-store'});
  if(!res.ok)throw Error('Impossibile leggere i movimenti. Riprova con Aggiorna.');
  data=await res.json();
  byId=new Map();
  for(const r of data.rows){
   r.index=norm([r.id,r.description,r.account,r.who,r.why,r.company,r.memo,r.extra,r.reference,r.what,r.file].join(' '));
   r.recurring=recurring(r.description);r.month=r.date.slice(0,7);byId.set(r.id,r);
  }
  chosen.clear();populate();if(firstLoad){applyLink();firstLoad=false}refresh(!keepPage);notice(message,true);
  if(current&&byId.has(current))details(current);
 }catch(e){notice((message?message+' ':'')+e.message)}
 finally{$('reload').disabled=false}
}
function refresh(reset=true){
 if(!data)return;
 const f=Object.fromEntries(filters.map(k=>[k,$(k).value]));
 f.search=norm(f.search).split(/\s+/);
 const rows=data.rows.filter(r=>(!scope||scope(r))&&matches(r,f));
 $('tabs').innerHTML=Object.entries(tabs).map(([k,fn])=>'<button data-tab="'+k+'" aria-pressed="'+(tab===k)+'">'+k+' <b>'+fmt(rows.filter(fn).length)+'</b></button>').join('');
 const ordinary=rows.filter(tabs[tab]);
 ordinary.sort((a,b)=>sign*((typeof a[sort]==='number'?a[sort]-b[sort]:cmp(a[sort]||'',b[sort]||''))||a.id-b.id));
 const pinnedRow=classificationPin&&byId.get(classificationPin.id);
 const continuation=pinPendingClassification(ordinary,pinnedRow,classificationPin);
 filtered=continuation.rows;
 if(classificationPin&&(!pinnedRow||pinnedRow.whyId||pinnedRow.locked))classificationPin=null;
 const allowed=new Set(filtered.map(r=>r.id));
 for(const id of chosen)if(!allowed.has(id))chosen.delete(id);
 if(current&&!allowed.has(current))closeDetails();
 const key=$('group').value;
 groups=key?grouped(filtered,key):[];
 if(key&&classificationPin){
  const pendingGroup=groups.find(g=>g.items.some(r=>r.id===classificationPin.id));
  if(pendingGroup)expanded.add(pendingGroup.label);
 }
 groups.sort((a,b)=>groupSign*(groupSort==='label'?cmp(a.label,b.label):groupSort==='amount'?a.amount-b.amount:
   groupSort==='done'?a.done-b.done:a.items.length-b.items.length)||cmp(a.label,b.label));
 $('count').textContent=fmt(ordinary.length)+' movimenti'+(key?' · '+fmt(groups.length)+' gruppi':'')+
  (continuation.pending?' · 1 in lavorazione':'');
 // Do not include the pinned exception in totals or tab counts.
 $('totals').textContent=totals(ordinary);
 $('hint').textContent=classificationPin?'Completa il WHY del movimento in lavorazione; poi i filtri si aggiorneranno.':
  key?'Apri un gruppo per controllare le righe prima di classificarle.':
  'Clic sulla descrizione per i dettagli · Clic su WHO o WHY per cercare';
 const active=['min','max','from','until','who','why','what','state','currency'].filter(k=>f[k]).length;
 $('more').textContent='Altri filtri'+(active?' ('+active+')':'');
 if(reset){page=0;$('viewport').scrollTop=0}
 render();
}
function resize(){
 $('cols').innerHTML=widths.map(w=>'<col style="width:'+w+'px">').join('');
 $('table').style.minWidth=widths.reduce((a,b)=>a+b,0)+'px';
}
function check(rows,attr,title){
 const n=rows.filter(r=>chosen.has(r.id)).length;
 return '<input type="checkbox" '+attr+' aria-label="'+esc(title)+'" '+(!rows.length?'disabled':n===rows.length?'checked':n?'data-partial':'')+'>';
}
function rowHtml(r){
 const badge=r.locked?(r.state==='Riconciliato'?'good':'hold'):r.state==='Classificato'?'ready':'';
 return '<tr data-id="'+r.id+'" class="'+(chosen.has(r.id)?'checked ':'')+(current===r.id?'focus':'')+'">'+columns.map(([k])=>{
  const val=r[k]||'';
  if(k==='select')return '<td>'+(r.locked?'<span title="'+esc(r.locked)+'" aria-label="Protetto">◆</span>':check([r],'data-pick="'+r.id+'"','Seleziona '+r.id))+'</td>';
  if(k==='state')return '<td title="'+esc(r.locked||r.state)+'"><span class="badge '+badge+'">'+esc(r.state)+'</span></td>';
  if(k==='amount')return '<td class="amount '+(r.amount>0?'positive':'')+'">'+esc(amount(r))+'</td>';
  if(k==='date')return '<td>'+date(r.date)+'</td>';
  if(k==='description')return '<td><button data-detail="'+r.id+'" title="'+esc(val)+'">'+(r.enrichers||[]).map(k=>'<span class="source-tag">'+esc(sourceNames[k]||k)+'</span>').join('')+esc(val||'Senza descrizione')+'</button></td>';
  if(k==='who'&&!r.whoId&&r.whoHint&&!r.locked){
   const hint=r.whoHint;
   return '<td><button class="edit who-suggested" data-auto-who="'+r.id+'" '+
    'title="WHO suggerito da '+hint.examples+' movimenti dello stesso conto e identificativo ACH; non confermato. Clic per salvare la proposta.">'+
    esc(hint.name)+' · suggerito</button></td>';
  }
  const suggestion=k==='company'&&r.suggestion?r.suggestion+' *':'';
  if(fields.includes(k)&&!r.locked&&(!r.reviewed||k==='company')&&!(k==='company'&&r.companyId))
   return '<td><button class="edit '+(!val?'empty':'')+'" data-field="'+k+'" title="'+esc(val||suggestion||'Assegna '+labels[k])+'">'+esc(val||suggestion||'+ '+labels[k])+'</button></td>';
  return '<td title="'+esc(val)+'">'+esc(val||'—')+'</td>';
 }).join('')+'</tr>';
}
function groupHtml(g,n){
 const open=expanded.has(g.label);
 return '<tr class="group"><td>'+check(g.open,'data-group="'+n+'"','Seleziona gruppo '+g.label)+'</td>'+
 '<td colspan="3"><button data-expand="'+n+'" aria-expanded="'+open+'" title="'+esc(g.label)+'">'+(open?'▾ ':'▸ ')+esc(g.label)+' · '+fmt(g.items.length)+'</button></td>'+
 '<td class="amount" title="'+esc(totals(g.items))+'">'+(g.currency==='mixed'?'Più valute':esc(amount(g)))+'</td>'+
 '<td colspan="2">'+g.done+' completati · '+(g.items.length-g.done)+' da lavorare</td>'+
 '<td colspan="5" title="'+esc(totals(g.items))+'">'+esc(totals(g.items))+'</td></tr>'+
 (open?g.items.map(rowHtml).join(''):'');
}
function render(){
 closeCell();
 const groupedMode=!!$('group').value,source=groupedMode?groups:filtered,size=Number($('size').value);
 const pages=Math.max(1,Math.ceil(source.length/size));page=Math.min(page,pages-1);
 const start=page*size, slice=source.slice(start,start+size);
 pageItems=groupedMode?slice.flatMap(g=>g.open):slice.filter(editable);
 $('head').innerHTML='<tr>'+columns.map(([k,title],i)=>{
  if(!i)return '<th>'+check(pageItems,'id="pageCheck"','Seleziona le righe modificabili della pagina')+'</th>';
  const groupKey=groupedMode?({description:'label',amount:'amount',state:'done',date:'count'})[k]:null;
  const order=groupKey?(groupSort===groupKey?groupSign:0):(sort===k?sign:0);
  if(groupedMode&&k==='date')title='N. righe';
  return '<th><button data-sort="'+k+'" data-gsort="'+(groupKey||'')+'">'+title+(order>0?' ↑':order<0?' ↓':'')+'</button><span class="grip" data-col="'+i+'"></span></th>';
 }).join('')+'</tr>';
 $('body').innerHTML=groupedMode?slice.map((g,i)=>groupHtml(g,start+i)).join(''):slice.map(rowHtml).join('');
 document.querySelectorAll('[data-partial]').forEach(e=>e.indeterminate=true);
 $('blank').hidden=source.length>0;
 $('range').textContent=source.length?(start+1)+'–'+(start+slice.length)+' di '+fmt(source.length)+(groupedMode?' gruppi':''):'0 righe';
 $('pagerInfo').textContent='Pagina '+(page+1)+' / '+pages;
 $('prev').disabled=!page;$('next').disabled=page>=pages-1;
 $('selection').hidden=!chosen.size;
 $('selected').textContent=fmt(chosen.size)+' selezionati';
 $('all').textContent='Seleziona tutti i filtrati modificabili ('+fmt(filtered.filter(editable).length)+')';
 const hints=[...chosen].map(id=>byId.get(id)).filter(r=>r&&!r.locked&&!r.whoId&&r.whoHint);
 $('applyWho').hidden=!hints.length;
 $('applyWho').textContent='Applica WHO suggeriti ('+fmt(hints.length)+')';
}
function details(id){
 current=id;
 const r=byId.get(id);
 $('drawer').hidden=false;
 $('drawer').innerHTML='<div class="line"><h2>Movimento #'+id+'</h2><button id="closeDetail">Chiudi</button></div><p class="amount">'+esc(amount(r))+'</p><b>'+esc(r.description)+'</b>'+
 [['Data e conto',date(r.date)+' · '+r.account],['Valuta',r.currency||'Da verificare'],['Riferimento',r.reference],['Memo bancario',r.memo],['Dettaglio collegato',r.extra],['Estratto',(r.file||'')+(r.line?' · riga '+r.line:'')],['WHO',r.who||(r.whoHint?r.whoHint.name+' (proposta automatica da verificare)':'')],['WHY',r.why],['WHAT',r.what],['Società',r.company],['Suggerita dal conto',r.suggestion],['Stato',r.locked||r.state]].filter(([,v])=>v).map(([k,v])=>'<h3>'+k+'</h3><p>'+esc(v)+'</p>').join('')+
 '<hr><div class="line">'+(!r.locked?'<button class="primary" id="editRow">Classifica</button>':'')+(r.state==='Classificato'&&!r.locked?'<button id="reconcile">Riconcilia…</button>':'')+'<a href="/bank/configuration">Configurazione</a></div>';
 $('closeDetail').onclick=closeDetails;
 if($('reconcile'))$('reconcile').onclick=()=>{
  $('confirmation').reset();$('confirmError').textContent='';
  $('facts').innerHTML='<b>#'+r.id+' · '+date(r.date)+' · '+esc(r.account)+' · '+esc(amount(r))+'</b><p>'+esc(r.description)+'</p>'+
   [['Valuta',r.currency||'Da verificare'],['WHO',r.who||(r.whoHint?r.whoHint.name+' (proposta automatica da verificare)':'')],['WHY',r.why],['WHAT',r.what],['Società',r.company]].map(([k,v])=>'<p><b>'+k+'</b> · '+esc(v)+'</p>').join('');
  $('confirmDialog').showModal();
 };
 if($('editRow'))$('editRow').onclick=()=>openEditor([r]);
 render();
}
function closeDetails(){current=null;$('drawer').hidden=true;if(data)render()}

function openEditor(rows,key='who'){
 if(!rows.length||busy)return;
 editing=rows.slice();
 $('form').reset();
 const protectedNames=rows.length===1&&rows[0].reviewed;
 $('setwho').disabled=$('setwhy').disabled=protectedNames;
 if(protectedNames)key='company';
 $('setcompany').disabled=rows.length===1&&!!rows[0].companyId;
 $('editor').showModal();
 preview();$('set'+key).focus();
}
function edits(){
 const out={};
 for(const k of fields){
  const v=$('set'+k).value.trim();
  if(!v)continue;
  out[k]=k==='company'?Number(v):lookup[k].get(v);
 }
 return out;
}
function warning(msg){
 $('warning').textContent=msg;$('warning').hidden=!msg;
}
function preview(){
 const e=edits(),p=plan(editing,e);
 const changed=p.changes.some(c=>c.overwrite);
 const error=Object.keys(e).find(k=>!e[k]);
 const blocked=new Set(p.conflicts.map(r=>r.id));
 const changedIds=new Set(p.changes.map(c=>c.r.id));
 $('editTitle').textContent=editing.length===1?'Movimento #'+editing[0].id:'Classifica '+fmt(editing.length)+' movimenti';
 $('derived').textContent='WHAT · '+(e.why?data.catalog.why[e.why].what||'Causale provvisoria, destinazione da completare':'Derivato dalla causale');
 $('summary').textContent=totals(editing);
 $('replaceLabel').hidden=!changed;
 $('preview').innerHTML=editing.map(r=>{
  const values=fields.map(k=>{
   const v=k==='why'?data.catalog.why[e[k]]?.name:data.catalog[k][e[k]];
   const before=r[k]||'—';
   return esc(labels[k])+' '+esc(before)+(v&&r[k+'Id']!==e[k]?' → <b>'+esc(v)+'</b>':'');
  });
  return '<div>'+(editing.length>1?'<button type="button" data-remove="'+r.id+'">Escludi</button>':'')+
   '<b>'+date(r.date)+' · '+esc(amount(r))+'</b> · '+esc(r.description)+'<br>'+values.join(' · ')+
   (blocked.has(r.id)?'<br><b>Valore esistente da proteggere</b>':Object.keys(e).length&&!changedIds.has(r.id)?' · Invariato':'')+'</div>';
 }).join('');
 let reason=error?'Scegli '+labels[error]+' dall’elenco.':p.conflicts.length?'Escludi le righe con valori diversi già presenti. Le correzioni si fanno singolarmente.':'';
 if(!reason&&e.who&&editing.some(r=>norm(r.description).includes('ADP WAGE')&&r.whoId!==e.who))
  reason='Escludi i gruppi paghe ADP prima di assegnare un singolo beneficiario.';
 if(!reason&&e.who&&norm(data.catalog.who[e.who]).includes('PAYPAL')&&editing.some(r=>norm(r.description).includes('PAYPAL')&&r.whoId!==e.who))
  reason='Scegli il beneficiario effettivo del pagamento PayPal.';
 warning(reason);
 $('saveSummary').textContent=fmt(p.changes.length)+' da modificare · '+fmt(p.same.length)+' invariati';
 $('submit').textContent='Salva nella copia ('+fmt(p.changes.length)+')';
 $('submit').disabled=busy||!!reason||!p.changes.length||(changed&&!$('replace').checked);
}
async function save(event){
 event.preventDefault();
 if(busy||$('submit').disabled)return;
 const payload={ids:editing.map(r=>r.id),version:data.version,edits:edits(),note:$('note').value,replace:$('replace').checked};
 const continueId=editing.length===1&&!editing[0].whyId&&payload.edits.who&&!payload.edits.why?editing[0].id:null;
 let nextWhy=null;
 busy=true;$('form').inert=true;$('submit').textContent='Salvataggio…';
 try{
  const res=await fetch('/bank/movimenti/save',{method:'POST',body:new URLSearchParams({
   csrf_token:document.querySelector('meta[name=csrf]').content,data:JSON.stringify(payload)})});
  if(!res.headers.get('content-type')?.includes('json'))throw Error('Controlla la sessione e aggiorna la pagina.');
  const result=await res.json();
  if(!res.ok)throw Error(result.error);
  $('editor').close();
  await load(fmt(result.saved)+' movimenti aggiornati nella copia. Conferma contabile separata.'+propagationMessage(result),true,continueId);
  nextWhy=continueId;
 }catch(e){busy=false;preview();warning(e.message)}
 finally{busy=false;$('form').inert=false;if(nextWhy)continueWithWhy(nextWhy)}
}
async function applyWhoSuggestions(){
 const rows=[...chosen].map(id=>byId.get(id)).filter(r=>r&&!r.locked&&!r.whoId&&r.whoHint);
 if(busy||!rows.length)return;
 if(!confirm('Applicare '+fmt(rows.length)+' proposte WHO? Non vengono confermati WHY o movimenti contabili.'))return;
 busy=true;$('applyWho').disabled=true;
 try{
  const response=await fetch('/bank/movimenti/save',{method:'POST',body:new URLSearchParams({
    csrf_token:document.querySelector('meta[name=csrf]').content,
    data:JSON.stringify({action:'apply_who_suggestions',ids:rows.map(r=>r.id),version:data.version})})});
  const result=await response.json();
  if(!response.ok)throw Error(result.error||'Proposte WHO non applicate.');
  await load(fmt(result.saved)+' proposte WHO salvate. WHY e conferma contabile restano da verificare.',true);
 }catch(error){notice(error.message)}
 finally{busy=false;$('applyWho').disabled=false}
}

async function reconcile(event){
 event.preventDefault();
 if(busy||!current||!$('verified').checked)return;
 busy=true;$('confirmation').inert=true;
 try{
  const res=await fetch('/bank/movimenti/save',{method:'POST',body:new URLSearchParams({
   csrf_token:document.querySelector('meta[name=csrf]').content,
   data:JSON.stringify({action:'reconcile',ids:[current],checked:true,version:data.version})})});
  if(!res.ok)throw Error((await res.json()).error);
  $('confirmDialog').close();
  await load('Movimento #'+current+' riconciliato nella copia.',true);
 }catch(e){$('confirmError').textContent=e.message}
 finally{busy=false;$('confirmation').inert=false}
}

// Edit in the selected cell. Saving a replacement always goes through the preview.
let cell=null;
function closeCell(){
 if(!cell)return;
 const old=cell;cell=null;
 old.host.replaceChildren(old.button);
 $('choices').hidden=true;
 $('choices').replaceChildren();$('choices').onclick=null;
}
function propagationMessage(result){
 const n=result.propagated||0;
 return n===1?' Aggiornato un altro movimento.':n?' Aggiornati altri '+fmt(n)+' movimenti.':'';
}
async function commitCell(row,key,id,replace=false){
 if(busy)return;
 const payload={ids:[row.id],version:data.version,edits:{[key]:id},replace};
 const continueId=key==='who'&&!row.whyId?row.id:null;
 let nextWhy=null;
 closeCell();busy=true;notice('Salvataggio…',true);
 try{
  const res=await fetch('/bank/movimenti/save',{method:'POST',body:new URLSearchParams({
   csrf_token:document.querySelector('meta[name=csrf]').content,data:JSON.stringify(payload)})});
  if(!res.headers.get('content-type')?.includes('json'))throw Error('Controlla la sessione e aggiorna la pagina.');
  const result=await res.json();
  if(!res.ok)throw Error(result.error);
  await load(key.toUpperCase()+' salvato per il movimento #'+row.id+'.'+propagationMessage(result),true,continueId);
  nextWhy=continueId;
 }catch(e){notice(e.message)}
 finally{busy=false;if(nextWhy)continueWithWhy(nextWhy)}
}
function pickWhy(row){
 const panel=$('whyPicker'), query=$('whyQuery'), options=$('whyOptions'), save=$('whySave');
 const initial=row?row.whyId:edits().why;
 let selected=initial;
 const catalog=data.catalog.why;
 const items=[...lookup.why].map(([label,id])=>({label,id,...catalog[id]}));
 $('whyContext').textContent=row?[date(row.date),row.account,row.who||row.description,amount(row)].join(' · '):fmt(editing.length)+' movimenti selezionati';
 query.value='';
 function draw(){
  const words=norm(query.value).split(/ +/);
  const visible=items.filter(y=>words.every(w=>norm([y.name,y.code,y.description,y.what].join(' ')).includes(w)));
  $('whyCount').textContent=visible.length+' / '+items.length;
  options.innerHTML=visible.map(y=>'<button type="button" class="wp-row" data-reason="'+y.id+'" aria-pressed="'+(y.id===selected)+'"><span>'+esc(y.name)+(y.description?'<span class="cp-sub">'+esc(y.description)+'</span>':'')+'</span><span>'+esc(y.what||'—')+'</span></button>').join('')||'<div class="wp-empty">Nessun WHY trovato.</div>';
  $('whyList').scrollTop=0;
  update();
 }
 function update(){
  $('whySelected').textContent=selected?catalog[selected].name:'Scegli una causale';
  save.disabled=!selected||selected===initial||!options.querySelector('[data-reason="'+selected+'"]');
  save.textContent=row?(initial?'Sostituisci WHY':'Salva WHY'):'Seleziona';
 }
 options.onclick=e=>{
  const b=e.target.closest('button[data-reason]');if(!b)return;
  options.querySelector('[aria-pressed=true]')?.setAttribute('aria-pressed','false');
  selected=Number(b.dataset.reason);b.setAttribute('aria-pressed','true');update();
 };
 query.oninput=draw;
 query.onkeydown=e=>{if(e.key==='Escape'){e.preventDefault();panel.close();return}if(['ArrowDown','Enter'].includes(e.key)){e.preventDefault();options.querySelector('button')?.focus()}};
 options.onkeydown=e=>{
  if(e.key==='ArrowDown'||e.key==='ArrowUp'){
   e.preventDefault();(e.key==='ArrowDown'?e.target.nextElementSibling:e.target.previousElementSibling||query)?.focus();
  }
 };
 $('whyCancel').onclick=()=>panel.close();
 save.onclick=()=>{
  if(save.disabled)return;
  panel.close();
  if(row)commitCell(row,'why',selected,!!initial);
  else{$('setwhy').value=items.find(y=>y.id===selected).label;$('setwhy').dispatchEvent(new Event('input'))}
 };
 draw();panel.showModal();query.focus();options.querySelector('[aria-pressed=true]')?.scrollIntoView({block:'center'});
}
function editCell(button,r,key){
 closeCell();
 if(busy||r.locked||r.reviewed)return;
 if(key==='why')return pickWhy(r);
 const host=button.parentElement,input=document.createElement('input'),list=$('choices');
 input.type='search';input.className='cell-search';input.autocomplete='off';
 input.placeholder=r[key]||'Cerca '+key.toUpperCase();
 input.setAttribute('aria-label','Cerca '+key.toUpperCase()+' per il movimento '+r.id);
 input.setAttribute('role','combobox');input.setAttribute('aria-controls','choices');
 input.setAttribute('aria-autocomplete','list');input.setAttribute('aria-expanded','true');
 cell={button,host,input};host.replaceChildren(input);
 let active=0,items=[],pending=null;
 function place(){
  const box=input.getBoundingClientRect();
  const width=Math.min(365,innerWidth-18);
  list.style.width=width+'px';
  list.style.left=Math.max(8,Math.min(innerWidth-width-9,box.left))+'px';
  const above=box.bottom>innerHeight/2;
  list.style.top=above?'auto':(box.bottom+3)+'px';
  list.style.bottom=above?(innerHeight-box.top+3)+'px':'auto';
  list.style.maxHeight=Math.max(90,Math.min(280,(above?box.top:innerHeight-box.bottom)-10))+'px';
 }
 function highlight(i){
  active=Math.max(0,Math.min(i,items.length-1));
  [...list.children].forEach((el,n)=>el.setAttribute('aria-selected',String(active===n)));
  if(items.length){
   input.setAttribute('aria-activedescendant','opt-'+active);
   list.children[active].scrollIntoView({block:'nearest'});
  }else input.removeAttribute('aria-activedescendant');
 }
 function search(){
  pending=null;
  items=searchChoices(lookup[key],input.value);
  list.innerHTML=items.length?items.map(([name,id],n)=>'<button tabindex="-1" type="button" role="option" id="opt-'+n+'" data-index="'+n+'">'+esc(name)+(id===r[key+'Id']?' ✓':'')+'</button>').join(''):'<span>Nessun risultato</span>';
  list.hidden=false;place();highlight(0);
 }
 function choose(n){
  if(pending){commitCell(r,key,pending);return}
  if(!items[n])return;
  const [name,id]=items[n];
  if(!r[key+'Id']){
   pending=id;input.value=name;
   const dest=key==='why'?data.catalog.why[id].what:'';
   list.innerHTML='<button type="button" role="option" id="opt-0" data-index="0">Salva '+key.toUpperCase()+' · '+esc(name)+(dest?'<br>WHAT · '+esc(dest):'')+'</button><span class="sub">Invio per salvare · Esc per annullare</span>';
   list.scrollTop=0;place();highlight(0);return;
  }
  closeCell();button.focus({preventScroll:true});
  if(r[key+'Id']===id)return;
  openEditor([r],key);
  $('set'+key).value=name;
  preview();$('submit').focus();
 }
 input.oninput=search;
 input.onkeydown=e=>{
  if(['ArrowUp','ArrowDown','Enter','Escape'].includes(e.key)){
   e.preventDefault();e.stopPropagation();
   if(e.key==='Escape'){closeCell();button.focus({preventScroll:true})}
   else if(e.key==='Enter')choose(active);
   else if(!pending)highlight(active+(e.key==='ArrowDown'?1:-1));
  }
 };
 list.onmousedown=e=>e.preventDefault();
 list.onclick=e=>{const b=e.target.closest('[data-index]');if(b)choose(+b.dataset.index)};
 input.onblur=()=>{if(cell?.input===input)closeCell()};
 input.focus({preventScroll:true});search();
}

function init(){
 window.addEventListener('resize',closeCell);
 $('viewport').addEventListener('scroll',closeCell);

 $('confirmation').onsubmit=reconcile;
 $('back').onclick=()=>$('confirmDialog').close();
 $('confirmDialog').oncancel=e=>{if(busy)e.preventDefault()};
 resize();
 $('table').onchange=event=>{
  const el=event.target;if(el.type!=="checkbox")return;
  const rows=el.id==='pageCheck'?pageItems:el.hasAttribute('data-group')?groups[el.dataset.group].open:[byId.get(+el.dataset.pick)];
  for(const r of rows)if(el.checked)chosen.add(r.id);else chosen.delete(r.id);
  render();
 };
 $('table').onclick=event=>{
  const b=event.target.closest('button');if(!b)return;
  const a=b.dataset;
  if(a.sort){
   if(a.gsort){groupSign=groupSort===a.gsort?-groupSign:1;groupSort=a.gsort}
   else{sign=sort===a.sort?-sign:1;sort=a.sort}
   refresh();
  }else if(a.expand!==undefined){
   const g=groups[a.expand];if(expanded.has(g.label))expanded.delete(g.label);else expanded.add(g.label);render();
  }else if(a.detail)details(+a.detail);
  else if(a.autoWho){
   const row=byId.get(+a.autoWho);if(row?.whoHint&&!row.locked&&!row.whoId)commitCell(row,'who',row.whoHint.id);
  }
  else if(a.field){
   const row=byId.get(+b.closest('tr').dataset.id);
   if(a.field==='company')openEditor([row],a.field);else editCell(b,row,a.field);
  }
 };
 $('head').onpointerdown=ev=>{
  const i=ev.target.dataset.col;if(!i)return;
  ev.preventDefault();
  const start=ev.clientX,w=$('head').querySelectorAll('th')[i].offsetWidth;
  document.onpointermove=e=>{widths[i]=Math.max(66,Math.min(950,w+e.clientX-start));resize()};
  document.onpointerup=document.onpointercancel=()=>{document.onpointermove=document.onpointerup=document.onpointercancel=null};
 };
 $('widths').onclick=()=>{widths=columns.map(c=>c[2]);resize()};
 $('tabs').onclick=e=>{const b=e.target.closest('[data-tab]');if(b){tab=b.dataset.tab;refresh()}};
 $('reload').onclick=()=>load();
 $('size').onchange=()=>refresh();
 $('group').onchange=()=>{expanded.clear();groupSort='count';groupSign=-1;refresh()};
 $('prev').onclick=()=>{page--;render();$('viewport').scrollTop=0};
 $('next').onclick=()=>{page++;render();$('viewport').scrollTop=0};
 $('more').onclick=()=>{$('advanced').hidden=!$('advanced').hidden;$('more').setAttribute('aria-expanded',String(!$('advanced').hidden))};
 $('reset').onclick=()=>{scope=null;$('scope').hidden=true;history.replaceState(null,'',location.pathname);for(const k of filters)$(k).value='';tab='Tutti';$('group').value='';expanded.clear();chosen.clear();refresh();notice()};
 let timer;
 for(const k of filters)$(k).oninput=()=>{
  clearTimeout(timer);notice();
  if(k==='search')timer=setTimeout(()=>refresh(),140);else refresh()
 };
 $('clear').onclick=()=>{chosen.clear();render()};
 $('all').onclick=()=>{chosen=new Set(filtered.filter(editable).map(r=>r.id));render()};
 $('applyWho').onclick=applyWhoSuggestions;
 $('bulk').onclick=()=>openEditor(filtered.filter(r=>chosen.has(r.id)));
 $('cancel').onclick=()=>$('editor').close();
 $('editor').oncancel=e=>{if(busy)e.preventDefault()};
 $('preview').onclick=e=>{
  if(e.target.dataset.remove){
   const id=+e.target.dataset.remove;
   editing=editing.filter(r=>r.id!==id);chosen.delete(id);
   $('replace').checked=false;preview();render();
  }
 };
 for(const k of fields)$('set'+k).oninput=()=>{$('replace').checked=false;preview()};
 $('replace').onchange=preview;
 $('form').onsubmit=save;
 $('setwhy').onclick=()=>pickWhy(null);
 $('setwhy').onkeydown=e=>{
  if(['Enter',' '].includes(e.key)){e.preventDefault();pickWhy(null)}
  if(['Delete','Backspace'].includes(e.key)){$('setwhy').value='';$('setwhy').dispatchEvent(new Event('input'))}
 };
 document.onkeydown=e=>{
  if($('whyPicker').open)return;
  if(cell||$('editor').open||$('confirmDialog').open)return;
  if(e.key==='Escape')closeDetails();
  if(e.key==='/'&&!['INPUT','SELECT','TEXTAREA'].includes(e.target.tagName)){e.preventDefault();$('search').focus()}
 };
 load();
}
if(typeof document!=='undefined')init();
if(typeof module!=='undefined')module.exports={searchChoices,recurring,matches,grouped,totals,plan,filters,pinPendingClassification};
