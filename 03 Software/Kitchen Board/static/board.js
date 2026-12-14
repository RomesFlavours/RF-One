'use strict';
// Older browsers (smart TVs) lack AbortSignal.timeout; without it every refresh failed.
if (typeof AbortSignal === 'undefined') { window.AbortSignal = {}; }
if (typeof AbortSignal.timeout !== 'function') {
  AbortSignal.timeout = function (ms) {
    if (typeof AbortController !== 'function') return undefined;
    var c = new AbortController(); setTimeout(function () { c.abort(); }, ms); return c.signal;
  };
}
const board = document.querySelector('#board');
if (board) {
  const it = board.dataset.locale === 'it';
  // Shelbi, 11 Dec: the same page is the bar board (drinks only) when opened at /bar/<location>.
  const station = board.dataset.station === 'bar' ? 'bar' : 'kitchen';
  const onStation = station === 'bar' ? '?station=bar' : '';
  const rail = document.querySelector('#tickets');
  const status = document.querySelector('#sync-status');
  let previous = '';
  let latest = null;
  let draft = null;
  let layoutError = false;
  const el = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  function ticket(order) {
    const card = el('article', null, 'ticket');
    card.dataset.orderId = order.order_id;
    // The first three children are repeated on continuation columns by rail.js,
    // so the flags, server and timer live inside them, in words, not only colour.
    const changes = order.changes || {};
    const flags = [order.addition ? (it ? `AGGIUNTA ${order.addition}` : `ADDITION ${order.addition}`) : (it ? 'ORDINE' : 'ORDER')];
    if (changes.at) flags.push(it ? 'MODIFICATO' : 'CHANGED');
    const out = (order.released_line_ids || []).length;
    if (out) flags.push(it ? `${out} GIÀ USCITI` : `${out} ALREADY OUT`);
    if (order.allergy) flags.push(it ? '⚠ ALLERGIA' : '⚠ ALLERGY');
    if (order.deleted_in_clover) flags.unshift(it ? '✖ CANCELLATO IN CLOVER: FERMA' : '✖ DELETED IN CLOVER: STOP');
    const kicker = el('span', flags.join(' · '), 'kicker');
    kicker.classList.toggle('flag-addition', Boolean(order.addition));
    kicker.classList.toggle('flag-changed', Boolean(changes.at || out));
    kicker.classList.toggle('flag-allergy', Boolean(order.allergy));
    kicker.classList.toggle('flag-deleted', Boolean(order.deleted_in_clover));
    card.classList.toggle('deleted', Boolean(order.deleted_in_clover));
    const clock = el('time', null);
    clock.dataset.created = order.created_at;
    clock.dataset.localTime = order.local_time;
    clock.dataset.server = order.server || '';
    clock.dataset.due = order.due_minutes ?? '';
    clock.textContent = clockText(clock);
    card.append(kicker, el('h2', order.title), clock);
    if (order.note) card.append(el('p', order.note, order.note_allergy ? 'note allergy' : 'note'));
    // Preserve source order within each guest group; unassigned lines come first.
    // Pino, 25 Nov: nothing the kitchen saw disappears. A removed dish stays in its
    // own course and guest, struck out in red, so both versions are on the ticket.
    const removed = (changes.removed || []).map(gone => ({...gone, removed: true, modifiers: []}));
    const shown = [...order.lines, ...removed];
    const timed = shown.some(line => line.service_timing?.length);
    const timingGroups = new Map();
    for (const line of shown) {
      const key=(line.service_timing || []).join(' + ');
      if(!timingGroups.has(key)) timingGroups.set(key,[]);
      timingGroups.get(key).push(line);
    }
    const priority = key => ({First:0,Second:1,Third:2}[key] ?? (key?3:4));
    for(const [timing, timingLines] of [...timingGroups].sort((a,b)=>priority(a[0])-priority(b[0]))) {
    if(timed) card.append(el('h3',timing || (it?'Senza indicazione':'No timing specified'),'timing'));
    const groups = new Map([['', []]]);
    for (const line of timingLines) {
      if (!groups.has(line.guest)) groups.set(line.guest, []);
      groups.get(line.guest).push(line);
    }
    const guestNumber = label => {
      if (!label) return -1;
      const match = label.match(/\b(?:guest|seat)\s*(\d+)\b/i) || label.match(/^(\d+)$/);
      return match ? Number(match[1]) : Infinity;
    };
    for (const [guest, lines] of [...groups].sort((a,b)=>guestNumber(a[0])-guestNumber(b[0]))) {
      if (guest && lines.length) card.append(el('h3', guest, 'guest'));
      for (const line of lines) {
        const qty = item => (item.quantity == null ? '' : `${item.quantity} × `);
        if (line.removed) {
          const row = el('div', null, 'line void');
          row.append(el('p', (it ? 'TOLTO: ' : 'REMOVED: ') + qty(line) + line.name));
          card.append(row);
          continue;
        }
        const row = el('div', null, 'line');
        const isNew = (changes.new || []).includes(line.id), isChanged = (changes.changed || []).includes(line.id);
        row.classList.toggle('new', isNew); row.classList.toggle('changed', isChanged);
        row.classList.toggle('allergy', Boolean(line.allergy));
        const mark = isNew ? (it ? 'NUOVO: ' : 'NEW: ') : isChanged ? (it ? 'MODIFICATO: ' : 'CHANGED: ') : '';
        row.append(el('p', mark + (line.quantity == null ? '' : `${line.quantity} × `) + line.name));
        if (line.note) row.append(el('p', line.note, 'note'));
        for (const mod of line.modifiers) row.append(el('p', `+ ${mod}`, 'modifier'));
        if (line.allergy) row.append(el('p', it ? '⚠ ALLERGIA: controlla prima di cucinare' : '⚠ ALLERGY: check before cooking', 'allergy-warning'));
        card.append(row);
        // The new version sits right above what was first asked, struck out in grey.
        const was = isChanged && (changes.was || {})[line.id];
        if (was) {
          const old = el('div', null, 'line void was');
          old.append(el('p', (it ? 'PRIMA: ' : 'WAS: ') + qty(was) + was.name));
          if (was.note) old.append(el('p', was.note, 'note'));
          for (const mod of was.modifiers || []) old.append(el('p', `+ ${mod}`, 'modifier'));
          card.append(old);
        }
      }
    }
    }
    return card;
  }
  function clockText(node) {
    const minutes = Math.max(0, Math.floor((Date.now() - Date.parse(node.dataset.created)) / 60000));
    const parts = [node.dataset.localTime, `${minutes} min`];
    // Pino, 13 Dec 2026: the countdown to the standard release (POS rules of service).
    const due = node.dataset.due === '' || node.dataset.due === undefined ? null : Number(node.dataset.due);
    node.classList.toggle('due-late', due !== null && minutes >= due);
    if (due !== null) parts.push(minutes < due ? (it ? `mancano ${due - minutes}` : `${due - minutes} left`)
      : (it ? `ritardo ${minutes - due}` : `${minutes - due} late`));
    if (node.dataset.server) parts.push(node.dataset.server);
    return parts.join(' · ');
  }
  // Elapsed minutes tick without redrawing the whole rail.
  setInterval(() => rail.querySelectorAll('time[data-created]').forEach(node => { node.textContent = clockText(node); }), 30000);
  const layout = new KitchenRail(rail, it, ticket);
  function preferences(data) {
    const raw={font_family:'arial',font_size:20,row_count:1,layout:'flow',visible_count:data.visible_count,...data.display_settings,...draft};
    return {font_family:['arial','segoe','verdana'].includes(raw.font_family)?raw.font_family:'arial',
      font_size:Math.max(12,Math.min(36,Number(raw.font_size)||20)),
      visible_count:Math.max(1,Math.min(16,Math.floor(Number(raw.visible_count)||5))),
      row_count:Math.max(1,Math.min(3,Math.floor(Number(raw.row_count)||1))),
      layout:station==='bar'?'stack':['cards','stack'].includes(raw.layout)?raw.layout:'flow'};
  }
  // Shelbi, 11 Dec: the stacked list, one row per order, READY orders at the top.
  const stackRoot = document.querySelector('#stack');
  let stack = null, latestPickups = [], latestManagerAfter = 300;
  const families = {arial: 'Arial, sans-serif', segoe: '"Segoe UI", sans-serif', verdana: 'Verdana, sans-serif'};
  const stacked = () => Boolean(latest) && preferences(latest).layout === 'stack';
  function draw() {
    if(!latest)return;
    const selected=preferences(latest);
    rail.hidden = selected.layout === 'stack'; stackRoot.hidden = selected.layout !== 'stack';
    if (selected.layout === 'stack') {
      if (!stack) stack = new KitchenStack(stackRoot, it, {pickedUp, sendOut, undo: undoSendOut}, station);
      pickupBar.hidden = true; status.style.bottom = '';
      stack.render(latest.orders, latestPickups, latestManagerAfter, selected.font_size, families[selected.font_family]);
      layoutError = false;
      return;
    }
    try { layout.layout(latest.orders,selected.visible_count,selected.font_size,selected); layoutError=false; }
    catch (_) {
      // A ticket too long for this screen: say so, never pretend the connection failed.
      layoutError=true;
      status.classList.add('warning');
      status.textContent = it ? 'Un ordine non entra nello schermo: riduci il carattere o aumenta le colonne nelle impostazioni.' : 'An order does not fit this screen: lower the text size or add columns in Settings.';
    }
  }
  if(board.dataset.offlinePreview==='1') {
    const query=new URLSearchParams(location.search);
    draft={}; ['font_family','font_size','visible_count','row_count','layout'].forEach(key=>{if(query.has(key))draft[key]=query.get(key);});
  }
  window.addEventListener('resize',draw);
  window.addEventListener('message',event=>{
    const sameOrigin=event.origin===location.origin ||
      (board.dataset.offlinePreview==='1' && location.protocol==='file:' && event.origin==='null');
    if(window.parent===window || event.source!==window.parent || !sameOrigin)return;
    if(event.data?.type!=='kitchen-board-settings' || !event.data.settings || typeof event.data.settings!=='object')return;
    draft=event.data.settings; draw();
  });
  if(window.parent!==window) document.querySelector('.board-exit')?.remove();
  async function refreshOrdersOnce() {
    try {
      const response = await fetch(`/api/locations/${board.dataset.location}/orders${onStation}`, {cache:'no-store', signal:AbortSignal.timeout(8000)});
      if (response.status === 401) { location.assign('/login?next='+encodeURIComponent(location.pathname)); return; }
      if (!response.ok) throw new Error('Board unavailable');
      const data = await response.json();
      latest = data;
      const signature = JSON.stringify([data.orders, preferences(data), preferences(data).layout === 'stack' ? Math.floor(Date.now() / 60000) : 0]);
      if (signature !== previous) {
        draw();
        previous = signature;
      }
      document.querySelector('#queue-count').textContent = `${data.total} ${it ? 'da rilasciare' : 'waiting'}`;
      document.querySelector('#empty').hidden = data.total !== 0;
      document.querySelector('#overflow').textContent = it ? 'Gli ordini lunghi proseguono nella colonna a destra.' : 'Long orders continue in the next column.';
      if (layoutError) return;
      status.classList.toggle('warning', Boolean(data.stale || data.sync_error));
      status.textContent = data.sync_error && data.sync_message ? data.sync_message : data.sync_error ? (it ? 'Lettura Clover non riuscita. Nuovo tentativo automatico; ultimi dati disponibili.' : 'Clover sync failed. Retrying automatically; showing last available data.') : data.stale ? (it ? 'In attesa di dati aggiornati da Clover.' : 'Waiting for fresh Clover data.') : (it ? 'Collegato · aggiornamento automatico' : 'Connected · automatic updates');
    } catch (_) {
      status.classList.add('warning');
      status.textContent = it ? 'Collegamento interrotto. Ultimi dati disponibili; nuovo tentativo automatico.' : 'Connection interrupted. Showing last available data; retrying automatically.';
    }
  }
  // One polling loop; a button press only asks for an extra refresh.
  async function refresh() {
    try { await refreshOrdersOnce(); } finally { setTimeout(refresh, 2000); }
  }
  // Shelbi, 11 Dec: the kitchen can press Picked up on the TV, with a mouse or the remote
  // (arrow keys move between the buttons, OK presses one). The pass tablet keeps its own button.
  const pickupBar = document.querySelector('#board-pickups');
  const pickupList = document.querySelector('#board-pickup-list');
  const T = (en, itText) => (it ? itText : en);
  let pickupSignature = '', pickupBusy = false;
  function pickupWords(item) {
    if (item.coming_by) return T(`${item.coming_by} is coming`, `${item.coming_by} sta arrivando`);
    if (item.called_manager) return T('manager alerted', 'avvisato il manager');
    if (item.called_all) return T('everyone called', 'chiamati tutti');
    return item.server ? T(`calling ${item.server}`, `chiamata a ${item.server}`) : T('waiting', 'in attesa');
  }
  async function pickedUp(item, button) {
    if (pickupBusy) return;
    pickupBusy = true; button.disabled = true;
    try {
      const response = await fetch(`/api/locations/${board.dataset.location}/pickups/${encodeURIComponent(item.ticket_id)}/picked-up${onStation}`,
        {method: 'POST', cache: 'no-store', credentials: 'same-origin',
         headers: {'Content-Type': 'application/json', 'X-CSRF-Token': board.dataset.csrf}, body: '{}', signal: AbortSignal.timeout(8000)});
      if (response.status === 401) { location.assign('/login?next=' + encodeURIComponent(location.pathname)); return; }
      if (!response.ok && response.status !== 404) throw new Error('not saved');
    } catch (_) {
      button.disabled = false;
      status.classList.add('warning');
      status.textContent = T('Picked up not saved: connection problem. Press it again.', 'Ritirato non salvato: problema di collegamento. Premi di nuovo.');
    } finally { pickupBusy = false; pickupSignature = ''; refreshPickups(); }
  }
  // Shelbi, 11 Dec: the kitchen sends out from the TV (the whole order), and can undo a mistake.
  async function kitchenPost(path, body, button, failText) {
    if (pickupBusy) return;
    pickupBusy = true; button.disabled = true;
    try {
      const response = await fetch(path, {method: 'POST', cache: 'no-store', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': board.dataset.csrf}, body: JSON.stringify(body), signal: AbortSignal.timeout(8000)});
      if (response.status === 401) { location.assign('/login?next=' + encodeURIComponent(location.pathname)); return; }
      if (!response.ok && response.status !== 404) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || failText);
      }
      if (status.classList.contains('warning') && !layoutError) { status.classList.remove('warning'); status.textContent = ''; }
    } catch (error) {
      button.disabled = false;
      status.classList.add('warning');
      status.textContent = error.name === 'Error' && error.message ? error.message : failText;
    } finally {
      pickupBusy = false; pickupSignature = ''; previous = '';
      await Promise.all([refreshOrdersOnce(), refreshPickups()]);
    }
  }
  function sendOut(order, button) {
    return kitchenPost(`/api/locations/${board.dataset.location}/orders/${encodeURIComponent(order.order_id)}/release`,
      {released_by: 'Kitchen'}, button, T('Not sent out: connection problem. Press it again.', 'Non uscito: problema di collegamento. Premi di nuovo.'));
  }
  function undoSendOut(item, button) {
    return kitchenPost(`/api/locations/${board.dataset.location}/orders/${encodeURIComponent(item.ticket_id)}/undo-release`,
      {undone_by: 'Kitchen'}, button, T('Undo not saved: connection problem. Press it again.', 'Annulla non salvato: problema di collegamento. Premi di nuovo.'));
  }
  function drawPickups(items, managerAfter) {
    latestPickups = items; latestManagerAfter = managerAfter;
    if (stacked()) { draw(); return; }
    const focused = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.pickup : null;
    const wasShown = !pickupBar.hidden, wasHeight = pickupBar.offsetHeight;
    pickupList.replaceChildren(...items.map(item => {
      const row = el('li');
      row.classList.toggle('late', item.waiting_seconds >= managerAfter);
      row.append(el('span', `${item.title}${item.part ? ' · ' + T('part', 'parte') + ' ' + item.part : ''} · ${Math.floor(item.waiting_seconds / 60)} min · ${pickupWords(item)}`, 'who'));
      const button = el('button', T('Picked up', 'Ritirato'), 'board-picked');
      button.type = 'button'; button.dataset.pickup = item.ticket_id;
      button.addEventListener('click', () => pickedUp(item, button));
      row.append(button);
      return row;
    }));
    pickupBar.hidden = items.length === 0;
    // A connection warning sits just above the strip, never on top of it.
    status.style.bottom = pickupBar.hidden ? '' : pickupBar.offsetHeight + 'px';
    const again = focused && [...pickupList.querySelectorAll('button')].find(b => b.dataset.pickup === focused);
    if (again) again.focus();
    else if (focused) { const first = pickupList.querySelector('button'); if (first) first.focus(); }
    // The rail gives up the strip's height: lay the tickets out again when it changes.
    if (wasShown !== !pickupBar.hidden || wasHeight !== pickupBar.offsetHeight) draw();
  }
  async function refreshPickups() {
    try {
      const response = await fetch(`/api/locations/${board.dataset.location}/pickups${onStation}`,
        {cache: 'no-store', credentials: 'same-origin', headers: {'X-CSRF-Token': board.dataset.csrf}, signal: AbortSignal.timeout(8000)});
      if (!response.ok) return;  // the orders refresh already reports sign-in and connection problems
      const data = await response.json();
      const signature = JSON.stringify(data.pickups.map(p => [p.ticket_id, Math.floor(p.waiting_seconds / 60), pickupWords(p), p.waiting_seconds >= data.manager_after]));
      if (signature !== pickupSignature && !pickupBusy) { pickupSignature = signature; drawPickups(data.pickups, data.manager_after); }
    } catch (_) { /* shown by the orders refresh */ }
  }
  // Remote control: arrows move between the Picked up buttons; with nothing chosen, any arrow or OK picks the first.
  document.addEventListener('keydown', event => {
    if (stacked() && stack && ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Enter'].includes(event.key)) {
      const onButton = document.activeElement && document.activeElement.classList && document.activeElement.classList.contains('st-btn');
      if (event.key === 'Enter' && onButton) return;  // the browser presses the chosen button
      if (!onButton && document.activeElement && document.activeElement !== document.body) return;
      if (stack.move(event.key === 'Enter' ? 'ArrowRight' : event.key)) event.preventDefault();
      else if (event.key === 'ArrowUp' || event.key === 'ArrowDown') { event.preventDefault(); stack.scroll(event.key === 'ArrowUp' ? -1 : 1); }
      return;
    }
    const buttons = [...document.querySelectorAll('.board-picked:not([disabled])')].filter(b => b.offsetParent !== null);
    if (!buttons.length) return;
    const keys = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Enter'];
    if (!keys.includes(event.key)) return;
    const at = buttons.indexOf(document.activeElement);
    if (at === -1) {
      // Never take a key from another control (the exit link, page buttons).
      if (document.activeElement && document.activeElement !== document.body) return;
      event.preventDefault(); buttons[0].focus(); return;
    }
    if (event.key === 'Enter') return;  // the browser presses the focused button
    event.preventDefault();
    const step = (event.key === 'ArrowLeft' || event.key === 'ArrowUp') ? -1 : 1;
    buttons[(at + step + buttons.length) % buttons.length].focus();
  });
  async function pickupLoop() { await refreshPickups(); setTimeout(pickupLoop, 2000); }
  // Only the real kitchen screen; the preview inside Display settings stays as it was.
  if (window.parent === window && board.dataset.csrf && board.dataset.offlinePreview !== '1') pickupLoop();
  // Shelbi, 11 Dec: the kitchen TV and the bar tablet keep their screen on while the board is open
  // (same as the pass tablet). The browser lets go when the page is hidden, so it is asked again,
  // also every minute in case a TV browser drops it on its own.
  let wake = null;
  async function keepAwake() {
    if (!('wakeLock' in navigator) || document.visibilityState !== 'visible' || wake) return;
    try { wake = await navigator.wakeLock.request('screen'); wake.addEventListener('release', () => { wake = null; }); } catch (_) { wake = null; }
  }
  if (window.parent === window && board.dataset.offlinePreview !== '1') {
    document.addEventListener('visibilitychange', keepAwake);
    ['click', 'touchstart', 'keydown'].forEach(type => document.addEventListener(type, keepAwake, {passive: true}));
    setInterval(keepAwake, 60000);
    keepAwake();
  }
  refresh();
}
