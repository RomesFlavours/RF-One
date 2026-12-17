'use strict';
// Shelbi, 11 Dec 2026: the stacked kitchen screen. One continuous column, one row per order,
// oldest at the top. The row is as tall as the order needs: six guests with a change and an
// addition take more room, two short ribs take very little. The table's colour panel runs the
// full height of its row. Each order has Send out on the right (the kitchen sends out from the
// TV); sent-out orders wait at the top as READY with Picked up and Undo. Words first, colour second.
window.KitchenStack = class KitchenStack {
  // actions: {sendOut(order, button), pickedUp(item, button), undo(item, button)}
  constructor(root, it, actions, station = 'kitchen') {
    this.root = root; this.it = it; this.actions = actions; this.bar = station === 'bar';
    this.more = document.createElement('p'); this.more.className = 'st-more'; this.more.hidden = true;
    root.after(this.more);
    root.addEventListener('scroll', () => this.updateMore(), {passive: true});
    setInterval(() => this.tick(), 30000);
  }
  T(en, itText) { return this.it ? itText : en; }
  // The bar board counts drinks, the kitchen dishes.
  count(n, bar = this.bar) {
    return bar ? (n === 1 ? this.T('1 drink', '1 bevanda') : this.T(`${n} drinks`, `${n} bevande`))
      : (n === 1 ? this.T('1 dish', '1 piatto') : this.T(`${n} dishes`, `${n} piatti`));
  }
  el(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  // Shelbi, 11 Dec: the colour is the room, so every table in a room looks the same.
  // Clover names tables "In17 - Main Dining Room"; bar orders show as "BAR · Lonnie".
  color(title) {
    const text = String(title || '').trim();
    if (/^BAR\b/i.test(text)) return '#2f6f8f';
    const room = (text.split(' - ').slice(1).join(' - ') || '').trim().toLowerCase();
    const rooms = {'main dining room': '#3f7a35', 'inside': '#3f7a35',
                   'patio': '#7a3f8f', 'outside': '#7a3f8f',
                   'backyard': '#9a6a1f', 'bar': '#2f6f8f'};
    return rooms[room] || '#4a5960';
  }
  // Shelbi, 11 Dec: the table number is big in a white box; the room is small underneath
  // (the colour already says the room). "In17 - Main Dining Room" -> "In 17" + MAIN DINING ROOM.
  tableLabel(title) {
    const text = String(title || '').trim();
    const bar = text.match(/^BAR\s*·\s*(.*)$/i);
    // From the server tablet: "Table In 01 · Alyssa L. · 4 guests" -> "In 01" + Alyssa L. · 4 guests.
    const tablet = text.match(/^Table\s+(.+?)\s*·\s*(.+)$/);
    const cut = text.indexOf(' - ');
    let num = bar ? 'BAR' : tablet ? tablet[1] : cut > 0 ? text.slice(0, cut).trim() : text;
    const room = bar ? bar[1] : tablet ? tablet[2] : cut > 0 ? text.slice(cut + 3).trim() : '';
    num = num.replace(/^([A-Za-z]+)\s*(\d)/, '$1 $2');
    const big = this.el('b', num, 'st-num');
    big.title = text;
    if (num.length > 6) big.classList.add('long');
    if (num.length > 9) big.classList.add('longer');
    return room ? [big, this.el('span', room, tablet ? 'st-room st-who' : 'st-room')] : [big];
  }
  // "Remove Onions", "No cheese": what the cook must leave off stands out.
  isRemove(text) { return /^\s*(remove|no|without|senza|hold)\b/i.test(String(text || '')); }
  minutes(iso) { return Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 60000)); }
  clock(iso) {
    const d = new Date(iso); if (isNaN(d)) return '';
    return d.toLocaleTimeString(this.it ? 'it-IT' : 'en-US', {hour: 'numeric', minute: '2-digit'});
  }
  // Pino, 13 Dec 2026: the countdown to the standard release (POS rules of service).
  since(node) {
    const mins = this.minutes(node.dataset.since);
    const due = node.dataset.due === '' || node.dataset.due === undefined ? null : Number(node.dataset.due);
    node.classList.toggle('due-late', due !== null && mins >= due);
    if (due === null) return `${mins} min`;
    return `${mins} min · ` + (mins < due ? this.T(`${due - mins} left`, `mancano ${due - mins}`) : this.T(`${mins - due} late`, `ritardo ${mins - due}`));
  }
  tick() {
    this.root.querySelectorAll('[data-since]').forEach(node => { node.textContent = this.since(node); });
  }
  // "2 × Short Rib": identical dishes for the same guest and course are counted, never guessed.
  dishes(lines) {
    const rows = [];
    for (const line of lines) {
      const key = line.quantity == null && !line.removed && !line.changed
        ? JSON.stringify([line.name, line.note || '', line.modifiers || [], Boolean(line.allergy)]) : null;
      const same = key && rows.find(r => r.key === key);
      if (same) { same.count++; if (!same.guests.includes(line.guest || '')) same.guests.push(line.guest || ''); }
      else rows.push({key, count: 1, line, guests: [line.guest || '']});
    }
    return rows;
  }
  // Pino, 17 Dec 2026: the kitchen cooks "2 Carbonara", not one Carbonara for Guest 2 and another
  // for Guest 4. Identical dishes of different guests are one line, the guests named small after it.
  shortGuest(label) {
    const m = (label || '').match(/\b(?:guest|seat)\s*(\d+)\b/i);
    return m ? this.T(`G${m[1]}`, `O${m[1]}`) : label;
  }
  dishRow(row) {
    const line = row.line;
    const p = this.el('p', null, 'st-dish');
    if (line.quantity != null) p.append(this.el('span', `${line.quantity} × ` + line.name, 'st-name'));
    else {
      if (row.count > 1) p.append(this.el('span', `${row.count} `, 'st-name st-qty'));
      p.append(this.el('span', line.name, 'st-name'));
    }
    const named = (row.guests || []).filter(Boolean);
    if (row.merged && named.length) p.append(this.el('span', ' · ' + named.map(g => this.shortGuest(g)).join(', '), 'st-mod st-who'));
    for (const mod of line.modifiers || []) {
      p.append(this.el('span', ' · ', 'st-mod'));
      p.append(this.el('span', mod, this.isRemove(mod) ? 'st-mod st-remove' : 'st-mod'));
    }
    // What the server typed is not a Clover option: it is labelled as their note.
    if (line.note) {
      p.append(this.el('span', ' · ', 'st-mod'));
      p.append(this.el('span', this.T('Note: ', 'Nota: ') + line.note, this.isRemove(line.note) ? 'st-mod st-line-note st-remove' : 'st-mod st-line-note'));
    }
    p.classList.toggle('allergy', Boolean(line.allergy));
    p.classList.toggle('changed', Boolean(line.changed));
    if (line.allergy) p.prepend(this.el('span', '⚠ ', 'st-warn'));
    if (line.changed) p.prepend(this.el('span', this.T('CHANGED: ', 'MODIFICATO: '), 'st-tag'));
    return p;
  }
  guestBlocks(lines) {
    const groups = new Map();
    for (const line of lines) {
      const key = line.guest || '';
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(line);
    }
    const number = label => {
      if (!label) return -1;
      const m = label.match(/\b(?:guest|seat)\s*(\d+)\b/i) || label.match(/^(\d+)$/);
      return m ? Number(m[1]) : Infinity;
    };
    const grid = this.el('div', null, 'st-guests');
    // Kitchen only: a dish two or more guests share is pulled out of the guest boxes into one line.
    if (!this.bar && groups.size > 1) {
      const sorted = [...lines].sort((a, b) => number(a.guest) - number(b.guest));
      const shared = this.dishes(sorted).filter(r => r.key && r.guests.length > 1);
      if (shared.length) {
        const keys = new Set(shared.map(r => r.key));
        const block = this.el('div', null, 'st-guest st-shared');
        shared.forEach(r => block.append(this.dishRow({...r, merged: true})));
        grid.append(block);
        for (const [g, list] of [...groups]) {
          const left = list.filter(l => !keys.has(this.dishes([l])[0].key));
          if (left.length) groups.set(g, left); else groups.delete(g);
        }
      }
    }
    for (const [guest, list] of [...groups].sort((a, b) => number(a[0]) - number(b[0]))) {
      const block = this.el('div', null, 'st-guest');
      if (guest) block.append(this.el('h4', guest));
      this.dishes(list).forEach(row => block.append(this.dishRow(row)));
      grid.append(block);
    }
    return grid;
  }
  box(kind, heading, rows) {
    const box = this.el('div', null, `st-box st-${kind}`);
    box.append(this.el('strong', heading));
    rows.forEach(text => box.append(this.el('p', text)));
    return box;
  }
  order(order, now) {
    const changes = order.changes || {};
    const fresh = new Set(changes.new || []);
    const changed = new Set(changes.changed || []);
    const lines = order.lines.map(line => ({...line, changed: changed.has(line.id)}));
    const base = lines.filter(line => !fresh.has(line.id));
    const added = lines.filter(line => fresh.has(line.id));
    const guests = new Set(order.lines.map(l => l.guest).filter(Boolean)).size;
    const dishCount = order.lines.reduce((n, l) => n + (l.quantity == null ? 1 : l.quantity), 0);

    const row = this.el('article', null, 'st-ticket');
    row.dataset.orderId = order.order_id;
    row.style.setProperty('--table-color', this.color(order.title));
    row.classList.toggle('deleted', Boolean(order.deleted_in_clover));

    const panel = this.el('div', null, 'st-panel');
    panel.append(...this.tableLabel(order.title));
    if (order.addition) panel.append(this.el('span', this.T(`ADDITION ${order.addition}`, `AGGIUNTA ${order.addition}`), 'st-panel-flag'));
    const counts = [];
    if (guests) counts.push(guests === 1 ? this.T('1 guest', '1 ospite') : this.T(`${guests} guests`, `${guests} ospiti`));
    counts.push(this.count(dishCount));
    panel.append(this.el('span', counts.join(' · '), 'st-count'));

    const body = this.el('div', null, 'st-body');
    if (order.deleted_in_clover) body.append(this.box('deleted', this.T('✖ DELETED IN CLOVER: STOP', '✖ CANCELLATO IN CLOVER: FERMA'), []));
    const allergic = lines.filter(l => l.allergy);
    if (order.allergy) {
      const rows = allergic.map(l => [l.guest, l.name, ...(l.modifiers || []), l.note].filter(Boolean).join(' · '));
      if (order.note_allergy && order.note) rows.unshift(this.T('Order note: ', 'Nota ordine: ') + order.note);
      body.append(this.box('allergy', this.bar ? this.T('⚠ ALLERGY: check before making', '⚠ ALLERGIA: controlla prima di preparare')
        : this.T('⚠ ALLERGY: check before cooking', '⚠ ALLERGIA: controlla prima di cucinare'), rows));
    }
    if (order.note && !order.note_allergy) body.append(this.el('p', order.note, 'st-note'));
    const out = (order.released_line_ids || []).length;
    if (out) body.append(this.el('p', this.T(`${out} dish(es) already sent out`, `${out} piatto/i già usciti`), 'st-out'));
    // Courses (Clover When Serve) keep their order: First, Second, Third.
    const timed = base.some(l => (l.service_timing || []).length);
    if (timed) {
      const courses = new Map();
      for (const l of base) { const k = (l.service_timing || []).join(' + '); if (!courses.has(k)) courses.set(k, []); courses.get(k).push(l); }
      const rank = k => ({First: 0, Second: 1, Third: 2}[k] ?? (k ? 3 : 4));
      for (const [course, list] of [...courses].sort((a, b) => rank(a[0]) - rank(b[0]))) {
        body.append(this.el('h5', course || this.T('No timing specified', 'Senza indicazione'), 'st-course'));
        body.append(this.guestBlocks(list));
      }
    } else if (base.length) {
      body.append(this.guestBlocks(base));
    }
    const was = changes.was || {};
    const changeRows = lines.filter(l => l.changed && was[l.id]).map(l => {
      const old = was[l.id];
      const extras = d => [...(d.modifiers || []), d.note].filter(Boolean).join(', ') || this.T('nothing added', 'niente in più');
      const name = old.name && old.name !== l.name ? `${old.name} → ${l.name}` : l.name;
      return [l.guest, name, this.T(`now: ${extras(l)}`, `ora: ${extras(l)}`), this.T(`before: ${extras(old)}`, `prima: ${extras(old)}`)].filter(Boolean).join(' · ');
    });
    for (const gone of changes.removed || []) changeRows.push([gone.guest, this.T('REMOVED: ', 'TOLTO: ') + gone.name].filter(Boolean).join(' · '));
    if (changeRows.length) body.append(this.box('change', this.T('ORDER CHANGE', 'ORDINE MODIFICATO'), changeRows));
    if (added.length) {
      const box = this.box('addition', this.T('ADDITION', 'AGGIUNTA') + (changes.at ? ' · ' + this.clock(changes.at) : ''), []);
      box.append(this.guestBlocks(added));
      body.append(box);
    }

    const side = this.el('div', null, 'st-side');
    const top = this.el('span', null, 'st-line');
    top.append(this.el('span', order.local_time, 'st-time'));
    const since = this.el('span', '', 'st-mins'); since.dataset.since = order.created_at;
    since.dataset.due = order.due_minutes ?? ''; since.textContent = this.since(since);
    top.append(since);
    const bottom = this.el('span', null, 'st-line');
    if (order.server) bottom.append(this.el('span', order.server, 'st-server'));
    const recent = changes.at && now - Date.parse(changes.at) < 3 * 60000;
    const status = order.deleted_in_clover ? ['stop', this.T('STOP', 'FERMA')]
      : recent ? ['changed', this.T('UPDATED', 'AGGIORNATO')]
      : now - Date.parse(order.created_at) < 2 * 60000 ? ['new', this.T('NEW', 'NUOVO')]
      : this.bar ? ['cooking', this.T('AT THE BAR', 'AL BAR')] : ['cooking', this.T('IN KITCHEN', 'IN CUCINA')];
    bottom.append(this.el('span', status[1], `st-status st-${status[0]}`));
    const info = this.el('div', null, 'st-info');
    info.append(top, bottom);
    side.append(info);
    const clear = order.deleted_in_clover || !order.lines.length;
    // Bar: drinks for a table call the server; a guest at the bar is served by the bartender (Done).
    // Mount Dora (17 Dec 2026): table drinks clear with one tap when the server takes them, no call.
    const go = this.bar ? (order.bar_seat ? this.T('Done', 'Fatto')
      : order.no_call ? this.T('Picked up', 'Ritirato') : this.T('Ready: call server', 'Pronto: chiama')) : this.T('Send out', 'Esce');
    side.append(this.button(clear ? this.T('Clear from screen', 'Togli dallo schermo') : go,
      `send:${order.order_id}`, 'board-send', b => this.actions.sendOut(order, b)));
    row.append(panel, body, side);
    return row;
  }
  pickup(item, managerAfter) {
    const row = this.el('article', null, 'st-ticket st-ready');
    row.style.setProperty('--table-color', this.color(item.title));
    row.classList.toggle('late', item.waiting_seconds >= managerAfter);
    const panel = this.el('div', null, 'st-panel');
    panel.append(...this.tableLabel(item.title));
    // On the bar board, food the kitchen sent out for a guest at the bar: the bartender takes it.
    const food = this.bar && item.station === 'kitchen';
    panel.append(this.el('span', this.count(item.dishes, item.station === 'bar'), 'st-count'));
    const body = this.el('div', null, 'st-body');
    const what = food ? this.T('Food ready in the kitchen', 'Cibo pronto in cucina')
      : item.part ? this.T(`Part ${item.part} sent out`, `Parte ${item.part} uscita`)
      : item.station === 'bar' ? this.T('Drinks ready', 'Bevande pronte') : this.T('Sent out', 'Uscito');
    const who = item.coming_by ? this.T(`${item.coming_by} is coming`, `${item.coming_by} sta arrivando`)
      : item.called_manager ? this.T('manager alerted', 'avvisato il manager')
      : item.called_all ? this.T('everyone called', 'chiamati tutti')
      : item.server ? this.T(`calling ${item.server}`, `chiamata a ${item.server}`) : this.T('waiting for a server', 'in attesa di un cameriere');
    body.append(this.el('span', this.T('READY', 'PRONTO'), 'st-status st-readypill'));
    body.append(this.el('p', `${what} · ${who} · ${Math.floor(item.waiting_seconds / 60)} min`, 'st-ready-text'));
    const side = this.el('div', null, 'st-side');
    const buttons = this.el('span', null, 'st-buttons');
    if (!food) buttons.append(this.button(this.T('Undo', 'Annulla'), `undo:${item.ticket_id}`, 'board-undo', b => this.actions.undo(item, b)));
    const picked = this.button(this.T('Picked up', 'Ritirato'), `picked:${item.ticket_id}`, 'board-picked', b => this.actions.pickedUp(item, b));
    picked.dataset.pickup = item.ticket_id;
    buttons.append(picked);
    side.append(buttons);
    row.append(panel, body, side);
    return row;
  }
  button(text, key, className, handler) {
    const b = this.el('button', text, `st-btn ${className}`);
    b.type = 'button'; b.dataset.key = key;
    b.addEventListener('click', () => handler(b));
    return b;
  }
  rowsWithButtons() { return [...this.root.children].filter(r => r.querySelector('button.st-btn:not([disabled])')); }
  // Remote: up and down go from order to order, left and right between the buttons of one order.
  move(key) {
    const rows = this.rowsWithButtons();
    if (!rows.length) return false;
    const active = document.activeElement;
    const row = active && active.closest ? active.closest('.st-ticket') : null;
    const at = row ? rows.indexOf(row) : -1;
    if (at === -1) {
      const limit = this.root.getBoundingClientRect().top;
      const first = rows.find(r => r.getBoundingClientRect().bottom > limit) || rows[0];
      this.focus(first.querySelector('button.st-btn:not([disabled])')); return true;
    }
    if (key === 'ArrowUp' || key === 'ArrowDown') {
      const next = rows[at + (key === 'ArrowUp' ? -1 : 1)];
      if (next) this.focus([...next.querySelectorAll('button.st-btn:not([disabled])')].pop());
      return true;
    }
    const inRow = [...row.querySelectorAll('button.st-btn:not([disabled])')];
    const i = inRow.indexOf(active) + (key === 'ArrowLeft' ? -1 : 1);
    if (inRow[i]) this.focus(inRow[i]);
    return true;
  }
  focus(button) { if (!button) return; button.focus(); button.scrollIntoView({block: 'nearest'}); }
  render(orders, pickups, managerAfter, fontSize, family) {
    this.root.style.setProperty('--ticket-font', fontSize + 'px');
    this.root.style.setProperty('--ticket-family', family);
    const active = document.activeElement;
    const focused = active && active.dataset ? active.dataset.key : null;
    const rowAt = focused && active.closest ? [...this.root.children].indexOf(active.closest('.st-ticket')) : -1;
    const top = this.root.scrollTop;
    const now = Date.now();
    this.root.replaceChildren(...pickups.map(p => this.pickup(p, managerAfter)), ...orders.map(o => this.order(o, now)));
    this.root.scrollTop = top;
    if (focused) {
      // Same button if it is still there; otherwise the same place in the list, so the remote never gets lost.
      const all = [...this.root.querySelectorAll('button.st-btn:not([disabled])')];
      const rows = [...this.root.children];
      const near = rows[Math.min(Math.max(rowAt, 0), rows.length - 1)];
      const again = all.find(b => b.dataset.key === focused) || (near && [...near.querySelectorAll('button.st-btn:not([disabled])')].pop()) || all[0];
      if (again) again.focus({preventScroll: true});
    }
    this.updateMore();
  }
  // Nothing is hidden without saying so: how many orders are below the screen.
  updateMore() {
    const limit = this.root.getBoundingClientRect().bottom;
    const below = [...this.root.children].filter(row => row.getBoundingClientRect().top >= limit - 4).length;
    this.more.hidden = below === 0;
    this.more.textContent = below === 1 ? this.T('↓ 1 more order below', '↓ 1 altro ordine sotto') : this.T(`↓ ${below} more orders below`, `↓ altri ${below} ordini sotto`);
  }
  scroll(direction) { this.root.scrollBy({top: direction * this.root.clientHeight * 0.6, behavior: 'smooth'}); }
};
