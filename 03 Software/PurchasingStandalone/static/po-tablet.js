(() => {
  'use strict';
  const print = document.getElementById('po-print-button');
  if (print) print.addEventListener('click', () => window.print());

  const form = document.getElementById('po-form');
  if (!form || !document.getElementById('po-lines')) return;

  const list = document.getElementById('po-lines');
  const template = document.getElementById('po-line-template');
  const supplier = document.getElementById('po-supplier');
  const buyer = document.getElementById('po-company');
  const location = document.getElementById('po-location');
  const hint = document.getElementById('po-association-hint');
  const total = document.getElementById('po-estimated-total');
  const warning = document.getElementById('po-price-warning');
  const currency = cents => 'USD ' + (cents / 100).toFixed(2);
  const rows = () => [...list.querySelectorAll('.po-line')];

  function filterCompanies() {
    if (!supplier || !buyer) return;
    const allowed = (supplier.selectedOptions[0]?.dataset.companies || '')
      .split(',').filter(Boolean);
    const selected = buyer.value;
    [...buyer.options].forEach(opt => {
      if (!opt.value) return;
      const valid = !supplier.value || allowed.includes(opt.value);
      opt.hidden = !valid;
      opt.disabled = !valid;
    });
    if (selected && buyer.selectedOptions[0]?.disabled) buyer.value = '';
    if (hint) {
      hint.textContent = supplier.value && !allowed.length
        ? 'This Supplier has no associated legal buyer. Open Suppliers and associate a company before ordering.'
        : 'The Supplier, legal buyer and delivery location stay separate.';
    }
    filterLocations();
  }

  function filterLocations() {
    if (!location || !buyer) return;
    const selected = location.value;
    [...location.options].forEach(opt => {
      if (!opt.value) return;
      const valid = !!buyer.value && opt.dataset.company === buyer.value;
      opt.hidden = !valid;
      opt.disabled = !valid;
    });
    if (selected && location.selectedOptions[0]?.disabled) location.value = '';
  }

  function refresh() {
    const cards=rows();
    cards.forEach((card,i)=>{
      card.querySelector('.po-line-number').textContent='Product '+(i+1);
      const up=card.querySelector('.po-move-up');
      const down=card.querySelector('.po-move-down');
      if (up) up.disabled = i===0;
      if (down) down.disabled = i===cards.length-1;
    });
    ['po-add-top','po-add-bottom'].forEach(id=>{
      const button=document.getElementById(id);
      if(button) button.disabled = cards.length>=70;
    });
    recalculate();
  }

  function recalculate() {
    let known=0, pending=0;
    rows().forEach(card=>{
      const qtyText=card.querySelector('[name="line_quantity[]"]')?.value.trim() || '';
      const priceText=card.querySelector('[name="line_unit_price[]"]')?.value.trim() || '';
      const desc=card.querySelector('[name="line_description[]"]')?.value.trim() || '';
      const target=card.querySelector('[data-po-line-total]');
      if (!desc || !qtyText || !(Number(qtyText)>0)) {
        if(target) target.textContent='—';
        return;
      }
      if (!priceText) {
        pending++;
        if(target) target.textContent='Price pending';
        return;
      }
      const qty=Number(qtyText);
      const price=Number(priceText);
      if (!Number.isFinite(qty) || !Number.isFinite(price) || price<0) {
        if(target) target.textContent='Check value';
        return;
      }
      // Browser calculation is a preview. Server uses Decimal exact arithmetic.
      const line=Math.round(qty*Math.round(price*100));
      known+=line;
      if(target) target.textContent=currency(line);
    });
    if(total) total.textContent=currency(known);
    if(warning) warning.textContent=pending
      ? pending+' product '+(pending===1?'price is':'prices are')+' pending; estimate incomplete.'
      : 'Estimated total of priced items';
  }

  function onCardClick(e) {
    const button=e.target.closest('button');
    if (!button) return;
    const card=button.closest('.po-line');
    if (!card) return;
    const quantityInput=card.querySelector('[name="line_quantity[]"]');
    if (button.classList.contains('po-remove')) {
      card.remove();
      if (!rows().length && template) addRow();
      refresh();
    } else if (button.classList.contains('po-move-up') && card.previousElementSibling) {
      list.insertBefore(card,card.previousElementSibling);
      refresh();
    } else if (button.classList.contains('po-move-down') && card.nextElementSibling) {
      list.insertBefore(card.nextElementSibling,card);
      refresh();
    } else if (button.classList.contains('po-plus') || button.classList.contains('po-minus')) {
      const n=Number(quantityInput.value || 0);
      const next=button.classList.contains('po-plus') ? n+1 : Math.max(0,n-1);
      quantityInput.value=next ? String(next) : '';
      quantityInput.dispatchEvent(new Event('input',{bubbles:true}));
    }
  }

  function addRow() {
    if (!template || rows().length>=70) return;
    const clone=template.content.cloneNode(true);
    list.appendChild(clone);
    refresh();
    rows().at(-1)?.querySelector('[name="line_description[]"]')?.focus();
  }

  supplier?.addEventListener('change',filterCompanies);
  buyer?.addEventListener('change',filterLocations);
  list.addEventListener('click',onCardClick);
  list.addEventListener('input',recalculate);
  document.getElementById('po-add-top')?.addEventListener('click',addRow);
  document.getElementById('po-add-bottom')?.addEventListener('click',addRow);

  form.addEventListener('submit', event => {
    const finalize=event.submitter?.value==='finalize';
    if (!finalize) return;
    const products=rows().filter(card=>card.querySelector('[name="line_description[]"]')?.value.trim());
    if(!products.length) {
      event.preventDefault();
      alert('Add at least one product before finalizing.');
      return;
    }
    for (const card of products) {
      const qty=card.querySelector('[name="line_quantity[]"]');
      if (!(Number(qty?.value)>0)) {
        event.preventDefault();
        qty?.focus();
        alert('Every ordered product needs a positive quantity.');
        return;
      }
    }
    if(!confirm('Finalize this Purchase Order? It will become read-only. No message will be sent to the Supplier.')) {
      event.preventDefault();
    }
  });

  filterCompanies();
  refresh();
})();