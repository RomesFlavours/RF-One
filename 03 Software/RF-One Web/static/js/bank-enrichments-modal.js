(() => {
  'use strict';
  const modal = document.getElementById('enrichment-dialog');
  const trigger = document.getElementById('open-enrichments');
  const content = document.getElementById('enrichment-content');
  const status = document.getElementById('enrichment-status');
  let busy = false;

  function open() {
    if (!modal.open) modal.showModal();
  }
  function openFromLink() {
    if (location.hash === '#arricchitori') open();
  }
  trigger.addEventListener('click', open);
  document.getElementById('close-enrichments').addEventListener('click', () => modal.close());
  modal.addEventListener('close', () => {
    if (location.hash === '#arricchitori') {
      history.replaceState(null, '', location.pathname + location.search);
    }
    trigger.focus({preventScroll:true});
  });
  window.addEventListener('hashchange', openFromLink);
  openFromLink();

  content.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy) return;
    const form = event.target;
    const body = new FormData(form);
    busy = true;
    content.inert = true;
    content.setAttribute('aria-busy','true');
    status.textContent = form.enctype === 'multipart/form-data'
      ? 'Controllo dei documenti in corso…' : 'Operazione in corso…';
    modal.scrollTop = 0;
    try {
      const response = await fetch(form.action, {
        method:'POST', body, headers:{'X-RFBank-Modal':'enrichments'}, cache:'no-store'
      });
      if (!response.ok) throw new Error();
      const fragment = new DOMParser().parseFromString(await response.text(),'text/html');
      const result = fragment.querySelector('[data-enrichment-fragment]');
      if (!result) throw new Error();
      content.replaceChildren(result);
      status.textContent = '';
    } catch {
      status.textContent = 'Impossibile verificare l’esito. Controlla i documenti salvati prima di riprovare.';
    } finally {
      busy = false;
      content.inert = false;
      content.removeAttribute('aria-busy');
      if (modal.open) content.focus({preventScroll:true});
    }
  });
})();