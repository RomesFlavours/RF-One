(() => {
'use strict';
const form=document.getElementById('planning-form'),seed=document.getElementById('planning-seed');
if(!form||!seed)return;
const data=JSON.parse(seed.textContent),items=data.items||[],stats=data.stats||{};
const list=document.getElementById('planning-items'),supplier=document.getElementById('planning-supplier');
const company=document.getElementById('planning-company'),location=document.getElementById('planning-location');
const days=document.getElementById('planning-days'),search=document.getElementById('planning-search');
const empty=document.getElementById('planning-empty'),hint=document.getElementById('planning-supplier-hint');
const countEl=document.getElementById('planning-selected-count'),packsEl=document.getElementById('planning-package-count');
const issueEl=document.getElementById('planning-issue-count');
const rows=new Map();
const key=x=>x.kind+':'+x.id;
const safe=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num=x=>x===''||x==null?null:Number(x);
const valid=x=>x!==null&&Number.isFinite(x)&&x>=0;
const show=x=>Number.isFinite(x)?String(Math.round(x*10000)/10000):'';
const norm=x=>String(x||'').normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLocaleLowerCase();
const stockUnits=['','ea','g','kg','lb','oz','l','ml','bottle','portion'];
const packUnits=['','case','pack','box','bag','bottle','pail','tub','tray','ea','roll'];
let filter='COMPONENT',term='',packageMap={},sequence=0;

function options(values){
 return values.map(x=>'<option value="'+safe(x)+'">'+safe(x||'Choose unit')+'</option>').join('');
}
function createRow(item){
 const id=key(item);
 const state={...item,key:id,selected:false,available:'',buy_units:'',unit:'',
             units_per_pack:'',pack_unit:'',sku:'',notes:'',manual:false};
 rows.set(id,state);
 const el=document.createElement('article');el.className='planning-item';
 el.dataset.key=id;el.dataset.letter=(item.name[0]||'#').toUpperCase();
 el.dataset.find=norm(item.name+' '+item.code+' '+item.kind);
 el.innerHTML=[
 '<div class="planning-item-top"><label class="planning-check">',
 '<input type="checkbox" class="planning-tick" aria-label="Buy '+safe(item.name)+'">',
 '<span class="planning-item-name">'+safe(item.name)+'</span></label>',
 '<span class="planning-item-kind">'+(item.kind==='COMPONENT'?'Ingredient':'Dish / Recipe')+'</span></div>',
 '<div class="planning-item-fields" hidden>',
 '<div class="planning-stock-grid">',
 '<label>Present NOW<input data-field="available" type="number" min="0" step="0.0001" inputmode="decimal" placeholder="Physical count"></label>',
 '<label>Unit<select data-field="unit">'+options(stockUnits)+'</select></label>',
 '<div class="planning-proposal"><small>Sales-based proposal</small><strong data-proposal>Unavailable</strong><small data-proposal-info>No certified sales and recipes</small></div>',
 '<label class="planning-buy">Units to buy<input data-field="buy_units" type="number" min="0" step="0.0001" inputmode="decimal" placeholder="Enter / override"></label>',
 '</div><div class="planning-pack-grid">',
 '<label>Units per package<input data-field="units_per_pack" type="number" min="0.0001" step="0.0001" inputmode="decimal" placeholder="e.g. 10"></label>',
 '<label>Supplier package<select data-field="pack_unit">'+options(packUnits)+'</select></label>',
 '<label>Supplier code (optional)<input data-field="sku" maxlength="80" placeholder="Known SKU"></label>',
 '<div class="planning-calculated"><small>Draft PO quantity</small><strong data-packs>—</strong><small data-rounding>Enter units/package</small></div>',
 '</div><label class="planning-line-note">Notes<input data-field="notes" maxlength="150" placeholder="Brand, packaging, handling…"></label>',
 '<p class="planning-warning-text" data-warning></p></div>'
 ].join('');
 el.querySelector('.planning-tick').addEventListener('change',event=>{
   state.selected=event.target.checked;
   el.classList.toggle('is-selected',state.selected);
   el.querySelector('.planning-item-fields').hidden=!state.selected;
   update(state,el);summary();
 });
 el.addEventListener('input',event=>change(event,state,el));
 el.addEventListener('change',event=>{if(event.target.matches('select[data-field]'))change(event,state,el);});
 return el;
}
function demand(row){
 const evidence=stats[row.key];
 if(!evidence||evidence.unit!==row.unit)return null;
 const available=num(row.available),daily=num(evidence.daily),horizon=num(days.value);
 if(!valid(available)||!valid(daily)||!valid(horizon)||horizon<1||horizon>30)return null;
 return Math.max(0,daily*horizon-available);
}
function update(row,el){
 const statistical=demand(row);
 el.querySelector('[data-proposal]').textContent=statistical===null?
     'Unavailable':show(statistical)+' '+row.unit;
 el.querySelector('[data-proposal-info]').textContent=statistical===null?
     'Recipe/sales evidence not yet certified':'Certified sales × validated recipes; editable';
 if(!row.manual&&statistical!==null&&row.selected){
   row.buy_units=show(statistical);
   const input=el.querySelector('[data-field="buy_units"]');
   if(document.activeElement!==input)input.value=row.buy_units;
 }
 const requested=num(row.buy_units),size=num(row.units_per_pack);
 const count=valid(requested)&&size!==null&&size>0?Math.ceil(requested/size):null;
 el.querySelector('[data-packs]').textContent=count===null?'—':count+' '+(row.pack_unit||'packages');
 el.querySelector('[data-rounding]').textContent=count===null?'Enter units and package size':
     'Ordered '+show(count*size)+' '+(row.unit||'units')+' after package rounding';
 const problems=[];
 if(row.selected){
   if(!valid(num(row.available)))problems.push('Count available units');
   if(!row.unit)problems.push('Choose unit');
   if(!valid(requested)||requested<=0)problems.push('Enter units to buy');
   if(size===null||size<=0)problems.push('Units per package');
   if(!row.pack_unit)problems.push('Supplier package');
 }
 el.querySelector('[data-warning]').textContent=problems.length?problems.join(' · '):'Ready for PO draft';
 el.classList.toggle('has-errors',row.selected&&problems.length>0);
 return problems;
}
function change(event,row,el){
 const target=event.target,field=target.dataset.field;
 if(!field)return;
 row[field]=target.value;
 if(field==='buy_units')row.manual=true;
 if(['available','unit','buy_units','units_per_pack','pack_unit'].includes(field)){
   update(row,el);summary();
 }
}
function summary(){
 const selected=[...rows.values()].filter(x=>x.selected);
 let packages=0,issues=0;
 for(const row of selected){
   const el=list.querySelector('[data-key="'+row.key+'"]');
   if(el&&update(row,el).length)issues++;
   const qty=num(row.buy_units),size=num(row.units_per_pack);
   if(valid(qty)&&size>0)packages+=Math.ceil(qty/size);
 }
 countEl.textContent=selected.length+' selected';
 packsEl.textContent=packages+' supplier packages';
 issueEl.textContent=issues?issues+' products need quantities or packaging':
    selected.length?'Ready to create PO draft; no supplier message is sent':
                    'Select products and count their physical availability';
}
function applyPackages(){
 for(const row of rows.values()){
   const el=list.querySelector('[data-key="'+row.key+'"]');
   const saved=packageMap[row.key];
   ['unit','units_per_pack','pack_unit','sku'].forEach(field=>{
     row[field]=saved?.[field]||'';
     const input=el?.querySelector('[data-field="'+field+'"]');
     if(input)input.value=row[field];
   });
   if(el)update(row,el);
 }
 summary();
}
async function loadPackages(){
 const id=supplier.value,version=++sequence;
 packageMap={};
 if(!id){applyPackages();return;}
 hint.textContent='Loading previously registered supplier packages…';
 try{
   const response=await fetch(form.dataset.packagingUrl+'?supplier_id='+encodeURIComponent(id),
      {credentials:'same-origin',headers:{Accept:'application/json'}});
   if(!response.ok)throw Error('Unavailable');
   const json=await response.json();
   if(version!==sequence)return;
   packageMap=json.packages||{};
   const size=Object.keys(packageMap).length;
   hint.textContent=size+' supplier packaging records already known. For new products, register quantity and package type once.';
 }catch(_){
   if(version!==sequence)return;
   hint.textContent='Packaging not yet available. Enter the contents per package manually.';
 }
 applyPackages();
}
function filterBuyers(){
 const allowed=(supplier.selectedOptions[0]?.dataset.companies||'').split(',').filter(Boolean);
 for(const option of company.options){
   if(!option.value)continue;
   option.hidden=!!supplier.value&&!allowed.includes(option.value);
   option.disabled=!!supplier.value&&!allowed.includes(option.value);
 }
 if(company.selectedOptions[0]?.disabled)company.value='';
 filterSites();
}
function filterSites(){
 for(const option of location.options){
   if(!option.value)continue;
   const allowed=!!company.value&&option.dataset.company===company.value;
   option.hidden=!allowed;option.disabled=!allowed;
 }
 if(location.selectedOptions[0]?.disabled)location.value='';
}
function filtering(){
 let n=0;
 for(const row of rows.values()){
   const el=list.querySelector('[data-key="'+row.key+'"]');
   if(!el)continue;
   const kind=filter==='ALL'||filter==='SELECTED'||row.kind===filter;
   const selected=filter!=='SELECTED'||row.selected;
   el.hidden=!(kind&&selected&&(!term||el.dataset.find.includes(term)));
   if(!el.hidden)n++;
 }
 empty.hidden=n!==0;
}
function selectedPayload(){
 return [...rows.values()].filter(x=>x.selected).map(x=>({
   kind:x.kind,id:x.id,name:x.name,available:x.available,buy_units:x.buy_units,
   unit:x.unit,units_per_pack:x.units_per_pack,pack_unit:x.pack_unit,sku:x.sku,notes:x.notes
 }));
}
const fragment=document.createDocumentFragment();
items.forEach(row=>fragment.appendChild(createRow(row)));
list.appendChild(fragment);
supplier.addEventListener('change',()=>{filterBuyers();loadPackages();});
company.addEventListener('change',filterSites);
days.addEventListener('input',summary);
search.addEventListener('input',()=>{term=norm(search.value).trim();filtering();});
document.querySelectorAll('.planning-filter').forEach(button=>button.addEventListener('click',()=>{
 filter=button.dataset.filter;
 document.querySelectorAll('.planning-filter').forEach(b=>b.classList.toggle('is-active',b===button));
 filtering();
}));
document.querySelectorAll('#planning-alpha button').forEach(button=>button.addEventListener('click',()=>{
 if(filter==='SELECTED')return;
 const target=[...list.children].find(el=>!el.hidden&&el.dataset.letter===button.dataset.letter);
 if(target)target.scrollIntoView({behavior:'auto',block:'center'});
}));
form.addEventListener('submit',event=>{
 const chosen=selectedPayload();
 if(!chosen.length||chosen.length>70){
   event.preventDefault();alert('Choose 1–70 products for this supplier PO.');return;
 }
 if(!supplier.value||!company.value||!location.value){
   event.preventDefault();alert('Select supplier, legal buyer and delivery site.');return;
 }
 for(const row of chosen){
   const el=list.querySelector('[data-key="'+row.kind+':'+row.id+'"]');
   const missing=el?update(row,el):['Item not found'];
   if(missing.length){
     event.preventDefault();
     filter='SELECTED';
     document.querySelectorAll('.planning-filter').forEach(b=>b.classList.toggle('is-active',b.dataset.filter==='SELECTED'));
     filtering();el.hidden=false;el.scrollIntoView({behavior:'auto',block:'center'});
     alert(row.name+': '+missing.join(' · '));return;
   }
 }
 if(!confirm('Create a DRAFT Purchase Order for '+chosen.length+
     ' products? It will NOT be sent to the supplier.')){
   event.preventDefault();return;
 }
 document.getElementById('planning-selected-json').value=JSON.stringify(chosen);
});
filterBuyers();loadPackages();filtering();summary();
})();