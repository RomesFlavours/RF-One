"""Registry card commands. Keep deletion review and course assignment separate from hiring."""
from flask import abort, current_app, flash, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from rfone_data_store import employee_directory as directory, employee_removal, models as m
from rfone_data_store.training import continuous, service
import training_integration as integration
from training_account_routes import invite


def register(app, factory, require_admin, load, csrf):
    def authorized_actor(db):
        actor = load(db)
        if not actor or actor.status != 'ACTIVE' or not (actor.is_admin or actor.is_owner):
            abort(403)
        own = directory.context_person_id(db, 'RFONE_ACCOUNT', actor.id)
        if own and not actor.is_owner and db.get(m.Employee, own).active is False:
            abort(403)
        return actor

    def authorized_employee(db, employee_id):
        actor = authorized_actor(db)
        employee = db.scalar(select(m.Employee).where(m.Employee.id == employee_id).with_for_update())
        if not employee or directory.resolve_employee_id(db, employee_id) != employee_id:
            abort(404)
        return actor, employee

    def require_trainer(db, actor):
        trainer = integration.check_training_authorization(db, actor).training_account
        if not trainer or trainer.role != 'trainer':
            abort(403)
        return trainer

    def ids(field):
        values = request.form.getlist(field)
        if any(not value.isdecimal() or len(value) > 10 or not 0 < int(value) <= 2147483647
               for value in values):
            abort(400)
        return list(dict.fromkeys(map(int, values)))

    def process(employee_id, selected, resend):
        # A failure for one employee cannot undo another employee's enrollment.
        with factory() as db:
            actor, employee = authorized_employee(db, employee_id)
            trainer = require_trainer(db, actor)
            result = dict(id=employee_id, name=employee.display_name, retry=False)
            try:
                account, student = continuous.linked_identities(db, employee.id)
                initial = None
                if resend:
                    if not (student and account and account.email and account.status == 'ACTIVE'
                            and integration.check_training_authorization(db, account).training_account):
                        raise ValueError('No active student with assigned courses.')
                    courses = {a.pill_id: a.pill.title for a in service.student_assignments(db, student.id)}
                    if not selected:
                        last = db.scalar(select(m.EmployeeDirectoryEvent).where(
                            m.EmployeeDirectoryEvent.employee_id == employee_id,
                            m.EmployeeDirectoryEvent.action == 'COURSES_ASSIGNED'
                        ).order_by(m.EmployeeDirectoryEvent.id.desc()).limit(1))
                        selected = last.details.get('course_ids', []) if last else []
                    if not selected or not set(selected) <= courses.keys():
                        raise ValueError('Review assigned courses before resending.')
                    titles = [courses[key] for key in selected]
                else:
                    account, student, initial = integration.employee_student(db, employee, actor, account, student)
                    added = continuous.assign(db, student, trainer.id, set(selected))
                    selected, titles = list(added), list(added.values())
                    directory._event(db, 'COURSES_ASSIGNED', employee_id=employee.id, account_id=actor.id,
                                     details={'training_account_id': student.id, 'count': len(titles), 'course_ids': selected})
                instructions = 'Open Training to start your assigned courses:\n' + '\n'.join(titles) + '\n\n'
                db.commit()
            except (ValueError, SQLAlchemyError) as exc:
                db.rollback()
                message = str(exc) if isinstance(exc, ValueError) else 'Could not save courses. Review the card and retry.'
                return dict(result, message=message, saved=False)
            try:
                sent = invite(db, account, initial_password=initial, instructions=instructions)
            except Exception:
                db.rollback()
                current_app.logger.error('Training delivery failed for employee %s', employee_id)
                sent = False
            message = ('Courses saved. Instructions sent.' if sent else
                       'Courses saved. Email not delivered. Use Resend instructions. For activation, wait at least one minute before retrying.')
            return dict(result, message=message, saved=True, retry=not sent, courses=selected)

    @app.route('/admin/roles/employees/<int:employee_id>/courses', methods=['GET', 'POST'])
    @require_admin
    def registry_courses(employee_id):
        if request.method == 'POST':
            csrf()
            resend = request.form.get('action') == 'resend'
            result = process(employee_id, [] if resend else ids('course'), resend)
            flash(result['message'], 'info' if result['saved'] and not result['retry'] else 'error')
            if result['saved']:
                return redirect(url_for('registry_courses', employee_id=employee_id))
        else:
            with factory() as db:
                actor, employee = authorized_employee(db, employee_id)
                require_trainer(db, actor)
                try:
                    account, student = continuous.linked_identities(db, employee.id)
                    assigned = {a.pill_id for a in service.student_assignments(db, student.id)} if student else set()
                    return render_template('registry_employee_action.html', employee=employee,
                        courses=service.list_all_pills(db), assigned=assigned,
                        email=(account and account.email) or employee.email)
                except ValueError as exc:
                    flash(str(exc), 'error')
        return redirect(url_for('role_profiles_home', tab='people', person=f'employee:{employee_id}'))

    @app.post('/admin/roles/employees/courses')
    @require_admin
    def registry_group_courses():
        from werkzeug.exceptions import NotFound
        csrf()
        employees, selected = ids('employee'), ids('course')
        action = request.form.get('action')
        with factory() as db:
            require_trainer(db, authorized_actor(db))
            if not employees:
                flash('Select at least one employee.', 'error')
                return redirect(url_for('role_profiles_home', tab='people'))
            if not selected or action not in ('assign', 'resend'):
                names = dict(db.execute(select(m.Employee.id, m.Employee.display_name)
                                        .where(m.Employee.id.in_(employees))).all())
                return render_template('registry_group_courses.html', employees=employees, names=names,
                                       courses=service.list_all_pills(db), missing=action == 'assign')
        results = []
        for eid in employees:
            try:
                results.append(process(eid, selected, action == 'resend'))
            except NotFound:
                results.append(dict(id=eid, name='Unavailable', message='Employee no longer available.'))
            except SQLAlchemyError:
                current_app.logger.exception('Registry course operation failed for employee %s', eid)
                results.append(dict(id=eid, name='Unavailable', message='Database error. Review this employee.'))
        if action == 'resend' and len(results) == 1 and request.accept_mimetypes.best == 'application/json':
            return results[0]
        return render_template('registry_group_courses.html', results=results)

    @app.route('/admin/roles/employees/<int:employee_id>/delete', methods=['GET', 'POST'])
    @require_admin
    def registry_delete(employee_id):
        if request.method == 'POST':
            csrf()
        with factory() as db:
            actor, employee = authorized_employee(db, employee_id)
            signer = URLSafeTimedSerializer(current_app.secret_key, salt=f'registry-delete-{actor.id}-{employee.id}')
            try:
                if request.method == 'GET':
                    summary, blocked, _, _ = employee_removal.review(db, employee)
                    return render_template('registry_employee_action.html', employee=employee,
                        summary=summary, blocked=blocked, token=None if blocked else signer.dumps(summary))
                if request.form.get('confirm') != 'delete':
                    abort(400)
                confirmed = signer.loads(request.form.get('review', ''), max_age=600)
                employee_removal.remove(db, employee, actor, confirmed)
                db.commit()
            except BadData:
                abort(400)
            except (ValueError, SQLAlchemyError) as exc:
                db.rollback()
                flash(str(exc) if isinstance(exc, ValueError) else 'Deletion blocked. Database check failed.', 'error')
                return redirect(url_for('role_profiles_home', tab='people'))
            flash('Employee deleted. The audit record was kept.', 'info')
            return redirect(url_for('role_profiles_home', tab='people'))
