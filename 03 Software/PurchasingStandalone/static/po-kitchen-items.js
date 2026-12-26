(() => {
  'use strict';
  const form=document.getElementById('po-form');
  const modal=document.getElementById('po-kitchen-modal');
  const list=document.getElementById('po-lines');
  if (!form || !modal || !list) return;
  const search=document.getElementById('po-kitchen-search');
  const options=[...modal.querySelectorAll('.po-kitchen-choice')];
  const none=document.getElementById('po-kitchen-no-results');
  const closeBtn=document.getElementById('po-kitchen-close');
  let currentRow=null;
  const norm=x=>String(x||'').normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLocaleLowerCase();

  function filter() {
    const term=norm(search.value).trim();
    let found=0;
    options.forEach(b=>{
      const match=!term || norm(b.dataset.name+' '+b.dataset.code+' '+b.dataset.kind).includes(term);
      b.hidden=!match;
      if(match)found++;
    });
    if(none)none.hidden=found!==0;
  }
  function close(){
    modal.hidden=true;
    document.body.classList.remove('po-kitchen-modal-active');
    currentRow?.querySelector('.po-kitchen-choose')?.focus();
    currentRow=null;
  }
  list.addEventListener('click',e=>{
    const btn=e.target.closest('.po-kitchen-choose');
    if(!btn || btn.disabled)return;
    currentRow=btn.closest('.po-line');
    if(!currentRow)return;
    modal.hidden=false;
    document.body.classList.add('po-kitchen-modal-active');
    search.value='';
    filter();
    search.focus();
  });
  modal.addEventListener('click',e=>{
    const pick=e.target.closest('.po-kitchen-choice');
    if(!pick || !currentRow)return;
    const input=currentRow.querySelector('[name="line_description[]"]');
    const kind=currentRow.querySelector('[name="line_kitchen_kind[]"]');
    const id=currentRow.querySelector('[name="line_kitchen_id[]"]');
    const label=currentRow.querySelector('.po-kitchen-selected');
    if(!input || !kind || !id)return;
    kind.value=pick.dataset.kind;
    id.value=pick.dataset.id;
    input.value=pick.dataset.name;
    input.dataset.kitchenCanonical=pick.dataset.name;
    if(label)label.textContent=(pick.dataset.kind==='COMPONENT'?'Component':'Dish')+' · '+pick.dataset.name;
    input.dispatchEvent(new Event('input',{bubbles:true}));
    close();
  });
  list.addEventListener('input',e=>{
    const target=e.target;
    if(!target.matches('[name="line_description[]"]'))return;
    const card=target.closest('.po-line');
    const kind=card?.querySelector('[name="line_kitchen_kind[]"]');
    const id=card?.querySelector('[name="line_kitchen_id[]"]');
    if(!id?.value)return;
    if(target.value===target.dataset.kitchenCanonical)return;
    kind.value='';id.value='';delete target.dataset.kitchenCanonical;
    const label=card.querySelector('.po-kitchen-selected');
    if(label)label.textContent='Manual product · Kitchen association cleared';
  });
  search?.addEventListener('input',filter);
  closeBtn?.addEventListener('click',close);
  modal.addEventListener('click',e=>{if(e.target===modal)close();});
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!modal.hidden)close();});
  // Never change SKU, purchase unit, price, supplier or quantity implicitly.
})();