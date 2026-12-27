(() => {
'use strict';
const target=document.getElementById('qp-list'),seed=document.getElementById('qp-seed');
const cfgNode=document.getElementById('qp-config');
if(!target||!seed||!cfgNode)return;
const items=JSON.parse(seed.textContent),cfg=JSON.parse(cfgNode.textContent);
const byId=new Map();
const search=document.getElementById('qp-search'),empty=document.getElementById('qp-empty');
const counter=document.getElementById('qp-saved-count');
const overlay=document.getElementById('qp-wheel-backdrop'),wheel=document.getElementById('qp-wheel-list');
const closeWheel=document.getElementById('qp-wheel-close');
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const norm=x=>String(x||'').normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLocaleLowerCase();
const key=x=>x.kind+':'+x.id;
let current=null;
let searchQuery='';
const numbers=document.createDocumentFragment();
for(let n=1;n<=100;n++){
 const btn=document.createElement('button');
 btn.className='qp-wheel-number';btn.type='button';
 btn.dataset.quantity=String(n);btn.textContent=String(n);
 btn.role='option';btn.setAttribute('aria-label',n+' confezioni');
 numbers.appendChild(btn);
}
wheel.appendChild(numbers);

function status(node,message,kind='neutral'){
 const label=node.querySelector('.qp-status');
 if(label){label.textContent=message;label.dataset.kind=kind;}
}
function priceRef(row){
 if(!row.price)return '—';
 return '$'+row.price;
}
function packRef(row){
 const p=row.packaging;
 if(!p||!p.pack_size)return '—';
 return p.pack_size+(p.stock_unit?' · '+p.stock_unit:'');
}
function build(item){
 const identifier=key(item),value=item.saved?.quantity||null,version=item.saved?.version||0;
 const row={...item,quantity:value,version:Number(version),dirty:false,busy:false,expanded:false};
 byId.set(identifier,row);
 const article=document.createElement('article');
 article.className='qp-item';article.dataset.key=identifier;
 article.dataset.name=norm(item.name+' '+(item.code||''));
 article.dataset.letter=(item.name.charAt(0)||'#').toLocaleUpperCase();
 article.innerHTML=[
 '<div class="qp-row">',
  '<div class="qp-actions">',
   '<button type="button" class="qp-save" title="Salva la quantità" aria-label="Salva '+esc(item.name)+'">Salva</button>',
   '<button type="button" class="qp-info" title="Informazioni sul prodotto" aria-label="Info '+esc(item.name)+'" aria-expanded="false">Info</button>',
  '</div>',
  '<strong class="qp-name">'+esc(item.name)+'</strong>',
  '<span class="qp-pack">'+esc(packRef(item))+'</span>',
  '<span class="qp-price">'+esc(priceRef(item))+'</span>',
  '<button type="button" class="qp-qty" aria-label="Quantità confezioni per '+esc(item.name)+'">'+(value||'—')+'<span class="qp-wheel-chev">⌄</span></button>',
 '</div>',
 '<div class="qp-status" data-kind="'+(value?'saved':'neutral')+'" aria-live="polite">'+
   (value?'Salvato: '+value+' confezioni':'')+'</div>',
 '<section class="qp-detail" hidden aria-label="Dettagli del prodotto"></section>',
 ].join('');
 return article;
}
const fragment=document.createDocumentFragment();
for(const item of items)fragment.appendChild(build(item));
target.appendChild(fragment);

function updateCounter(){
 let count=0;
 for(const row of byId.values())if(row.version>0)count++;
 counter.textContent=count+' quantità salvate';
}
function openWheel(item,node){
 current={item,node};
 document.getElementById('qp-wheel-title').textContent=item.name+' · confezioni';
 for(const button of wheel.children){
   const chosen=Number(button.dataset.quantity)===item.quantity;
   button.setAttribute('aria-selected',chosen?'true':'false');
   button.classList.toggle('is-selected',chosen);
 }
 overlay.hidden=false;
 document.body.classList.add('qp-wheel-open');
 const active=wheel.querySelector('.is-selected')||wheel.querySelector('[data-quantity="1"]');
 requestAnimationFrame(()=>active?.scrollIntoView({block:'center',behavior:'instant'}));
}
function wheelClose(){
 overlay.hidden=true;
 document.body.classList.remove('qp-wheel-open');
 current?.node.querySelector('.qp-qty')?.focus();
 current=null;
}
wheel.addEventListener('click',event=>{
 const button=event.target.closest('[data-quantity]');
 if(!button||!current)return;
 const {item,node}=current;
 item.quantity=Number(button.dataset.quantity);
 item.dirty=item.quantity!==item.saved?.quantity;
 node.querySelector('.qp-qty').innerHTML=String(item.quantity)+'<span class="qp-wheel-chev">⌄</span>';
 node.classList.toggle('qp-dirty',item.dirty);
 status(node,item.dirty?'Modificato · premi Salva':'Quantità già salvata',item.dirty?'dirty':'saved');
 wheelClose();
});
closeWheel.addEventListener('click',wheelClose);
overlay.addEventListener('click',event=>{if(event.target===overlay)wheelClose();});
window.addEventListener('keydown',event=>{if(event.key==='Escape'&&!overlay.hidden)wheelClose();});

async function save(row,node){
 if(row.busy)return;
 if(!row.quantity){
   openWheel(row,node);return;
 }
 row.busy=true;
 const button=node.querySelector('.qp-save');
 button.disabled=true;
 status(node,'Salvataggio…','loading');
 try{
   const params=new URLSearchParams({csrf:cfg.csrf,kind:row.kind,id:String(row.id),
      quantity:String(row.quantity),version:String(row.version)});
   const result=await fetch(cfg.save_url,{method:'POST',
      headers:{'Content-Type':'application/x-www-form-urlencoded','Accept':'application/json'},
      credentials:'same-origin',body:params});
   const data=await result.json();
   if(!result.ok||!data.ok)throw Error(data.error||'Salvataggio non riuscito');
   row.version=data.saved.version;
   row.saved={quantity:data.saved.quantity,version:row.version,
              updated_at:data.saved.updated_at,updated_by:data.saved.updated_by};
   row.dirty=false;node.classList.remove('qp-dirty');
   status(node,'Salvato · '+row.quantity+' confezioni','saved');
   updateCounter();
 }catch(err){status(node,'Errore: '+err.message,'error');}
 finally{row.busy=false;button.disabled=false;}
}
function refCell(title,value){
 return '<div class="qp-detail-line"><span>'+esc(title)+'</span><strong>'+esc(value||'Non registrato')+'</strong></div>';
}
function vendorCard(row,number){
 let html='<article class="qp-vendor-card">';
 html+='<div class="qp-vendor-title"><strong>'+esc(row.supplier)+'</strong>';
 if(number>0)html+='<small>Fornitore alternativo</small>';else html+='<small>Ultimo fornitore registrato</small>';
 html+='</div>';
 html+=refCell('Codice fornitore',row.sku);
 html+=refCell('Descrizione fornitore',row.vendor_description);
 html+=refCell('Confezione da fattura',row.pack_size);
 html+=refCell('Unità da fattura',row.stock_unit);
 html+=refCell('Ultimo prezzo verificato', row.last_price != null ? String.fromCharCode(36)+row.last_price+' (fattura verificata)' : null);
 html+=refCell('Fattura di riferimento',row.price_invoice_number);
 html+=refCell('Data ultimo prezzo verificato',row.last_price_date?.slice(0,10));
 html+=refCell('Giorni consegna',row.delivery_days);
 html+=refCell('Orario consegna',row.delivery_hours);
 if(row.notes)html+=refCell('Note fornitore',row.notes);
 html+='</article>';
 return html;
}
async function info(row,node){
 const panel=node.querySelector('.qp-detail'),button=node.querySelector('.qp-info');
 if(row.expanded){
   panel.hidden=true;row.expanded=false;button.setAttribute('aria-expanded','false');
   return;
 }
 row.expanded=true;panel.hidden=false;button.setAttribute('aria-expanded','true');
 if(panel.dataset.loaded)return;
 panel.innerHTML='<p class="qp-loading">Caricamento informazioni…</p>';
 try{
   const response=await fetch(cfg.info_url_prefix+encodeURIComponent(row.kind)+'/'+encodeURIComponent(row.id)+'/info',
      {credentials:'same-origin',headers:{Accept:'application/json'}});
   const result=await response.json();
   if(!response.ok||result.error)throw Error(result.error||'Dettagli non disponibili');
   let html='<div class="qp-detail-top"><strong>'+esc(result.item.name)+'</strong><span>'+
     esc(result.item.kind)+' · Kitchen ID '+esc(result.item.id)+'</span></div>';
   html+='<p class="qp-detail-note">'+esc(result.selection_basis)+'</p>';
   if(result.preferred){
     html+=vendorCard(result.preferred,0);
   }else{
     html+='<p class="qp-detail-none">Nessun fornitore/packaging associato in Acquisti. Nessun prezzo o orario inventato.</p>';
   }
   if(result.alternatives?.length){
     html+='<h4>Alternative presso altri fornitori</h4><div class="qp-vendor-alternatives">';
     result.alternatives.forEach((v,i)=>html+=vendorCard(v,i+1));
     html+='</div>';
   }else{
     html+='<p class="qp-detail-none">Altri fornitori: nessuna alternativa verificata.</p>';
   }
   html+='<p class="qp-detail-footnote">'+esc(result.price_note)+'</p>';
   panel.innerHTML=html;panel.dataset.loaded='true';
 }catch(err){
   panel.innerHTML='<p class="qp-detail-none">Non è stato possibile leggere le informazioni: '+esc(err.message)+'</p>';
 }
}
target.addEventListener('click',event=>{
 const targetButton=event.target.closest('button');
 if(!targetButton)return;
 const node=targetButton.closest('.qp-item');
 if(!node)return;
 const row=byId.get(node.dataset.key);
 if(!row)return;
 if(targetButton.classList.contains('qp-qty'))openWheel(row,node);
 else if(targetButton.classList.contains('qp-save'))save(row,node);
 else if(targetButton.classList.contains('qp-info'))info(row,node);
});
function visibleRows(){
 const q=norm(search.value.trim());
 let shown=0;
 for(const node of target.children){
   const visible=!q||node.dataset.name.includes(q);
   node.hidden=!visible;
   if(visible)shown++;
 }
 empty.hidden=shown!==0;
}
search.addEventListener('input',visibleRows);
document.getElementById('qp-letters').addEventListener('click',event=>{
 const button=event.target.closest('button[data-letter]');
 if(!button)return;
 // A-Z should jump to the corresponding item even when a search is active.
 search.value='';
 visibleRows();
 const letter=button.dataset.letter;
 const node=[...target.children].find(el=>el.dataset.letter===letter);
 node?.scrollIntoView({behavior:'auto',block:'start'});
});
updateCounter();
})();+row.last_price+' (fattura verificata)':'—');
 html+=refCell('Fattura di riferimento',row.price_invoice_number);
 html+=refCell('Data ultimo prezzo',row.last_price_date?.slice(0,10));
 html+=refCell('Giorni consegna',row.delivery_days);
 html+=refCell('Orario consegna',row.delivery_hours);
 if(row.notes)html+=refCell('Note fornitore',row.notes);
 html+='</article>';
 return html;
}
async function info(row,node){
 const panel=node.querySelector('.qp-detail'),button=node.querySelector('.qp-info');
 if(row.expanded){
   panel.hidden=true;row.expanded=false;button.setAttribute('aria-expanded','false');
   return;
 }
 row.expanded=true;panel.hidden=false;button.setAttribute('aria-expanded','true');
 if(panel.dataset.loaded)return;
 panel.innerHTML='<p class="qp-loading">Caricamento informazioni…</p>';
 try{
   const response=await fetch(cfg.info_url_prefix+encodeURIComponent(row.kind)+'/'+encodeURIComponent(row.id)+'/info',
      {credentials:'same-origin',headers:{Accept:'application/json'}});
   const result=await response.json();
   if(!response.ok||result.error)throw Error(result.error||'Dettagli non disponibili');
   let html='<div class="qp-detail-top"><strong>'+esc(result.item.name)+'</strong><span>'+
     esc(result.item.kind)+' · Kitchen ID '+esc(result.item.id)+'</span></div>';
   html+='<p class="qp-detail-note">'+esc(result.selection_basis)+'</p>';
   if(result.preferred){
     html+=vendorCard(result.preferred,0);
   }else{
     html+='<p class="qp-detail-none">Nessun fornitore/packaging associato in Acquisti. Nessun prezzo o orario inventato.</p>';
   }
   if(result.alternatives?.length){
     html+='<h4>Alternative presso altri fornitori</h4><div class="qp-vendor-alternatives">';
     result.alternatives.forEach((v,i)=>html+=vendorCard(v,i+1));
     html+='</div>';
   }else{
     html+='<p class="qp-detail-none">Altri fornitori: nessuna alternativa verificata.</p>';
   }
   html+='<p class="qp-detail-footnote">'+esc(result.price_note)+'</p>';
   panel.innerHTML=html;panel.dataset.loaded='true';
 }catch(err){
   panel.innerHTML='<p class="qp-detail-none">Non è stato possibile leggere le informazioni: '+esc(err.message)+'</p>';
 }
}
target.addEventListener('click',event=>{
 const targetButton=event.target.closest('button');
 if(!targetButton)return;
 const node=targetButton.closest('.qp-item');
 if(!node)return;
 const row=byId.get(node.dataset.key);
 if(!row)return;
 if(targetButton.classList.contains('qp-qty'))openWheel(row,node);
 else if(targetButton.classList.contains('qp-save'))save(row,node);
 else if(targetButton.classList.contains('qp-info'))info(row,node);
});
function visibleRows(){
 const q=norm(search.value.trim());
 let shown=0;
 for(const node of target.children){
   const visible=!q||node.dataset.name.includes(q);
   node.hidden=!visible;
   if(visible)shown++;
 }
 empty.hidden=shown!==0;
}
search.addEventListener('input',visibleRows);
document.getElementById('qp-letters').addEventListener('click',event=>{
 const button=event.target.closest('button[data-letter]');
 if(!button)return;
 // A-Z should jump to the corresponding item even when a search is active.
 search.value='';
 visibleRows();
 const letter=button.dataset.letter;
 const node=[...target.children].find(el=>el.dataset.letter===letter);
 node?.scrollIntoView({behavior:'auto',block:'start'});
});
updateCounter();
})();