"""Privileged Registry actions for an existing employee card."""
from flask import abort, current_app, flash, make_response, redirect, render_template, request, url_for
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from rfone_data_store import employee_banking, employee_directory as directory, models as m
from rfone_data_store.training import continuous, service
import training_integration as integration
from training_account_routes import invite
from training_card_checks import check_training_recipient


def card_training_destination(db, actor, employee_id):
    from rfone_data_store import hire_flow
    trainer = integration.check_training_authorization(db, actor).training_account
    if not trainer or trainer.role != 'trainer':
        raise ValueError('Trainer access is required. Ask an administrator to review your Training permissions.')
    employee = db.get(m.Employee, employee_id)
    if not employee or employee.active is False:
        raise ValueError('Choose an active Registry employee first.')
    account, student = continuous.linked_identities(db, employee_id)
    if student:
        if account and account.status != 'ACTIVE':
            raise ValueError('The linked RF-One login is inactive. Ask an administrator to review it.')
        raise ValueError('Already linked to Training. Use Assign Courses for this person.')
    if account and hire_flow.placeholder_login(db, employee_id) is None:
        raise ValueError('This person already has an RF-One login. Review the login or use Assign Courses.')
    check_training_recipient(db, employee, account, student)
    return '/training/manage/students?from_card=' + str(employee_id)


def register(app, factory, require_admin, load, csrf):
    def authorized_employee(db, employee_id):
        actor = load(db)
        if not actor or actor.status != 'ACTIVE' or not (actor.is_admin or actor.is_owner):
            abort(403)
        own = directory.context_person_id(db, 'RFONE_ACCOUNT', actor.id)
        if own and not actor.is_owner and db.get(m.Employee, own).active is False:
            abort(403)
        employee = db.scalar(select(m.Employee).where(m.Employee.id == employee_id).with_for_update())
        if not employee or directory.resolve_employee_id(db, employee_id) != employee_id:
            abort(404)
        return actor, employee

    import payroll_invitation
    payroll_invitation.register(app,factory,require_admin,authorized_employee,csrf)

    import payroll_access
    payroll_access.register(app,factory,require_admin,authorized_employee,csrf)

    def require_trainer(db, actor):
        trainer = integration.check_training_authorization(db, actor).training_account
        if not trainer or trainer.role != 'trainer':
            abort(403)
        return trainer

    def course_ids():
        values = request.form.getlist('course')
        if any(not value.isdecimal() or len(value) > 10 or not 0 < int(value) <= 2147483647
               for value in values):
            abort(400)
        return set(map(int, values))

    @app.route('/admin/roles/employees/<int:employee_id>/courses', methods=['GET', 'POST'])
    @require_admin
    def registry_courses(employee_id):
        if request.method == 'POST':
            csrf()
        with factory() as db:
            actor, employee = authorized_employee(db, employee_id)
            trainer = require_trainer(db, actor)
            try:
                account, student = continuous.linked_identities(db, employee.id)
                check_training_recipient(db, employee, account, student)
                if request.method == 'GET' and request.headers.get('Accept') == 'application/json':
                    if employee.active is False:
                        raise ValueError('Choose an active Registry employee first.')
                    if account and account.status == 'INACTIVE' and student:
                        raise ValueError('The linked RF-One login is inactive. Ask an administrator to review it.')
                    if not ((account and account.email) or employee.email):
                        raise ValueError('Add an email address to this card and save it before assigning courses.')
                    return {'next': url_for('registry_courses', employee_id=employee_id)}
                if request.method != 'POST' or request.form.get('action') == 'resend':
                    courses = {a.pill_id: a.pill.title for a in service.student_assignments(db, student.id)} if student else {}
                    last = db.scalar(select(m.EmployeeDirectoryEvent).where(
                        m.EmployeeDirectoryEvent.employee_id == employee_id,
                        m.EmployeeDirectoryEvent.action == 'COURSES_ASSIGNED'
                    ).order_by(m.EmployeeDirectoryEvent.id.desc()).limit(1)) if courses else None
                    selected = last.details.get('course_ids', []) if last else []
                    can_resend = bool(selected and last.details.get('training_account_id') == student.id
                        and set(selected) <= courses.keys() and account and account.email
                        and account.status == 'ACTIVE'
                        and integration.check_training_authorization(db, account).training_account)
                    if request.method != 'POST':
                        return render_template('registry_employee_action.html', employee=employee,
                            courses=service.list_all_pills(db), assigned=courses, can_resend=can_resend,
                            email=(account and account.email) or employee.email)
                    if not can_resend:
                        raise ValueError('No Registry invitation available to resend.')
                    initial = None
                    titles = [courses[key] for key in selected]
                else:
                    account, student, initial = integration.employee_student(db, employee, actor, account, student)
                    added = continuous.assign(db, student, trainer.id, course_ids())
                    titles = added.values()
                    directory._event(db, 'COURSES_ASSIGNED', employee_id=employee.id, account_id=actor.id,
                                     details={'training_account_id': student.id, 'count': len(titles), 'course_ids': list(added)})
                instructions = 'Open Training to start your assigned courses:\n' + '\n'.join(titles) + '\n\n'
                db.commit()
            except (ValueError, SQLAlchemyError) as exc:
                db.rollback()
                message = str(exc) if isinstance(exc, ValueError) else 'Could not save courses. Review the card and retry.'
                if request.headers.get('Accept') == 'application/json':
                    return {'error': message, 'archived': isinstance(exc, continuous.ArchivedStudent)}, 422
                flash(message, 'error')
                return redirect(url_for('role_profiles_home', tab='people', person=f'employee:{employee_id}'))
            try:
                sent = invite(db, account, initial_password=initial, instructions=instructions)
            except Exception:
                db.rollback()
                current_app.logger.error('Training delivery failed for employee %s', employee_id)
                sent = False
            message = ('Courses saved. Instructions sent.' if sent else
                       'Courses saved. Email not delivered. Use Resend instructions. For activation, wait at least one minute before retrying.')
            flash(message, 'info' if sent else 'error')
            return redirect(url_for('registry_courses', employee_id=employee_id))


    @app.route('/admin/roles/employees/<int:employee_id>/banking', methods=['GET', 'POST'])
    @require_admin
    def registry_banking(employee_id):
        import registry_payroll
        if request.content_length and request.content_length>3500000: abort(413)
        if request.method == 'POST':
            csrf()
        with factory() as db:
            actor, employee = authorized_employee(db, employee_id)
            if employee.active is False:
                abort(404)
            back = url_for('role_profiles_home', tab='people', person=f'employee:{employee_id}')

            def page(summary=None, *, error=None, status=200):
                response = make_response(render_template('registry_employee_banking.html',
                    employee=employee, payroll=payroll_access.masked(db,employee.id) if summary is not None else {}, access=payroll_access.panel(db,actor,employee.id) if summary is not None else {}, banking=summary, payroll_stage=payroll_invitation.STAGE, error=error, back=back), status)
                response.headers['Cache-Control'] = 'no-store'
                response.headers['Referrer-Policy'] = 'no-referrer'
                return response

            if request.method == 'GET':
                try:
                    return page(employee_banking.summary(db, employee.id))
                except (employee_banking.BankingUnavailable, SQLAlchemyError):
                    db.rollback()
                    return page(error='Banking information is unavailable. Contact the administrator.', status=503)
            try:
                action = request.form.get('action', 'save')
                if action not in ('save', 'clear'):
                    raise ValueError('Unknown banking information action.')
                if action == 'clear' and request.form.get('confirm_clear') != 'yes':
                    raise ValueError('Confirm explicitly that banking information should be removed.')
                employee_banking.save(db, employee.id, actor.id,
                    zelle_registration=request.form.get('zelle_registration', ''),
                    routing_number=request.form.get('routing_number', ''),
                    account_number=request.form.get('account_number', ''),
                    account_type=request.form.get('account_type', ''), clear=action == 'clear')
                if action == 'save':
                    registry_payroll.save(db,employee.id,actor.id,request.form,request.files)
                db.commit()
            except ValueError as exc:
                db.rollback()
                try:
                    return page(employee_banking.summary(db, employee.id), error=str(exc), status=422)
                except (employee_banking.BankingUnavailable, SQLAlchemyError):
                    db.rollback()
                    return page(error='Banking information is unavailable. Contact the administrator.', status=503)
            except (employee_banking.BankingUnavailable, SQLAlchemyError):
                db.rollback()
                # Do not include exceptions or request parameters in logs or UI.
                return page(error='Banking information could not be saved. Contact the administrator.', status=503)
            flash('Payroll information saved.' if action == 'save' else 'Banking information removed.', 'info')
            response = redirect(url_for('registry_banking', employee_id=employee_id))
            response.headers['Cache-Control'] = 'no-store'
            return response
