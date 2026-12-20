"""Local Training workspace; installed only by training_local.py."""
import secrets
from functools import wraps
from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash
from rfone_data_store import models as m, rfone_account_service as accounts
from rfone_data_store.training import service, workspace as ws
from rfone_data_store.training import courses
import training_integration as integration
from rfone_data_store import student_registry as registry
from training_account_routes import invite, pending_link_activation


def open_entries(db):
    """People sent to Training from Selection whose Training account does not exist yet, or whose steps
    are not complete (HIRE_FLOW_001): shown above the students so nobody is lost before activation."""
    from rfone_data_store import hire_flow as hf
    from training_hire_confirm import entry_summary
    rows=[]
    for entry in db.scalars(select(hf.HireFlowEntry).order_by(hf.HireFlowEntry.id.desc())):
        done=entry.status==hf.S_EMPLOYEE and entry.clover_hire_state==hf.DONE
        if not done:rows.append(dict(entry_summary(db,entry),name=entry.name))
    return rows


class CardChoiceRequired(ValueError):
    """The new student may already have a Registry card: the trainer must choose it or say this is a new person."""
    def __init__(self,cards):
        super().__init__('This person may already be in Registry. Choose their Registry card, or confirm they are a new person.')
        self.cards=cards


def card_matches(db,name,email,phone):
    """Registry cards with the same name, email or phone that have no RF-One login yet: a Training account
    created for one of them must join that card, never start a second person (Brooke, 4 Dec 2026)."""
    from rfone_data_store import hire_flow as hf
    out=[]
    for card in hf.card_candidates(db,name=name,email=email,phone=phone):
        if db.scalar(select(m.EmployeeContextLink.id).where(m.EmployeeContextLink.employee_id==card['id'],
                                                           m.EmployeeContextLink.rfone_account_id.is_not(None))) \
                and hf.placeholder_login(db,card['id']) is None:
            continue
        clover=', '.join(f"{c['location']} {c['employee_id']}" for c in card['clover'])
        sites=', '.join(x['company'] for x in card['memberships'])
        detail=' · '.join(v for v in (sites,('Clover: '+clover) if clover else '') if v)
        out.append(dict(key=f"card:{card['id']}",name=card['name'],detail=detail,reasons=card['reasons']))
    return out


def card_draft(db,card_id):
    """Prefill for New student from a Registry card (Registry > Send to Training)."""
    from rfone_data_store import hire_flow as hf, employee_directory as directory
    card=db.get(m.Employee,directory.resolve_employee_id(db,card_id))
    if card is None:
        return None,[]
    first,_,last=(card.display_name or '').strip().partition(' ')
    draft=dict(first_name=first,last_name=last,email=card.email or '',phone=card.phone or '',card=f'card:{card.id}')
    cards=[c for c in card_matches(db,card.display_name or '',card.email or '',card.phone or '') if c['key']==f'card:{card.id}']
    return draft,cards


def install(app, *, SessionFactory, auth):
    from training_account_routes import install as install_account_routes
    install_account_routes(app, SessionFactory=SessionFactory, auth=auth)

    def trainer(view):
        @wraps(view)
        def wrapped(*args,**kwargs):
            with SessionFactory() as db:
                account=auth.load_current_account(db)
                if account is None:
                    return redirect(url_for('tw_login'))
                result=integration.check_training_authorization(db,account)
                if result.training_account is None or result.training_account.role!='trainer':
                    abort(403)
            return view(*args,**kwargs)
        return wrapped

    def trainer_id(db):
        result=integration.check_training_authorization(db,auth.load_current_account(db))
        if not result.training_account or result.training_account.role!='trainer': abort(403)
        return result.training_account.id

    from training_course_routes import register
    register(app,SessionFactory=SessionFactory,auth=auth,trainer=trainer)
    from training_enrollment_routes import install as install_enrollment
    install_enrollment(app,SessionFactory=SessionFactory,auth=auth,trainer=trainer)
    from training_auto_invite import install as install_auto_invite
    install_auto_invite(app,SessionFactory=SessionFactory)
    from training_server_course import install as install_server_course
    install_server_course(app,SessionFactory=SessionFactory,auth=auth)
    from training_hire_confirm import install as install_hire_confirm, hire_rows
    install_hire_confirm(app,SessionFactory=SessionFactory,auth=auth,trainer=trainer)
    from training_hire_flow_routes import install as install_hire_flow, install_student_hire_record
    import training_hire_flow_routes as hire_routes
    install_hire_flow(app,SessionFactory=SessionFactory,auth=auth,trainer=trainer)
    install_student_hire_record(app,SessionFactory=SessionFactory,auth=auth,trainer=trainer)

    def render(page,**context):
        return render_template('training_workspace/'+page+'.html',active_tab=page,
            help_section='training_'+page,**context)

    @app.before_request
    def first_access_gate():
        if request.endpoint in ('tw_login','tw_password','tw_logout','tw_account','tw_activation_link','tw_activation','tw_enrollment_link','tw_enrollment_activation','static','shared_brand_logo'):
            return None
        with SessionFactory() as db:
            account=auth.load_current_account(db)
            if account:
                link=integration.get_link_for_rfone_account(db,account.id)
                p=db.get(ws.TrainingStudentProfile,link.training_account_id) if link else None
                if p and p.archived_at and request.path.startswith(('/training','/visual-menu')):
                    auth.log_out()
                    return redirect(url_for('tw_login'))
                if p and p.must_change_password and pending_link_activation(db,account):
                    # Initial credentials alone never open MyRF or a module.
                    auth.log_out()
                    flash(ACTIVATE_FIRST,'error')
                    return redirect(url_for('tw_login'))
                if p and p.must_change_password:
                    return redirect(url_for('tw_password'))

    @app.route('/training/manage/students',methods=['GET','POST'])
    @trainer
    def tw_students():
        error=None; status=200; matches=[]; card_options=[]; draft=None
        session.setdefault('tw_submission',secrets.token_urlsafe(32))
        if request.method=='POST':
            auth.require_csrf()
            with SessionFactory() as db:
                try:
                    action=request.form.get('action')
                    if action=='invite':
                        account=ws.linked_account(db,int(request.form['id']))
                        training=db.get(m.TrainingAccount,int(request.form['id']))
                        if not account or not training or training.role!='student':raise ValueError('Student unavailable.')
                        sent=invite(db,account)
                        flash('Invitation sent.' if sent else 'Invitation not delivered. The account is saved; try Resend invitation.','info' if sent else 'error')
                    elif action in ('archive','restore'):
                        ws.archive_student(db,int(request.form['id']),action=='archive')
                    elif action=='save':
                        password=request.form.get('password','')
                        if password!=request.form.get('password_confirm',''):
                            raise ValueError('The passwords do not match.')
                        key=request.form.get('id','')
                        if not key:
                            if len(request.form.get('phone','').strip())>80:raise ValueError('Phone troppo lungo (massimo 80 caratteri).')
                            first,last=request.form.get('first_name','').strip(),request.form.get('last_name','').strip()
                            if not first or not last:raise ValueError('Enter first name and surname.')
                            current=auth.load_current_account(db)
                            card_choice=request.form.get('card','')
                            origin = request.args.get('from_card')
                            if origin and card_choice != f'card:{origin}':
                                raise ValueError('Keep the original Registry card or cancel and review the person.')
                            chosen=int(card_choice.split(':',1)[1]) if card_choice.startswith('card:') else None
                            if chosen is not None and not 0 < chosen <= 2147483647:
                                raise ValueError('Invalid Registry card.')
                            if chosen is not None:
                                if not hire_routes.may_choose_identity(db,current):
                                    raise ValueError('Ask an administrator to link a Registry card.')
                                card=db.get(m.Employee,chosen,with_for_update=True,populate_existing=True)
                                if card is None or card.active is False:
                                    raise ValueError('Registry card unavailable.')
                                # Re-evaluate eligibility after locking the card and any existing login.
                                list(db.scalars(select(m.RFOneAccount).join(m.EmployeeContextLink,
                                    m.EmployeeContextLink.rfone_account_id==m.RFOneAccount.id).where(
                                    m.EmployeeContextLink.employee_id==chosen).with_for_update()
                                    .execution_options(populate_existing=True)))
                            cards=card_matches(db,f'{first} {last}',request.form.get('email',''),request.form.get('phone',''))
                            if chosen is not None and card_choice not in {c['key'] for c in cards}:
                                raise ValueError('Registry card no longer available. Review the match again.')
                            if cards and not hire_routes.may_choose_identity(db,current):
                                raise ValueError('This person may already be in Registry ('+', '.join(c['name'] for c in cards)+
                                                 '). Ask an administrator to add them, so they are not created twice.')
                            if cards and card_choice not in {c['key'] for c in cards}|{'new'}:
                                raise CardChoiceRequired(cards)
                            if chosen is not None:
                                from training_card_checks import check_training_recipient
                                from rfone_data_store.training import continuous
                                existing, learner = continuous.linked_identities(db, chosen)
                                if learner:
                                    raise ValueError('Already linked to Training. Use Assign Courses.')
                                check_training_recipient(db, card, existing, learner, extra=(
                                    f'{first} {last}', request.form.get('email'), request.form.get('phone')))
                            username=integration.generate_username(db,first,last)
                            initial=integration.generate_initial_password()
                            from rfone_data_store import hire_flow as hf
                            rf_account,account=integration.create_student_via_rf_one(db,
                                placeholder=hf.placeholder_login(db,chosen) if chosen else None,
                                username=username,display_name=f'{first} {last}',
                                password=initial,email=request.form.get('email',''),confirmation=request.form.get('confirmation'))
                            # The generated username was free, so equality means a new login.
                            # A confirmed existing login keeps its username and credentials.
                            created=rf_account.username==username.lower()
                            key=account.id
                            if chosen:
                                hf.link_account_to_card(db,account_id=rf_account.id,employee_id=chosen,actor_id=current.id)
                            p=ws.profile(db,key)
                            p.phone=request.form.get('phone','').strip()
                            db.commit()
                            sent=invite(db,rf_account,initial_password=initial if created else None,
                                display_username=username if created else None)
                            reissued=not created and pending_link_activation(db,rf_account)
                            assigned=(f'Assigned username: {username}. ' if created else
                                      f'Previously registered student awaiting activation ({rf_account.username}): new initial password and link issued. ' if reissued else
                                      f'Existing account linked: username {rf_account.username}, credentials unchanged. ')
                            flash(assigned+('Invitation sent.' if sent else 'Invitation not delivered. The account is saved; try Resend invitation.'),'info' if sent else 'error')
                            action='created'  # the creation message above is the only one
                        else:
                            ws.save_student(db,int(key),name=request.form.get('name',''),username=request.form.get('username',''),
                            email=request.form.get('email',''),phone=request.form.get('phone',''),password=password)
                    else:
                        abort(400)
                    db.commit()
                except (ValueError,IntegrityError) as exc:
                    db.rollback();error=localized_error(exc);status=400
                    if isinstance(exc,registry.ConfirmationRequired):matches=exc.candidates
                    if isinstance(exc,CardChoiceRequired):
                        card_options=exc.cards
                        # Show the Selection/login matches in the same step, so one save settles both.
                        own={f"account:{login.id}" for c in exc.cards if (login:=__import__('rfone_data_store.hire_flow',fromlist=['x']).placeholder_login(db,int(c['key'].split(':',1)[1])))}
                        matches=registry.candidates(db,f"{request.form.get('first_name','').strip()} {request.form.get('last_name','').strip()}",
                                                    request.form.get('email',''),'')
                        matches=[r for r in matches if r['key'] not in own]
                    elif request.form.get('card'):
                        card_options=card_matches(db,f"{request.form.get('first_name','').strip()} {request.form.get('last_name','').strip()}",
                                                  request.form.get('email',''),request.form.get('phone',''))
                else:
                    if action not in ('created','invite'):flash('Student archived. History is preserved.' if action=='archive' else
                          'Student restored.' if action=='restore' else 'Student details saved.','info')
                    return redirect(url_for('tw_students',archived=request.args.get('archived'),q=request.args.get('q','')))
        with SessionFactory() as db:
            q=request.args.get('q','').strip().lower();archived=request.args.get('archived')=='1'
            rows=[r for r in ws.roster(db) if r['archived']==archived
                  and (not q or q in (r['name']+' '+r['username']+' '+(r['email'] or '')).lower())]
            current=auth.load_current_account(db)
            if request.method=='GET' and request.args.get('from_card','').isdigit():
                draft,card_options=card_draft(db,int(request.args['from_card']))
                if draft and not card_options and db.get(m.Employee,int(draft['card'].split(':',1)[1])).active is False:
                    flash('This person is dismissed in Registry. Bring the card back before sending them to Training.','error');draft=None
                elif draft and not card_options:
                    flash('This Registry card already has an RF-One login. Find the person in the list below.','info');draft=None
            elif error and request.form.get('action')=='save':
                draft=request.form
            return render('students',students=rows,archived=archived,q=request.args.get('q',''),error=error,
                          hires=hire_rows(db,app.secret_key,current,rows),is_owner=bool(current and current.is_owner),release_reasons=__import__('rfone_data_store.hire_flow',fromlist=['x']).RELEASE_REASONS,
                          entries=open_entries(db),may_link_card=hire_routes.may_choose_identity(db,current),
                          draft=draft,card_options=card_options,
                          matches=matches,pills=service.list_all_pills(db),submission=session['tw_submission']),status

    @app.route('/training/manage/content')
    @trainer
    def tw_content():
        with SessionFactory() as db:
            q=request.args.get('q','').strip().lower()
            rows=[row for row in courses.catalog(db) if q in (row['title']+' '+row['objective']).lower()]
            return render('content',course_rows=rows,q=request.args.get('q',''),error=None,course_draft=None)

    @app.get('/training/manage')
    @trainer
    def tw_assignments():
        return redirect(url_for('tw_students'))

    @app.post('/training/manage/students/<int:student_id>/assign')
    @trainer
    def tw_assign_student(student_id):
        auth.require_csrf()
        expected=session.get('tw_submission','')
        submitted=request.form.get('submission','')
        if not expected or not submitted or not secrets.compare_digest(expected,submitted):
            return jsonify(error='This assignment was already confirmed. Reopen the student list.'),400
        with SessionFactory() as db:
            try:
                count=ws.assign(db,trainer_id=trainer_id(db),recipients=[f'student:{student_id}'],
                    pill_ids=[int(value) for value in request.form.getlist('pills')],
                    purpose='Training content assignment',token=submitted)
                db.commit()
            except (ValueError,IntegrityError) as exc:
                db.rollback()
                message=localized_error(exc)
                if str(exc).startswith('invalid literal'):message='Invalid selected content.'
                return jsonify(error=message),400
        session.pop('tw_submission',None)
        flash(f'Assignment completed: {count} content items assigned to the student.','info')
        if request.accept_mimetypes.best=='application/json':return jsonify(saved=True)
        return redirect(url_for('tw_students',q=request.form.get('return_q') or None))

    @app.route('/training/access',methods=['GET','POST'])
    def tw_login():
        error=None
        if request.method=='POST':
            auth.require_csrf()
            with SessionFactory() as db:
                result=accounts.verify_login(db,username=request.form.get('username',''),password=request.form.get('password',''))
                db.commit()
                account=result.account
                if account and pending_link_activation(db,account):
                    return render('login',error=ACTIVATE_FIRST),400
                if account:
                    authorization=integration.check_training_authorization(db,account)
                    if authorization.training_account:
                        auth.log_in(account.id,account.session_version)
                        session['tw_student_session']=authorization.training_account.role=='student'
                        if authorization.training_account.role == 'trainer' and request.args.get('personal') == '1':
                            return redirect(url_for('training.home', personal=1))
                        return redirect(url_for('tw_password' if authorization.training_account.role=='student' else 'tw_students'))
                error='Invalid username or password, or Training access is unavailable.'
        return render('login',error=error),400 if error else 200

    @app.route('/training/first-access',methods=['GET','POST'])
    def tw_password():
        error=None
        with SessionFactory() as db:
            account=auth.load_current_account(db)
            if not account:return redirect(url_for('tw_login'))
            link=integration.get_link_for_rfone_account(db,account.id)
            p=db.get(ws.TrainingStudentProfile,link.training_account_id) if link else None
            if not p or not p.must_change_password:return redirect(url_for('training.home'))
            if request.method=='POST':
                auth.require_csrf()
                password=request.form.get('password','')
                if len(password)<8:error='The new password must contain at least 8 characters.'
                elif password!=request.form.get('password_confirm',''):error='The passwords do not match.'
                elif check_password_hash(account.password_hash,password):error='Choose a password different from the initial one.'
                if not error:
                    try:
                        ws.save_student(db,p.training_account_id,name=account.display_name,
                            username=request.form.get('username',account.username),email=account.email or '',
                            phone=p.phone,password=password)
                    except (ValueError,IntegrityError) as exc:
                        db.rollback();error=localized_error(exc)
                    else:
                        p.must_change_password=False
                        db.commit();auth.log_in(account.id,account.session_version)
                        session['tw_student_session']=True
                        return redirect(url_for('training.home'))
            username=account.username
        return render('password',error=error,username=username),400 if error else 200

    @app.post('/training/access/logout')
    def tw_logout():
        auth.require_csrf();auth.log_out()
        session['tw_student_session']=True
        return redirect(url_for('tw_login'))


ACTIVATE_FIRST=('Account not activated: open the personal link sent by email and enter your username and initial password. If the link expired, ask your trainer to resend the invitation.')


def localized_error(exc):
    message=str(exc)
    if isinstance(exc,IntegrityError):return 'This record already exists or was updated. Reload and try again.'
    if 'email address is already' in message:return 'This email address is already in use.'
    if 'already' in message and ('sername' in message or 'sername' in message.lower()):return 'This username is already in use.'
    if message.startswith(('A valid email','email is required')):return 'Enter a valid email address.'
    if message.startswith(('username','display_name','password')):return 'Enter a name, username and password.'
    return message
