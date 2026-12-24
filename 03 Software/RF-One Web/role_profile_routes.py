"""Administration of shared role profiles and explicit company participation."""
import json
import os
from collections import defaultdict
from flask import request, render_template, redirect, url_for, flash, abort, session as browser_session, g
from sqlalchemy import select, or_
from sqlalchemy.exc import IntegrityError
from rfone_data_store import models as m, employee_directory as directory
from rfone_data_store import access_profiles as profiles, clover_role_sync as clover_sync, registry_trainee


def register_role_profile_routes(app,*,SessionFactory,require_admin,load_current_account,require_csrf,domains):
    from rfone_data_store.web_access import install_access_context
    install_access_context(app, SessionFactory, load_current_account)
    from clover_sync_routes import register_clover_sync_routes, sync_person_after_save  # Registry -> Clover per site
    register_clover_sync_routes(app, SessionFactory=SessionFactory, require_admin=require_admin, require_csrf=require_csrf)

    from registry_employee_actions import register
    register(app, SessionFactory, require_admin, load_current_account, require_csrf)
    # REGISTRY_DUPLICATE_WATCH_001: the daily duplicate check, its banner and list page (admins only).
    from registry_duplicate_watch_routes import register_duplicate_watch_routes, banner as duplicate_banner
    from monthly_staff_check_routes import register_monthly_staff_check_routes
    register_monthly_staff_check_routes(app, SessionFactory=SessionFactory, load_current_account=load_current_account,
                                        require_csrf=require_csrf)
    register_duplicate_watch_routes(app, SessionFactory=SessionFactory, require_admin=require_admin,
                                    load_current_account=load_current_account, require_csrf=require_csrf)

    @app.context_processor
    def role_profile_context():
        summaries=defaultdict(lambda:{'companies':set(),'roles':set()})
        with SessionFactory() as db:
            account=load_current_account(db)
            available=profiles.company_ids_for_account(db,account.id) if account else set()
            companies=list(db.scalars(select(profiles.CompanyContext).where(profiles.CompanyContext.id.in_(available)).order_by(profiles.CompanyContext.name)))
        summaries_loaded = False
        def person_summary(kind, identity):
            nonlocal summaries_loaded
            if not summaries_loaded:
                with SessionFactory() as db:
                    for member,company in db.execute(select(profiles.CompanyMembership,profiles.CompanyContext.name).join(
                        profiles.CompanyContext,profiles.CompanyContext.id==profiles.CompanyMembership.company_id).where(profiles.CompanyMembership.valid_to.is_(None))):
                        target=('employee' if member.employee_id is not None else 'account',member.employee_id or member.account_id)
                        summaries[target]['companies'].add(company)
                    for member,role,area,company in db.execute(select(profiles.CompanyMembership,m.RestaurantRole.name,m.OperationalArea.name,profiles.CompanyContext.name).join(
                        profiles.RoleProfileAssignment,profiles.RoleProfileAssignment.membership_id==profiles.CompanyMembership.id).join(m.RestaurantRole,
                        m.RestaurantRole.id==profiles.RoleProfileAssignment.role_id).join(m.OperationalArea,
                        m.OperationalArea.id==profiles.RoleProfileAssignment.area_id).join(profiles.CompanyContext,profiles.CompanyContext.id==profiles.CompanyMembership.company_id).where(
                        profiles.CompanyMembership.valid_to.is_(None),profiles.RoleProfileAssignment.valid_to.is_(None))):
                        target=('employee' if member.employee_id is not None else 'account',member.employee_id or member.account_id)
                        summaries[target]['roles'].add(f'{role} · {area} · {company}')
                    # CLOVER_AUTO_FILE_001 (Shelbi, 14 Dec 2026): a trainee added in Clover ("Tainee" at Mount
                    # Dora) shows as Trainee on the card until Registry gives a job role.
                    for link,site in db.execute(select(m.EmployeeCloverLink,m.Location.name).join(m.Location,
                            m.Location.id==m.EmployeeCloverLink.location_id).where(m.EmployeeCloverLink.employee_id.is_not(None),
                            m.EmployeeCloverLink.state=='PRESENT')):
                        if any((r.get('name') or '').strip().casefold() in ('trainee','tainee') for r in ((link.snapshot or {}).get('roles') or [])):
                            summaries[('employee',link.employee_id)]['roles'].add(f'Trainee · {site}')
                summaries_loaded = True
            return summaries[(kind, identity)]
        return {'registry_it':os.environ.get('RFONE_UI_LANGUAGE') == 'it',
                'registry_ui':lambda text:({'How Registry works':'Come funziona Registry','How this page works':'Come funziona questa pagina','Close':'Chiudi'}.get(text,text) if os.environ.get('RFONE_UI_LANGUAGE') == 'it' else text),
                'profile_companies':companies,'profile_company_id':profiles.company_context.get(),
                'can_manage_profiles':bool(account and (account.is_admin or account.is_owner)),
                'person_profile_summary':person_summary}

    @app.route('/admin/access-company',methods=['POST'])
    def switch_access_company():
        require_csrf()
        with SessionFactory() as db:
            account=load_current_account(db)
            try:identity=int(request.form.get('company_id',''))
            except ValueError:abort(400)
            if not account or identity not in profiles.company_ids_for_account(db,account.id):abort(403)
        browser_session['rfone_company_context']=identity
        return redirect(url_for('home'))

    def add_training_contacts(db, people_rows):
        """People entered in Training: when the Registry has no email or phone of its own, show the ones
        Training holds (login email of the linked account, phone of the Training profile). Read only: they
        become Registry data when the person is saved from Edit."""
        from rfone_data_store.training import workspace as training_ws
        links={l.rfone_account_id:l.training_account_id for l in db.scalars(select(m.RFOneTrainingIdentityLink))}
        accounts_of={row['key']:row.pop('training_accounts',None) or [] for row in people_rows}
        if not links:return
        profiles_by_training={p.training_account_id:p for p in db.scalars(select(training_ws.TrainingStudentProfile))}
        account_of_training={t:a for a,t in links.items()}
        accounts_by_card=defaultdict(list)
        for p in profiles_by_training.values():
            if p.employee_id is not None and p.training_account_id in account_of_training:accounts_by_card[p.employee_id].append(account_of_training[p.training_account_id])
        emails={a.id:(a.email or '').strip() for a in db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.id.in_(list(links))))}
        def training_contact(account_id):
            if account_id not in links:return '',''
            profile=profiles_by_training.get(links[account_id])
            return emails.get(account_id,''),((profile.phone if profile else '') or '').strip()
        for row in people_rows:
            kind,_,identity=row['key'].partition(':')
            if not identity.isdigit() or kind not in ('employee','account'):continue
            identity=int(identity)
            found=[training_contact(aid) for aid in dict.fromkeys(accounts_of[row['key']]+accounts_by_card[identity])] if kind=='employee' else [training_contact(identity)]
            email=next((e for e,_ in found if e),'')
            phone=next((p for _,p in found if p),'')
            if not (row.get('email') or '').strip() and email:row['email']=email
            if not (row.get('phone') or '').strip() and phone:row['phone']=phone[:64]

    def add_registry_status(db, people_rows):
        """Status from the one Registry: Employee, or Trainee (the STUDENT qualification Selection
        or Training gives). Trainees not yet activated have no account, so they are listed too."""
        from sqlalchemy import inspect as _inspect
        from rfone_data_store import people_registry as people, student_registry as students
        if not _inspect(db.connection()).has_table('person_qualifications'):
            for row in people_rows: row['status']='Employee' if row['key'].startswith('employee:') else ''
            return
        trainees=set(db.scalars(select(students.PersonQualification.person_id).where(students.PersonQualification.code=='STUDENT')))
        employees=set(db.scalars(select(people.PersonEmployeeLink.person_id)))
        if _inspect(db.connection()).has_table('person_company_statuses'):
            employees|=set(db.scalars(select(people.PersonCompanyStatus.person_id).where(people.PersonCompanyStatus.code=='EMPLOYEE')))
        person_by_account={l.account_id:l.person_id for l in db.scalars(select(people.PersonAccountLink))}
        listed=set()
        for row in people_rows:
            kind,identity=row['key'].split(':');identity=int(identity)
            if kind=='employee':
                row['status']='Employee';continue
            person=person_by_account.get(identity)
            listed.add(person)
            row['status']='Employee' if person in employees else 'Trainee' if person in trainees else ''
        for person in db.scalars(select(m.CandidatePerson).where(m.CandidatePerson.id.in_(trainees-employees-listed-set(person_by_account.values()))).order_by(m.CandidatePerson.full_name)):
            people_rows.append({'key':f'person:{person.id}','account_label':'Not activated yet','email':person.primary_email,'phone':person.primary_phone,
                'access_url':None,'name':person.full_name or 'Name to complete','companies':[],'assignments':[],'status':'Trainee','readonly':True})

    def target_choices(db, account_people, accounts):
        choices={f'employee:{p.id}':p.display_name or 'Name to complete' for p in directory.employee_options(db)}
        for account in sorted((a for a in accounts if a.status == 'ACTIVE'), key=lambda a:a.display_name):
            if account_people[account.id] is None:
                choices[f'account:{account.id}']=f'{account.display_name} · external account'
        return choices

    def add_clover_ids(db, people_rows):
        """People list, column Clover ID: the Clover employee IDs already linked to each card, by site
        (company name). Read from the database only; no Clover call."""
        from rfone_data_store.hire_flow import sites
        names = {c.id: c.name for c in db.scalars(select(profiles.CompanyContext))}
        site_list = [s for s in sites(db) if s.merchant_id]                  # restaurant order: WP, then MD
        site_of = {s.merchant_id: names.get(s.company_id) or s.name for s in site_list}
        order = {s.merchant_id: i for i, s in enumerate(site_list)}
        cards = {int(row['key'].split(':')[1]) for row in people_rows if row['key'].startswith('employee:')}
        found = defaultdict(list)
        if cards:
            for link in db.scalars(select(m.EmployeeCloverLink).where(
                    m.EmployeeCloverLink.employee_id.in_(cards),
                    m.EmployeeCloverLink.state.not_in(clover_sync.INACTIVE_LINK_STATES))
                    .order_by(m.EmployeeCloverLink.id)):
                found[link.employee_id].append({'site': site_of.get(link.merchant_id, link.merchant_id),
                                                'id': link.external_employee_id, 'order': order.get(link.merchant_id, len(order))})
        for row in people_rows:
            kind, _, identity = row['key'].partition(':')
            row['clover_ids'] = sorted(found.get(int(identity), []), key=lambda x: x['order']) if kind == 'employee' else []

    def replayed_create(db, token):
        """REGISTRY_ADD_PERSON_001: answer a repeated Add person submission with the card the first one
        created. No second card, no second Clover creation; the modal closes and the list is reloaded."""
        card = profiles.card_for_create_token(db, token)
        name = getattr(db.get(m.Employee, card), 'display_name', '') if card else ''
        flash(f"Registry: {name} è già stata salvata da questo inserimento. Nessuna seconda creazione."
              if os.environ.get('RFONE_UI_LANGUAGE') == 'it' else
              f"Registry: {name} was already saved by this submission. Nothing was created twice.", 'info')
        return redirect(url_for('role_profiles_home', tab='people', _anchor='people-table'))

    import registry_background as background
    dispatcher = background.Dispatcher(app, SessionFactory)

    @app.get('/admin/roles/sync-status')
    @require_admin
    def registry_sync_status():
        with SessionFactory() as db:
            account = load_current_account(db)
            if not account.is_owner:
                employee = directory.context_person_id(db, 'RFONE_ACCOUNT', account.id)
                if employee is not None and not directory.employee_is_active(db.get(m.Employee, employee), []):
                    abort(403)
            cards = request.args.getlist('card', type=int)[:100]
            rows = [{'key': f'employee:{card}'} for card in cards]
            add_clover_ids(db, rows)
            jobs = background.latest(db, cards)
            for card, row in zip(cards, rows):
                row['result'] = jobs[card].result if card in jobs else []
            if any(row['result'] is None for row in rows):
                dispatcher.start()
            return {'rows': rows}, 200, {'Cache-Control': 'no-store'}

    @app.route('/admin/roles',methods=['GET','POST'])
    @require_admin
    def role_profiles_home():
        with SessionFactory() as db:
            account=load_current_account(db)
            if not account.is_owner:
                employee_id=directory.context_person_id(db,'RFONE_ACCOUNT',account.id)
                if employee_id is not None and not directory.employee_is_active(db.get(m.Employee,employee_id),[]):abort(403)
            # On POST the submitted form is authoritative: the page URL may still
            # carry a stale or empty ?person= from the previous redirect.
            source=request.form if request.method=='POST' else request.args
            tab=source.get('tab',request.args.get('tab','people'))
            if tab=='areas':tab='roles'           # REGISTRY_ROLE_AREA_001: one Roles & Areas tab
            if tab not in ('roles','companies','people'):tab='people'
            company=source.get('company',request.args.get('company',''))
            person=source.get('person',request.args.get('person',''))
            if person:
                try:
                    target_kind,target_id=person.split(':');target_id=int(target_id)
                    if target_kind=='account':
                        canonical=directory.context_person_id(db,'RFONE_ACCOUNT',target_id)
                        if canonical is not None:person=f'employee:{canonical}'
                    elif target_kind=='employee':person=f'employee:{directory.resolve_employee_id(db,target_id)}'
                    else:abort(400)
                except ValueError:abort(400)
            if request.method=='POST':
                require_csrf()
                sync_card_id, sync_companies = None, set()
                actor_id = account.id
                try:
                    action=request.form.get('action','')
                    identity=int(request.form.get('id','0') or 0)
                    anchor=request.form.get('return_to','catalog')
                    if action == 'clover_confirm':
                        directory.attach_link(db, link_id=int(request.form.get('link_id', '')),
                            employee_id=int(request.form['employee_id']) if request.form.get('employee_id') else None,
                            create_new=False, account_id=account.id)   # Registry to Clover one-way: never a person from Clover
                        anchor='clover-identities'
                        flash('Identità confermata e dati di lavoro attribuiti. Ricalcola le mance prima di finalizzarle.' if os.environ.get('RFONE_UI_LANGUAGE') == 'it' else 'Identity confirmed and held work attributed. Recalculate tips before finalizing.', 'info')
                    elif action in ('person_access','person_password'):
                        linked=profiles.ensure_profile_account(db,person,account.id)
                        db.commit()
                        return redirect(url_for('admin_account_edit',account_id=linked.id,from_person=person,_anchor='reset-password')) if action=='person_password' else redirect(url_for('admin_account_access',account_id=linked.id,from_person=person))
                    elif action=='person_training':
                        # Registry > Send to Training: New student prefilled from this card, linked to it on save.
                        kind,_,card_id=person.partition(':')
                        if kind!='employee' or not card_id.isdigit():raise ValueError('Save the person first, then send them to Training.')
                        from registry_employee_actions import card_training_destination
                        destination = card_training_destination(db, account, int(card_id))
                        if request.headers.get('Accept') == 'application/json':
                            return {'next': destination}
                        return redirect(destination)
                    elif action=='person_create' and profiles.card_for_create_token(db,request.form.get('create_token','').strip()):
                        # REGISTRY_ADD_PERSON_001: the same Add person submission arrived again (double click,
                        # Enter, resend): the first one already saved the card; nothing is created twice.
                        return replayed_create(db,request.form.get('create_token','').strip())
                    elif action=='person_create':
                        record=profiles.create_profile_person(db,name=request.form.get('name'),company_ids=request.form.getlist('company_ids'),assignments=json.loads(request.form.get('person_roles','[]')),clover_roles=json.loads(request.form.get('clover_roles') or '{}'),actor=account.id,same_clover_record=request.form.get('same_clover_record') or None,
                            create_token=request.form.get('create_token','').strip() or None,duplicate_decision=request.form.get('duplicate_decision') or None,**{key:request.form[key] for key in ('email','phone') if key in request.form})
                        person=f'employee:{record.id}';anchor='people-table'
                        sync_card_id=record.id
                        sync_companies=clover_sync.registry_company_ids(db,record.id)
                        for notice in getattr(record,'registry_notices',None) or []:flash(notice,'info')
                    elif action=='person_dismiss':
                        profiles.dismiss_profile_person(db,person,dismissal_date=request.form.get('dismissal_date'),actor=account.id)
                        anchor='dismissed-people'
                    elif action=='person_save':
                        sync_card_id,_=profiles.person_target(db,person)
                        edit_token = request.form.get('edit_token', '').strip()
                        if edit_token and sync_card_id is not None:
                            # One receipt per editor opening. Rollback also releases the receipt on validation errors.
                            import hashlib
                            key = hashlib.sha256(f'edit:{actor_id}:{sync_card_id}:{edit_token}'.encode()).hexdigest()
                            profiles.lock_registry_identity(db, ['edit:' + key])
                            if profiles.card_for_create_token(db, key) is not None:
                                flash('Modifiche già salvate.' if os.environ.get('RFONE_UI_LANGUAGE') == 'it'
                                      else 'Changes already saved.', 'info')
                                return redirect(url_for('role_profiles_home', tab='people', _anchor='people-table'))
                            db.add(profiles.RegistryCreateRequest(token=key, employee_id=sync_card_id, account_id=actor_id))
                        if sync_card_id is not None:
                            sync_companies=clover_sync.registry_company_ids(db,sync_card_id)
                        submitted = json.loads(request.form.get('person_roles','[]'))
                        selected = request.form.getlist('company_ids')
                        regular, pending = registry_trainee.prepare(db, sync_card_id, submitted, selected, actor_id)
                        if pending:
                            # A correction must not silently leave another edited site out of sync.
                            before = {cid: (clover_sync.registry_roles(db,sync_card_id,cid),
                                            clover_sync.clover_role_choice(db,sync_card_id,cid))
                                      for cid in sync_companies if cid not in pending}
                            old_name = db.get(m.Employee,sync_card_id).display_name
                        notices=profiles.save_person_profile(db,person,name=request.form.get('name'),company_ids=selected,assignments=regular,clover_roles=json.loads(request.form.get('clover_roles') or '{}'),actor=account.id,**{key:request.form[key] for key in ('email','phone') if key in request.form})
                        for notice in notices or []:flash(notice,'info')
                        if sync_card_id is not None:
                            sync_companies |= clover_sync.registry_company_ids(db,sync_card_id)
                        if pending:
                            registry_trainee.record(db, sync_card_id, pending, actor_id)
                            sync_companies = {cid for cid in sync_companies if cid in pending or
                                old_name != db.get(m.Employee,sync_card_id).display_name or
                                before.get(cid) != (clover_sync.registry_roles(db,sync_card_id,cid),
                                                    clover_sync.clover_role_choice(db,sync_card_id,cid))}
                        anchor='people-table'
                    elif action=='area_save':
                        profiles.save_area(db,name=request.form.get('area_name',request.form.get('name')),area_id=identity or None,actor=account.id)
                    elif action=='role_save':
                        # Manage roles: name only; a new role gets its area in the Roles & Areas table.
                        profiles.save_role(db,name=request.form.get('name'),area_ids=request.form.getlist('area_ids') or None,role_id=identity or None,actor=account.id)
                    elif action=='role_areas':
                        profiles.set_company_role_areas(db,company_id=int(request.form.get('company','')),
                            areas={key.removeprefix('area_'): value for key,value in request.form.items() if key.startswith('area_')},
                            expected_areas={key.removeprefix('before_area_'): value for key,value in request.form.items() if key.startswith('before_area_')},
                            actor=account.id)
                    elif action in ('archive','restore'):profiles.set_archived(db,request.form.get('kind'),identity,action=='archive',account.id)
                    elif action=='permissions':
                        values={d.code:{'mode':request.form.get('access_'+d.code,'none'),'role':request.form.get('role_'+d.code,''),'items':request.form.getlist('items_'+d.code)} for d in domains}
                        profiles.save_permissions(db,identity,values,domains,account.id)
                    elif action=='membership':
                        record=profiles.membership(db,person,int(request.form.get('company_id','')),account.id);anchor=f'membership-{record.id}'
                        sync_card_id=record.employee_id;sync_companies={record.company_id}
                    elif action=='assignment':
                        record=profiles.assign_role(db,membership_id=int(request.form.get('membership_id','')),role_id=int(request.form.get('role_id','')),area_id=int(request.form['area_id']) if request.form.get('area_id') else None,actor=account.id,effective_from=request.form.get('effective_from') or None)
                        member=db.get(profiles.CompanyMembership,record.membership_id)
                        sync_card_id=member.employee_id;sync_companies={member.company_id}
                    elif action in ('withdraw_membership','withdraw_assignment'):
                        member=db.get(profiles.CompanyMembership,identity) if action=='withdraw_membership' else None
                        if action=='withdraw_assignment':
                            assignment=db.get(profiles.RoleProfileAssignment,identity)
                            if assignment:member=db.get(profiles.CompanyMembership,assignment.membership_id)
                        if member:sync_card_id=member.employee_id;sync_companies={member.company_id}
                        profiles.withdraw(db,action.removeprefix('withdraw_'),identity,account.id)
                    elif action in ('clover_check','clover_release','clover_namesake'):
                        # REGISTRY_CLOVER_DUPLICATION_FIX_001: «Clover to verify». The decision is committed with the
                        # page's other changes; the sync below then runs the same checked creation as every save.
                        creation=int(request.form.get('creation_id','0') or 0)
                        sync_card_id,sync_companies,merchant=clover_sync.creation_target(db,creation)
                        if action=='clover_namesake':
                            clover_sync.confirm_namesake(db,creation,request.form.get('matches_digest',''),account.id)
                        elif action=='clover_release':
                            from rfone_data_store.technical.connectors.clover import employee_writer as clover_writer
                            try:writer=clover_writer.get_writer(merchant)
                            except clover_writer.WriterNotAvailable as exc:raise ValueError(str(exc))
                            if not clover_sync.release_creation(db,creation,writer,account.id):
                                flash('Clover mostra già il codice RF-One di questa persona: viene collegato quel dipendente, non ne viene creato un altro.'
                                      if os.environ.get('RFONE_UI_LANGUAGE') == 'it' else
                                      "Clover already shows this person's RF-One code: that employee is linked, no other one is created.",'info')
                        anchor='clover-review'
                    else:raise ValueError('Unknown action.')
                    queued = (action == 'person_save' and request.form.get('background_sync') == '1'
                              and sync_card_id is not None and bool(sync_companies))
                    if queued:
                        db.add(profiles.RegistrySyncJob(card=sync_card_id, actor=actor_id,
                                                       companies=sorted(sync_companies)))
                    db.commit()
                except (ValueError,IntegrityError,TypeError,KeyError) as exc:
                    db.rollback()
                    token=request.form.get('create_token','').strip()
                    if action=='person_create' and isinstance(exc,(IntegrityError,profiles.CreateTokenAlreadyUsed)) and profiles.card_for_create_token(db,token):
                        # A simultaneous submission of the same Add person won the token: return its card.
                        return replayed_create(db,token)
                    error=str(exc) if isinstance(exc,ValueError) else 'A matching active record already exists. Nothing saved.'
                    if action == 'person_training' and request.headers.get('Accept') == 'application/json':
                        from rfone_data_store.training.continuous import ArchivedStudent
                        return {'error': error, 'archived': isinstance(exc, ArchivedStudent)}, 422
                    # Reopen the same modal with its input and error.
                    dialog=request.form.to_dict(flat=False)
                    if isinstance(exc,profiles.SameCloverRecordQuestion):dialog['ask_same_clover']=['1']   # Yes / No buttons
                    if isinstance(exc,profiles.RegistryDuplicateQuestion):
                        dialog.pop('duplicate_decision', None)
                        dialog['ask_duplicate']=['1']; dialog['duplicate_matches']=[json.dumps(exc.matches)]
                    return render_page(db,tab,person,dialog=dialog,error=error,company=company),422
                if queued:
                    dispatcher.start()
                    flash('Registry salvato.' if os.environ.get('RFONE_UI_LANGUAGE')=='it' else 'Registry saved.', 'info')
                elif sync_card_id is not None and sync_companies:
                    sync_person_after_save(db, sync_card_id, sync_companies, actor_id)
                if action == 'person_dismiss':
                    flash("Registry: persona dimessa. Clover non modificato: disattivazione non distruttiva non verificata."
                          if os.environ.get('RFONE_UI_LANGUAGE') == 'it' else
                          "Registry: person dismissed. Clover unchanged: non-destructive deactivation not verified.", 'info')
                # The person query parameter opens the editor on the next page. Add person and Edit person close
                # the modal after a successful Registry save (REGISTRY_ADD_PERSON_001): the list is reloaded and
                # the Registry/Clover outcome is shown as a message; a second Save cannot create the person again.
                return_person = None if action in ('person_save', 'person_create', 'person_dismiss') else person or None
                return redirect(url_for('role_profiles_home',tab=tab,person=return_person,company=(company or None) if tab=='roles' else None,_anchor=anchor))
            return render_page(db,tab,person,company=company)

    def role_row(db,company_id,assignment):
        # REGISTRY_EFFECTIVE_DATE_001: the role's effective start (first row of an
        # unbroken run of the same role) and the day it was entered.
        first=profiles.role_chain(db,assignment)[0]
        entered=first.recorded_at or first.valid_from
        return {'company_id':company_id,'role_id':assignment.role_id,'area_id':assignment.area_id,
                'effective_from':profiles.local_day(first.valid_from).isoformat(),
                'entered_on':profiles.local_day(entered).isoformat()}

    def render_page(db,tab,person,dialog=None,error=None,company=''):
        roles=list(db.scalars(select(m.RestaurantRole).order_by(m.RestaurantRole.name,m.RestaurantRole.id)))
        areas=list(db.scalars(select(m.OperationalArea).order_by(m.OperationalArea.name,m.OperationalArea.id)))
        companies=list(db.scalars(select(profiles.CompanyContext).order_by(profiles.CompanyContext.name)))
        pairs=defaultdict(list)
        for pair in db.scalars(select(m.OperationalAreaRole)):pairs[pair.restaurant_role_id].append(pair.operational_area_id)
        area_names={area.id:area.name.casefold() for area in areas}
        for ids in pairs.values():ids.sort(key=lambda identity:(area_names.get(identity,''),identity))
        roles.sort(key=lambda role:(not bool(pairs[role.id]),tuple(area_names.get(identity,'') for identity in pairs[role.id]),role.name.casefold(),role.id))
        # REGISTRY_ROLE_AREA_001: the Roles & Areas table shows one company; Edit person
        # needs the area of every role in every active company.
        active_companies=[c for c in companies if c.active]
        by_company={str(c.id):c for c in active_companies}
        selected_company=by_company.get(str(company)) or next(iter(sorted((c for c in active_companies if c.kind=='COMPANY'),key=lambda c:c.id)),None)             or next(iter(active_companies),None)
        company_areas={c.id:profiles.company_role_areas(db,c.id) for c in active_companies}
        role_area_view=company_areas.get(selected_company.id,{}) if selected_company else {}
        role_area_conflicts=profiles.role_area_conflicts(db,selected_company.id) if selected_company and tab=='roles' else []
        grants=defaultdict(dict)
        for grant in db.scalars(select(profiles.RolePermission)):grants[grant.role_id][grant.domain_code]=grant
        # Presentation-only snapshot, scoped to this render. Authorization and
        # all POST operations continue to use the authoritative shared services.
        load_people = tab == 'people'
        accounts = list(db.scalars(select(m.RFOneAccount))) if load_people or person else []
        account_by_id = {a.id:a for a in accounts}
        account_people = {a.id:directory.context_person_id(db,'RFONE_ACCOUNT',a.id) for a in accounts}
        accounts_by_person = defaultdict(list)
        for aid, employee_id in account_people.items():
            if employee_id is not None:accounts_by_person[employee_id].append(aid)
        choices=target_choices(db, account_people, accounts) if load_people else {}
        def membership_condition(kind, identity):
            if kind == 'account':return profiles.CompanyMembership.account_id == identity
            return or_(profiles.CompanyMembership.employee_id == identity,
                       profiles.CompanyMembership.account_id.in_(accounts_by_person[identity]))
        members=[];assignments=[];history=[];effective={};can_assign_target=False
        if person:
            # Reading dismissed historical profiles is allowed. New writes use person_target.
            try:
                kind,identity=person.split(':');identity=int(identity)
            except (ValueError,AttributeError):abort(400)
            model=m.Employee if kind=='employee' else m.RFOneAccount if kind=='account' else None
            target=db.get(model,identity) if model else None
            if target is None:abort(404)
            can_assign_target=directory.employee_is_active(target,[]) if kind=='employee' else target.status=='ACTIVE'
            choices.setdefault(person,(target.display_name or 'Name to complete')+' · history')
            condition=membership_condition(kind, identity)
            memberships=list(db.scalars(select(profiles.CompanyMembership).where(condition).order_by(profiles.CompanyMembership.id)))
            members=[v for v in memberships if v.valid_to is None];history=[v for v in memberships if v.valid_to is not None]
            assignments=list(db.scalars(select(profiles.RoleProfileAssignment).where(profiles.RoleProfileAssignment.membership_id.in_([v.id for v in memberships])).order_by(profiles.RoleProfileAssignment.id)))
            linked=identity if kind=='account' else None
            if kind=='employee':
                linked=db.scalar(select(m.EmployeeContextLink.rfone_account_id).where(m.EmployeeContextLink.employee_id==identity,m.EmployeeContextLink.rfone_account_id.is_not(None)))
                if linked is None:
                    linked=next(iter(accounts_by_person[identity]),None)
            if linked:
                for member in members:effective[member.company_id]=profiles.effective_permissions(db,linked,company_id=member.company_id)
        people_rows=[]
        current_by_employee=defaultdict(list);current_by_account=defaultdict(list)
        roles_by_membership=defaultdict(list)
        if load_people:
            for member in db.scalars(select(profiles.CompanyMembership).where(profiles.CompanyMembership.valid_to.is_(None))):
                if member.employee_id is not None:current_by_employee[member.employee_id].append(member)
                if member.account_id is not None:current_by_account[member.account_id].append(member)
            for assignment in db.scalars(select(profiles.RoleProfileAssignment).where(profiles.RoleProfileAssignment.valid_to.is_(None))):
                roles_by_membership[assignment.membership_id].append(assignment)
            # Keep Employee objects alive in the identity map throughout rendering.
            people_by_id={p.id:p for p in db.scalars(select(m.Employee))}
        for key,label in choices.items() if load_people else []:
            kind,identity=key.split(':');identity=int(identity)
            target=people_by_id.get(identity) if kind=='employee' else account_by_id.get(identity)
            related=accounts_by_person[identity] if kind=='employee' else [identity]
            current=list(current_by_employee[identity]) if kind=='employee' else []
            for aid in related:current.extend(current_by_account[aid])
            current=list({v.id:v for v in current}.values())
            company_map={v.id:v.company_id for v in current}
            # Prefer the person's Registry assignment to a transitional login assignment.
            # Do not render the same company/role twice while legacy rows await normalization.
            canonical_members={v.id for v in current if v.employee_id==identity and kind=='employee'}
            role_rows=sorted((a for v in current for a in roles_by_membership[v.id]),
                             key=lambda a:(a.membership_id not in canonical_members,a.id))
            current_roles=list({(company_map[a.membership_id],a.role_id,a.area_id):a for a in reversed(role_rows)}.values())
            current_roles.sort(key=lambda a:a.id)
            account_ids=related
            access_url=url_for('admin_account_access',account_id=account_ids[0],from_person=key) if len(account_ids)==1 else None
            linked_account=account_by_id[account_ids[0]] if len(account_ids)==1 else None
            account_label=f'{linked_account.username} · {linked_account.status}' if linked_account else 'No unique RF1 account linked'
            people_rows.append({'key':key,'account_label':account_label,'email':target.email if kind=='employee' else target.contact_email,'phone':target.phone if kind=='employee' else target.contact_phone,'access_url':access_url,'training_accounts':related,'name':target.display_name or 'Name to complete','companies':sorted({v.company_id for v in current}),
                'assignments':[role_row(db,company_map[a.membership_id],a) for a in current_roles],
                # PR #50: the role chosen for Clover per company, when the person has more than one there.
                'clover_roles':{str(v.company_id):v.clover_role_id for v in sorted(current,key=lambda v:v.id in canonical_members) if v.clover_role_id}})
        if load_people:
            add_training_contacts(db, people_rows)
            add_registry_status(db, people_rows)
            add_clover_ids(db, people_rows)
            from rfone_data_store import hire_flow as hf
            by_site = {s.restaurant_id:s.company_id for s in hf.sites(db) if s.company_id}
            plans = defaultdict(dict)
            for entry in db.scalars(select(hf.HireFlowEntry).where(hf.HireFlowEntry.status == hf.S_TRAINEE)):
                if entry.employee_id and entry.restaurant_id in by_site:
                    plans[entry.employee_id][by_site[entry.restaurant_id]] = entry.planned_role_id
            corrected = registry_trainee.corrections(db, list(plans))
            for row in people_rows:
                if not row['key'].startswith('employee:'):
                    continue
                eid = int(row['key'].split(':')[1])
                row['training_plans'] = plans.get(eid, {})
                for cid, planned in row['training_plans'].items():
                    if (eid, cid) in corrected and cid in row['companies']:
                        row['assignments'].append(dict(company_id=cid, role_id='TRAINEE', planned_role_id=planned))
                        row['status'] = 'Employee / Trainee' if any(a['role_id'] != 'TRAINEE' for a in row['assignments']) else 'Trainee'
            cards = {int(r['key'].split(':')[1]): r for r in people_rows if r['key'].startswith('employee:')}
            if db.scalar(select(profiles.RegistrySyncJob.id).where(profiles.RegistrySyncJob.result.is_(None)).limit(1)):
                dispatcher.start()
            for card, job in background.latest(db, list(cards)).items():
                cards[card]['sync_result'] = job.result
        dismissed_rows=[]
        dismissal_dates={}
        clover_people = directory.employee_options(db, include_inactive=True) if load_people else []
        if load_people:
            for ev in db.scalars(select(profiles.ProfileEvent).where(profiles.ProfileEvent.action=='PERSON_DISMISSED').order_by(profiles.ProfileEvent.id)):
                dismissal_dates[ev.details.get('employee_id')]=ev.details.get('dismissal_date')
            for option in clover_people:
                target=db.get(m.Employee,option.id)
                if not directory.employee_is_active(target,[]):
                    dismissed_rows.append({'id':target.id,'email':(target.email or '').strip(),'name':target.display_name or 'Name to complete','date':dismissal_dates.get(target.id) or getattr(target,'dismissed_at',None)})
            from rfone_data_store.dismissed_history import history, clover_emails
            contacts = clover_emails(db, [row['id'] for row in dismissed_rows if not row['email']])
            last = history(db, {row['id']: str(row['date'])[:10] if row['date'] else None for row in dismissed_rows})
            for row in dismissed_rows:
                row['clover_email'] = contacts.get(row['id'])
                row['last_roles'] = last[row['id']]
        events=list(db.scalars(select(profiles.ProfileEvent).order_by(profiles.ProfileEvent.id.desc()).limit(25)))
        from registry_clover import pending_identities
        clover_pending = pending_identities(db) if tab == 'people' else []
        clover_review = clover_sync.clover_reviews(db) if tab == 'people' else []
        from training_integration import check_training_authorization
        actor = load_current_account(db)
        is_registry_admin = bool(actor and actor.status == 'ACTIVE' and (actor.is_admin or actor.is_owner))
        trainer = check_training_authorization(db, actor).training_account if is_registry_admin and load_people else None
        duplicate_watch = duplicate_banner(db, actor) if tab == 'people' else None
        return render_template('role_profiles.html',clover_pending=clover_pending,clover_review=clover_review,duplicate_watch=duplicate_watch,
            can_assign_courses=trainer and trainer.role == 'trainer',
            # A Clover identity is linked only to someone still working: dismissed people stay in their own list.
            clover_people=[option for option in clover_people if option.is_active],
            registry_it=os.environ.get('RFONE_UI_LANGUAGE') == 'it',people_rows=people_rows,dismissed_rows=dismissed_rows,tab=tab,person=person,roles=roles,areas=areas,companies=companies,
            pairs=dict(pairs),selected_company=selected_company,role_area_view=role_area_view,role_area_conflicts=role_area_conflicts,
            grants=dict(grants),domains=domains,choices=choices,members=members,assignments=assignments,
            history=history,effective=effective,events=events,dialog=dialog,error=error,can_assign_target=can_assign_target,
            area_by_id={a.id:a for a in areas},role_by_id={r.id:r for r in roles},company_by_id={c.id:c for c in companies},
            domain_names={d.code:d.display_name for d in domains},
            company_role_area={c:{r:v['area_id'] for r,v in view.items()} for c,view in company_areas.items()},
            member_company={member.id:member.company_id for member in members},
            role_payload=[{'id':r.id,'name':r.name,'active':r.active is not False,'areas':pairs[r.id],
                'permissions':{code:{'mode':'all' if p.scope=='ALL' else 'selected','role':p.role_code or '', 'items':p.items} for code,p in grants[r.id].items()}} for r in roles],
            area_payload=[{'id':a.id,'name':a.name,'active':a.active is not False} for a in areas])
