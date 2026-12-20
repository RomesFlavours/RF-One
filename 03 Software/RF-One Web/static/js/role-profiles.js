(function () {
  'use strict';
  var data = JSON.parse(document.getElementById('profile-data').textContent);
  var roles = new Map(data.roles.map(function (r) { return [String(r.id), r]; }));
  var areas = new Map(data.areas.map(function (a) { return [String(a.id), a]; }));
  var dialogs = {};
  document.querySelectorAll('.profile-overlay').forEach(function (overlay) {
    dialogs[overlay.id] = window.RFOneModal.create({ overlay: overlay });
  });
  function form(id) { return document.getElementById(id).querySelector('form'); }
  function reset(id) { var f = form(id); f.reset(); f.querySelectorAll('.profile-form-error').forEach(function (e) { e.remove(); }); return f; }
  function field(f, name, value) { var element = f.elements.namedItem(name); if (element) element.value = value; }
  // The Level only matters when the domain grants access (Whole domain or
  // Selected functions); with No access it is disabled and shown empty, so
  // the dialog never suggests a level that would not be saved.
  function syncLevel(box) {
    var checked = box.querySelector('[type=radio]:checked'), select = box.querySelector('select[name^="role_"]');
    if (!select) return;
    var placeholder = select.querySelector('option[data-no-level]');
    if (!placeholder) {
      placeholder = new Option('—', ''); placeholder.dataset.noLevel = '1'; placeholder.hidden = true;
      select.insertBefore(placeholder, select.firstChild);
    }
    var none = !checked || checked.value === 'none';
    if (none) { select.disabled = true; placeholder.selected = true; }
    else { select.disabled = false; if (placeholder.selected) select.options[1].selected = true; }
  }
  function syncLevels(f) { f.querySelectorAll('[data-domain]').forEach(syncLevel); }
  function permissionDialog(id, button) {
    var f = reset('permission-dialog'), role = roles.get(String(id)); if (!role) return;
    field(f, 'id', role.id); field(f, 'return_to', 'role-' + role.id);
    document.getElementById('permission-dialog-title').textContent = 'Permissions · ' + role.name;
    f.querySelectorAll('[data-domain]').forEach(function (box) {
      var code = box.dataset.domain, grant = role.permissions[code] || { mode: 'none', role: '', items: [] };
      field(f, 'access_' + code, grant.mode); field(f, 'role_' + code, grant.role);
      box.querySelectorAll('[type=checkbox]').forEach(function (cb) { cb.checked = grant.items.indexOf(cb.value) >= 0; });
    });
    syncLevels(f);
    dialogs['permission-dialog'].open(button);
  }
  // REGISTRY_ROLE_AREA_001: the area is never chosen per person. It is the area
  // of the role in the company (Roles & Areas table), shown read-only.
  function areaName(id) { var a = areas.get(String(id)); return a ? a.name + (a.active ? '' : ' · archived') : ''; }
  function companyRoleArea(companyId, roleId) { var map = (data.companyRoleArea || {})[String(companyId)] || {}; return map[String(roleId)] || null; }
  function roleAreaLabel(companyId, roleId, keptAreaId) {
    if (!roleId) return '—';
    var current = companyRoleArea(companyId, roleId), currentArea = current ? areas.get(String(current)) : null;
    var id = (currentArea && currentArea.active) ? current : (keptAreaId || current);
    return id ? areaName(id) : 'No area in this company: choose it in Roles & Areas';
  }
  function assignmentAreas() {
    var f = form('assignment-dialog'), out = f.querySelector('[data-assignment-area]'); if (!out) return;
    out.textContent = roleAreaLabel((data.memberCompany || {})[f.elements.membership_id.value], f.elements.role_id.value, null);
  }
  document.addEventListener('click', function (event) {
    var button = event.target.closest('button'), row = event.target.closest('[data-permission-row]');
    if (button && button.dataset.openManager) dialogs[button.dataset.openManager].open(button);
    else if (button && button.dataset.permissions) permissionDialog(button.dataset.permissions, button);
    else if (button && button.dataset.openDialog) { reset(button.dataset.openDialog); dialogs[button.dataset.openDialog].open(button); }
    else if (button && button.dataset.addAssignment) {
      var f = reset('assignment-dialog'); field(f, 'membership_id', button.dataset.addAssignment); field(f, 'return_to', 'membership-' + button.dataset.addAssignment);
      assignmentAreas(); dialogs['assignment-dialog'].open(button);
    } else if (row && !event.target.closest('a,button,input,form')) permissionDialog(row.dataset.permissionRow, row.querySelector('[data-permissions]'));
  });
  form('assignment-dialog').elements.role_id.addEventListener('change', assignmentAreas);
  form('assignment-dialog').elements.membership_id.addEventListener('change', assignmentAreas);
  document.querySelectorAll('[data-autosubmit]').forEach(function (select) { select.addEventListener('change', function () { select.form.submit(); }); });
  form('permission-dialog').querySelectorAll('[type=checkbox]').forEach(function (checkbox) {
    checkbox.addEventListener('change', function () { if (checkbox.checked) {
      var box = checkbox.closest('[data-domain]'); var radio = box.querySelector('[type=radio][value=selected]'); if (radio) radio.checked = true;
      syncLevel(box);
    } });
  });
  form('permission-dialog').querySelectorAll('[data-domain] [type=radio]').forEach(function (radio) {
    radio.addEventListener('change', function () { syncLevel(radio.closest('[data-domain]')); });
  });

  var people = new Map(data.people.map(function(p){return [p.key,p];}));
  var editor = form('person-dialog'), roleRows = document.getElementById('person-role-rows');
  function selectedCompanies(){return Array.from(editor.querySelectorAll('[name=company_ids]:checked')).map(function(c){return c.value;});}
  // PR #50 (Product Owner, 2026-12-17): Clover keeps one role per employee per site. With two or more roles
  // in a company the manager chooses which one goes to Clover; RF-One never picks one by itself.
  function cloverChoices(){
    Array.from(roleRows.children).forEach(function(group){
      var box=group.querySelector('[data-clover-role-box]');if(!box)return;
      var select=box.querySelector('[data-clover-role]'),kept=select.value||select.dataset.initial||'',seen={};
      var ids=Array.from(group.querySelectorAll('.person-role-row [data-role]')).map(function(el){return el.value;}).filter(function(v){if(!v||seen[v])return false;seen[v]=true;return true;});
      select.replaceChildren(new Option('Choose the role for Clover',''));
      ids.forEach(function(id){var r=data.roles.find(function(x){return String(x.id)===id;});select.add(new Option(r?r.name:id,id));});
      select.value=ids.indexOf(kept)>=0?kept:'';box.hidden=ids.length<2;if(box.hidden)select.value='';
    });
  }
  function syncCloverRoles(){var out={};Array.from(roleRows.children).forEach(function(group){var el=group.querySelector('[data-clover-role]');if(el)out[group.dataset.companyId]=el.value;});editor.elements.clover_roles.value=JSON.stringify(out);}
  function syncPersonRoles(){syncCloverRoles();editor.elements.person_roles.value=JSON.stringify(Array.from(roleRows.querySelectorAll('.person-role-row')).map(function(row){return {company_id:row.dataset.companyId,role_id:row.querySelector('[data-role]').value,effective_from:row.querySelector('[data-effective]').value};}));}
  function systemAuthorizations(person){
    if (trainingRequest) {
      trainingRequest.abort();
      trainingRequest = null;
      document.getElementById('person-send-training').disabled = false;
    }
    var link=document.getElementById('person-system-authorizations'),help=document.getElementById('person-authorizations-help');
    link.hidden=!person;document.getElementById('person-reset-password').hidden=!person;field(document.getElementById('person-password-form'),'person',person?person.key:'');
    var accessForm=document.getElementById('person-access-form');field(accessForm,'person',person?person.key:'');
    var training=document.getElementById('person-send-training');if(training){training.hidden=!(person&&String(person.key).indexOf('employee:')===0);field(document.getElementById('person-training-form'),'person',person?person.key:'');}
    document.querySelectorAll('[data-employee-action]').forEach(function (link) {
      var employee = person && /^employee:([0-9]+)$/.exec(person.key);
      link.hidden = !employee;
      if (employee) link.href = link.dataset.employeeAction.replace('/0/', '/' + employee[1] + '/');
      else link.removeAttribute('href');
    });
    help.textContent=person?'RF1 account: '+person.account_label+'. Opens Domain Access for this account in a separate window. Your unsaved changes here are retained.':'Save the person first to manage their system authorizations.';
  }
  function companyGroups(){
    var selected=selectedCompanies();
    Array.from(roleRows.children).forEach(function(group){if(selected.indexOf(group.dataset.companyId)<0)group.remove();});
    editor.querySelectorAll('[name=company_ids]:checked').forEach(function(cb){
      var id=cb.value;
      if(Array.from(roleRows.children).some(function(g){return g.dataset.companyId===id;}))return;
      var group=document.createElement('section');group.className='person-company-group';group.dataset.companyId=id;
      var title=document.createElement('h4');title.textContent=cb.parentElement.textContent.trim();group.append(title);
      var rows=document.createElement('div');rows.className='company-role-rows';group.append(rows);
      var add=document.createElement('button');add.type='button';add.className='link-button';add.textContent='Add role';add.addEventListener('click',function(){roleRow({company_id:id});cloverChoices();});group.append(add);
      var box=document.createElement('label');box.className='person-clover-role';box.hidden=true;box.setAttribute('data-clover-role-box','');box.textContent='Role on Clover ';
      var choice=document.createElement('select');choice.setAttribute('data-clover-role','');choice.dataset.initial=String((editor.dataset.cloverRoles?JSON.parse(editor.dataset.cloverRoles):{})[id]||'');box.append(choice);
      var hint=document.createElement('small');hint.className='muted';hint.textContent=' Clover keeps one role per employee at this site: choose the one to synchronize.';box.append(hint);
      group.append(box);roleRows.append(group);
    });
  }
  function roleRow(value){
    value=value||{};
    var row=document.createElement('div');row.className='person-role-row';
    function select(label,attribute){var wrap=document.createElement('label');wrap.textContent=label;var el=document.createElement('select');el.required=true;el.setAttribute(attribute,'');wrap.append(el);row.append(wrap);return el;}
    row.dataset.companyId=String(value.company_id);
    var role=select('Role','data-role');
    role.add(new Option('Choose a role',''));
    data.roles.forEach(function(r){if(r.active || Number(value.role_id)===r.id)role.add(new Option(r.name,r.id));});
    role.value=value.role_id||'';
    // The area is not chosen here: it is the role's current area in the company,
    // applied on save. Only when the role has no usable area there does a saved
    // assignment show (and keep) the area it was recorded with.
    var areaWrap=document.createElement('span');areaWrap.className='person-role-area';areaWrap.textContent='Area ';
    var area=document.createElement('output');area.setAttribute('data-area-label','');areaWrap.append(area);row.append(areaWrap);
    var keptRole=String(value.role_id||''),keptArea=value.area_id||null;
    function showArea(){area.textContent=roleAreaLabel(value.company_id,role.value,role.value&&role.value===keptRole?keptArea:null);}
    showArea();role.addEventListener('change',showArea);role.addEventListener('change',cloverChoices);
    // REGISTRY_EFFECTIVE_DATE_001: the day the role took effect, separate from the day it was entered.
    var effWrap=document.createElement('label');effWrap.textContent='Effective from';
    var eff=document.createElement('input');eff.type='date';eff.setAttribute('data-effective','');
    var today=new Date();eff.max=today.getFullYear()+'-'+String(today.getMonth()+1).padStart(2,'0')+'-'+String(today.getDate()).padStart(2,'0');
    eff.value=value.effective_from||'';effWrap.append(eff);
    if(value.entered_on&&value.entered_on!==value.effective_from){var entered=document.createElement('small');entered.className='person-role-entered';entered.textContent='Entered on '+value.entered_on;effWrap.append(entered);}
    else if(!value.effective_from){var hint=document.createElement('small');hint.className='person-role-entered';hint.textContent='Leave empty for today';effWrap.append(hint);}
    row.append(effWrap);
    var remove=document.createElement('button');remove.type='button';remove.className='link-button';remove.textContent='Remove';remove.addEventListener('click',function(){row.remove();cloverChoices();});row.append(remove);var group=Array.from(roleRows.children).find(function(g){return g.dataset.companyId===String(value.company_id);});if(group)group.querySelector('.company-role-rows').append(row);
  }
  let trainingRequest;
  function trainingNotice(message, archived) {
    editor.querySelector('[data-training-notice]')?.remove();
    const notice = document.createElement('p');
    notice.dataset.trainingNotice = '';
    notice.className = 'profile-form-error';
    notice.setAttribute('role', 'alert');
    notice.tabIndex = -1;
    notice.textContent = message;
    if (archived) {
      const link = document.createElement('a');
      link.href = '/training/manage/students?archived=1';
      link.target = '_blank';
      link.rel = 'noopener';
      link.textContent = 'Open archived students';
      notice.append(' ', link);
    }
    editor.prepend(notice);
    notice.focus();
    notice.scrollIntoView({block:'nearest'});
  }
  async function openTraining(url, form) {
    if (trainingRequest) return;
    const controller = new AbortController();
    trainingRequest = controller;
    const timeout = setTimeout(() => controller.abort(), 30000);
    const button = document.getElementById('person-send-training');
    button.disabled = true;
    const current = () => controller === trainingRequest && !editor.closest('.profile-overlay').hidden;
    try {
      const response = await fetch(url, {
        method: form ? 'POST' : 'GET', body: form ? new FormData(form) : undefined,
        headers: {Accept:'application/json'}, redirect:'error', signal:controller.signal
      });
      if (!current()) return;
      if (response.status === 403) return trainingNotice('Access denied. Ask an administrator to verify your Registry and Training trainer permissions.');
      if (response.status === 400) return trainingNotice('The request expired or is invalid. Reopen Registry and try again.');
      const result = await response.json();
      if (!current()) return;
      if (result.error) return trainingNotice(result.error, result.archived);
      if (!response.ok || !result.next) throw new Error();
      location.assign(result.next);
    } catch (err) {
      if (current()) trainingNotice('Could not open Training. Check your session and try again. Your edits are still here.');
    } finally {
      clearTimeout(timeout);
      if (controller === trainingRequest) { trainingRequest = null; button.disabled = false; }
    }
  }
  document.getElementById('person-training-form')?.addEventListener('submit', function (event) {
    event.preventDefault();
    openTraining(location.href, this);
  });
  editor.querySelector('[data-employee-action]')?.addEventListener('click', function (event) {
    event.preventDefault();
    openTraining(this.href);
  });
  function editPerson(p,b){
    if(!p)return;
    reset('person-dialog');clearCreateAnswers('');field(editor,'edit_token',newCreateToken());field(editor,'person',p.key);field(editor,'name',p.name);field(editor,'email',p.email||'');field(editor,'phone',p.phone||'');field(editor,'tab','people');roleRows.replaceChildren();
    editor.querySelectorAll('[name=company_ids]').forEach(function(cb){cb.checked=p.companies.indexOf(Number(cb.value))>=0;cb.disabled=cb.dataset.companyActive==='false'&&!cb.checked;});
    field(editor,'action','person_save');document.getElementById('person-dialog-title').textContent='Edit person';document.getElementById('person-dismissal').hidden=p.key.indexOf('employee:')!==0;document.getElementById('person-dismiss-button').disabled=true;
    editor.dataset.cloverRoles=JSON.stringify(p.clover_roles||{});
    systemAuthorizations(p);companyGroups();p.assignments.forEach(roleRow);cloverChoices();dialogs['person-dialog'].open(b);
  }
  document.addEventListener('click',function(e){var b=e.target.closest('[data-edit-person]');if(b)editPerson(people.get(b.dataset.editPerson),b);});
  editor.querySelectorAll('[name=company_ids]').forEach(function(cb){cb.addEventListener('change',companyGroups);});
  var dismissalDate=document.getElementById('person-dismissal-date'),dismissButton=document.getElementById('person-dismiss-button');
  dismissalDate.max=new Date().toISOString().slice(0,10);
  dismissalDate.addEventListener('input',function(){dismissButton.disabled=!dismissalDate.value||!dismissalDate.validity.valid;});
  // REGISTRY_ADD_PERSON_001 (Product Owner, 2026-12-18): one Add person = one token. The server keeps the card
  // created with it, so a repeated or simultaneous submission of the same form never creates a second person.
  function newCreateToken(){
    if(window.crypto&&window.crypto.randomUUID)return window.crypto.randomUUID();
    var bytes=new Uint8Array(16);window.crypto.getRandomValues(bytes);
    return Array.from(bytes).map(function(b){return b.toString(16).padStart(2,'0');}).join('');
  }
  function clearCreateAnswers(token){field(editor,'create_token',token||'');field(editor,'same_clover_record','');field(editor,'duplicate_decision','');}
  editor.addEventListener('input',function(e){
    if (['name','email','phone'].includes(e.target.name)) {
      field(editor,'duplicate_decision',''); field(editor,'same_clover_record','');
      editor.querySelectorAll('.profile-form-error').forEach(function(el){ el.remove(); });
    }
  });
  var saveButton=document.getElementById('person-save-button'),saveLabel=saveButton?saveButton.textContent:'';
  function unlockSave(){delete editor.dataset.submitting;editor.querySelectorAll('.profile-same-clover button').forEach(function(b){ b.disabled=false; });if(saveButton){saveButton.disabled=false;saveButton.textContent=saveLabel;}}
  window.addEventListener('pageshow',function(event){if(event.persisted)unlockSave();});   // back/forward cache
  document.querySelector('[data-new-person]')?.addEventListener('click',function(e){reset('person-dialog');clearCreateAnswers(newCreateToken());field(editor,'person','');field(editor,'action','person_create');systemAuthorizations(null);field(editor,'tab','people');roleRows.replaceChildren();editor.dataset.cloverRoles='{}';document.getElementById('person-dialog-title').textContent='Add person';document.getElementById('person-dismissal').hidden=true;editor.querySelectorAll('[name=company_ids]').forEach(function(cb){cb.checked=false;cb.disabled=cb.dataset.companyActive==='false';});dialogs['person-dialog'].open(e.currentTarget);});
  editor.addEventListener('submit',function(e){
    // One submission only: a second click, Enter or the dismissal button while saving sends nothing.
    if(editor.dataset.submitting){e.preventDefault();return;}
    if(e.submitter===dismissButton){if(!dismissalDate.value||!dismissalDate.validity.valid){e.preventDefault();return;}field(editor,'action','person_dismiss');}
    syncPersonRoles();
    editor.dataset.submitting='1';
    editor.querySelectorAll('.profile-same-clover button').forEach(function(b){ b.disabled=true; });
    if(saveButton){saveButton.disabled=true;saveButton.textContent=document.documentElement.lang==='it'?'Salvataggio…':'Saving...';}
    dismissButton.disabled=true;
  });
  document.querySelectorAll('[data-person-filter]').forEach(function(select){select.addEventListener('change',function(){
    var name=document.getElementById('filter-name').value,company=document.getElementById('filter-company').value,role=document.getElementById('filter-role').value,count=0;
    document.querySelectorAll('[data-person-row]').forEach(function(row){var p=people.get(row.dataset.personRow);var matches=(!name||p.key===name)&&(!company||p.companies.indexOf(Number(company))>=0)&&(!role||p.assignments.some(function(a){return a.role_id===Number(role)&&(!company||a.company_id===Number(company));}));row.hidden=!matches;if(matches)count++;});document.getElementById('people-empty').hidden=count>0;
  });});
  if (data.reopen?.action?.[0] === 'person_training') {
    // This form carries only the card key. Rebuild the editor from the full saved card.
    data.returnPerson = data.reopen.person[0];
    data.cardErrors = [data.error];
    data.reopen = null;
  }
  if (data.reopen) {
    var action = (data.reopen.action || [''])[0], id = { role_save: 'roles-manager', area_save: 'areas-manager', archive: null, restore: null, permissions: 'permission-dialog', membership: 'membership-dialog', assignment: 'assignment-dialog', person_save: 'person-dialog', person_create: 'person-dialog', person_dismiss: 'person-dialog' }[action];
    if (id === 'roles-manager' || id === 'areas-manager') {
      // Manager dialogs hold one form per row: show the error, never refill them.
      var panel = document.getElementById(id).querySelector('.profile-modal');
      if (data.error) { var message = document.createElement('p'); message.className = 'profile-form-error'; message.setAttribute('role', 'alert'); message.textContent = data.error; panel.insertBefore(message, panel.children[1]); }
      dialogs[id].open();
    } else if (id) {
      var f = reset(id);
      Object.keys(data.reopen).forEach(function (name) {
        var values = data.reopen[name];
        f.querySelectorAll('[name="' + name + '"]').forEach(function (el) {
          if (el.type === 'checkbox' || el.type === 'radio') el.checked = values.indexOf(el.value) >= 0;
          else el.value = values[0];
        });
      });
      if (id === 'permission-dialog') syncLevels(f);
      if (id === 'assignment-dialog') { assignmentAreas(); field(f, 'area_id', (data.reopen.area_id || [''])[0]); }
      if (id === 'person-dialog') { systemAuthorizations(people.get(editor.elements.person.value)); document.getElementById('person-dialog-title').textContent=action==='person_create'?'Add person':'Edit person'; document.getElementById('person-dismissal').hidden=action==='person_create'||editor.elements.person.value.indexOf('employee:')!==0;dismissButton.disabled=!dismissalDate.value||!dismissalDate.validity.valid; editor.dataset.cloverRoles=(data.reopen.clover_roles || ['{}'])[0] || '{}'; roleRows.replaceChildren();companyGroups(); try { JSON.parse((data.reopen.person_roles || ['[]'])[0]).forEach(roleRow); } catch (e) {} cloverChoices(); }
      if (data.error) { var error = document.createElement('p'); error.className = 'profile-form-error'; error.setAttribute('role', 'alert'); error.textContent = data.error; f.prepend(error); }
      // New person with the same name as a Clover record without a card: the manager answers, nothing is guessed.
      if (id === 'person-dialog' && data.reopen.ask_same_clover && error) {
        var it = document.documentElement.lang === 'it', row = document.createElement('span'); row.className = 'profile-same-clover';
        [['yes', it ? 'Sì, è la stessa persona' : 'Yes, same person'], ['no', it ? 'No, è un\'altra persona' : 'No, a different person']].forEach(function (answer) {
          var b = document.createElement('button'); b.type = 'button'; b.textContent = answer[1]; b.className = 'button'; b.style.marginRight = '.5rem'; b.style.marginTop = '.5rem';
          b.addEventListener('click', function () { var h = f.querySelector('[name=same_clover_record]'); if (!h) { h = document.createElement('input'); h.type = 'hidden'; h.name = 'same_clover_record'; f.append(h); } h.value = answer[0]; f.requestSubmit ? f.requestSubmit() : f.submit(); });
          row.append(b);
        });
        error.append(document.createElement('br'), row);
      }
      // REGISTRY_ADD_PERSON_001: possible duplicates anywhere in Registry. Nothing is merged; the manager opens
      // the existing person, confirms a different person (recorded in its history) or cancels.
      if (id === 'person-dialog' && data.reopen.ask_duplicate && error) {
        var itd = document.documentElement.lang === 'it', matches = [];
        try { matches = JSON.parse((data.reopen.duplicate_matches || ['[]'])[0]); } catch (e) {}
        var box = document.createElement('div'); box.className = 'profile-duplicates'; box.setAttribute('data-duplicate-question', '');
        var table = document.createElement('table'), head = document.createElement('tr');
        [itd ? 'Nome' : 'Name', itd ? 'Sede e ruolo' : 'Site and role', itd ? 'Dati identificativi' : 'Identifying data', itd ? 'Corrisponde per' : 'Matches on', ''].forEach(function (label) { var th = document.createElement('th'); th.textContent = label; head.append(th); });
        table.append(head);
        var matchedLabel = { name: itd ? 'nome' : 'name', email: 'email', phone: itd ? 'telefono' : 'phone' };
        matches.forEach(function (match) {
          var tr = document.createElement('tr'); tr.setAttribute('data-duplicate', match.key);
          var sites = (match.sites || []).map(function (s) { return s.site + (s.roles.length ? ' · ' + s.roles.join(', ') : ''); }).join('; ') || (itd ? 'Nessuna sede attiva' : 'No current site');
          if (match.dismissed) sites += itd ? ' (dimesso)' : ' (dismissed)';
          var ids = ['#' + match.id, match.email, match.phone].filter(Boolean).join(' · ');
          [match.name, sites, ids, (match.matched || []).map(function (k) { return matchedLabel[k] || k; }).join(', ')].forEach(function (text) { var td = document.createElement('td'); td.textContent = text; tr.append(td); });
          var cell = document.createElement('td'), open = document.createElement('a'); open.className = 'button';
          open.textContent = itd ? 'Apri la persona esistente' : 'Open existing person';
          open.href = location.pathname + '?tab=people&person=' + encodeURIComponent(match.key);
          open.setAttribute('data-open-existing', match.key); cell.append(open); tr.append(cell); table.append(tr);
        });
        var actions = document.createElement('span'); actions.className = 'profile-same-clover';
        var create = document.createElement('button'); create.type = 'button'; create.className = 'button'; create.style.marginRight = '.5rem'; create.style.marginTop = '.5rem';
        create.textContent = itd ? 'Crea comunque – Persona diversa' : 'Create anyway – Different person'; create.setAttribute('data-create-anyway', '');
        create.addEventListener('click', function () { field(f, 'duplicate_decision', 'different'); f.requestSubmit ? f.requestSubmit() : f.submit(); });
        var cancel = document.createElement('button'); cancel.type = 'button'; cancel.className = 'link-button';
        cancel.textContent = itd ? 'Annulla' : 'Cancel'; cancel.setAttribute('data-duplicate-cancel', '');
        cancel.addEventListener('click', function () { dialogs['person-dialog'].close(); });
        if (!matches.some(function(match){ return match.blocked; })) actions.append(create);
        actions.append(cancel); box.append(table, actions); error.append(box);
      }
      dialogs[id].open();
    }
  }
  if (!data.reopen && (location.hash === '#roles-manager' || location.hash === '#areas-manager')) dialogs[location.hash.slice(1)].open();
  if (location.hash === '#people-table') {
    var peopleTable = document.getElementById('people-table');
    if (peopleTable) peopleTable.open = true;
  }
  if (!data.reopen && data.returnPerson) {
    var returnPerson=people.get(data.returnPerson);
    if(returnPerson){
      var table=document.getElementById('people-table');if(table)table.open=true;
      var button=Array.from(document.querySelectorAll('[data-edit-person]')).find(function(b){return b.dataset.editPerson===data.returnPerson;});
      editPerson(returnPerson,button);
      if (data.cardErrors?.length) trainingNotice(data.cardErrors.join(' '));
    }
  }
  var summary = document.getElementById('sync-summary');
  if (summary) {
    var italian = document.documentElement.lang === 'it';
    var filters = Array.from(document.querySelectorAll('[data-person-filter]'));
    var saved = null, pending = new Set(), list = document.getElementById('people-table');
    var originY = window.scrollY;
    var panes = Array.from(list.querySelectorAll('.table-scroll,.registry-table-card'));
    document.addEventListener('click', function(e) {
      if (e.target.closest('[data-edit-person]')) originY = window.scrollY;
    }, true);
    editor.addEventListener('submit', function(e) {
      if (e.defaultPrevented || editor.elements.action.value !== 'person_save') return;
      try {
        sessionStorage.setItem('registry-return', JSON.stringify({
          key: editor.elements.person.value, y: originY, offsets: panes.map(p => p.scrollLeft), filters: filters.map(f => f.value)
        }));
      } catch (_) {}
    });
    try {
      saved = JSON.parse(sessionStorage.getItem('registry-return'));
      sessionStorage.removeItem('registry-return');
    } catch (_) {}
    if (saved) {
      list.open = true;
      filters.forEach(function(f,i){ f.value = saved.filters[i] || ''; });
      if (filters.length) filters[0].dispatchEvent(new Event('change'));
      if (!data.reopen) window.addEventListener('pageshow', function(){
        requestAnimationFrame(function(){ window.scrollTo(0,saved.y); panes.forEach((p,i) => {p.scrollLeft = saved.offsets[i];}); });
      }, {once:true});
    }
    function render(p) {
      var row = document.querySelector('[data-person-row="' + p.key + '"]');
      if (!row) return;
      var label = row.querySelector('[data-sync-status]');
      if (p.sync_result === null) {
        pending.add(p.key);
        label.textContent = italian ? '🟡 Clover in corso' : '🟡 Syncing Clover';
      } else {
        pending.delete(p.key);
        label.textContent = p.sync_result.map(function(r) {
          var ok = ['DONE','UNCHANGED','LINKED','CREATED','KEPT'].includes(r.state);
          var status = ok ? (italian ? '🟢 Allineato' : '🟢 Synced') :
            (italian ? '🔴 Non allineato' : '🔴 Not synced');
          return r.site + ' · ' + status + (r.reason ? ' — ' + r.reason : '');
        }).join(' | ') || (italian ? 'Clover non applicabile' : 'Clover not applicable');
      }
      if (saved && p.key === saved.key && row.hidden) summary.textContent = p.name + ' · ' + label.textContent;
    }
    people.forEach(function(p){ if (p.sync_result !== undefined) render(p); });
    async function poll() {
      if (!pending.size) return;
      var url = new URL(summary.dataset.url, location.href);
      Array.from(pending).slice(0,100).forEach(k => url.searchParams.append('card', k.split(':')[1]));
      try {
        var res = await fetch(url, {cache:'no-store'});
        if (!res.ok) throw new Error();
        var rows = (await res.json()).rows;
        summary.textContent = '';
        rows.forEach(function(r) {
          var p = people.get(r.key);
          p.sync_result = r.result;
          var cell = document.querySelector('[data-person-row="' + r.key + '"] [data-links]');
          cell.replaceChildren();
          r.clover_ids.forEach(function(link) {
            var line = document.createElement('div');
            line.textContent = link.site + ': ' + link.id;
            cell.append(line);
          });
          if (!r.clover_ids.length) cell.textContent = '—';
          render(p);
        });
        if (pending.size) setTimeout(poll, 2000);
      } catch (_) {
        summary.textContent = italian ? 'Stato Clover non disponibile. Ricarica la pagina.' : 'Clover status unavailable. Reload the page.';
      }
    }
    if (pending.size) setTimeout(poll, 1000);
  }
}());
