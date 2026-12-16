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

    @app.route('/admin/roles/employees/<int:employee_id>/courses', methods=['GET', 'POST'])
    @require_admin
    def registry_courses(employee_id):
        if request.method == 'POST':
            csrf()
        with factory() as db:
            actor, employee = authorized_employee(db, employee_id)
            trainer = integration.check_training_authorization(db, actor).training_account
            if not trainer or trainer.role != 'trainer':
                abort(403)
            try:
                account, student = continuous.linked_identities(db, employee.id)
                if request.method == 'GET':
                    assigned = {a.pill_id for a in service.student_assignments(db, student.id)} if student else set()
                    return render_template('registry_employee_action.html', employee=employee,
                        courses=service.list_all_pills(db), assigned=assigned,
                        email=(account and account.email) or employee.email)
                initial = None
                if request.form.get('action') == 'resend':
                    if not (student and account and account.email and account.status == 'ACTIVE'
                            and service.student_assignments(db, student.id)
                            and integration.check_training_authorization(db, account).training_account):
                        raise ValueError('No active student with assigned courses.')
                    instructions = 'Open Training to continue your assigned courses.\n\n'
                else:
                    raw = request.form.getlist('course')
                    if not raw or any(not key.isdecimal() or len(key) > 10 for key in raw):
                        raise ValueError('Choose one or more available courses.')
                    selected = {int(value) for value in raw}
                    account, student, initial = integration.employee_student(db, employee, actor, account, student)
                    titles = continuous.assign(db, student, trainer.id, selected)
                    directory._event(db, 'COURSES_ASSIGNED', employee_id=employee.id, account_id=actor.id,
                                     details={'training_account_id': student.id, 'count': len(titles)})
                    instructions = 'Open Training to start your assigned courses:\n' + '\n'.join(titles) + '\n\n'
                db.commit()
            except (ValueError, SQLAlchemyError) as exc:
                db.rollback()
                flash(str(exc) if isinstance(exc, ValueError) else 'Could not save courses. Review the card and retry.', 'error')
                return redirect(url_for('role_profiles_home', tab='people', person=f'employee:{employee_id}'))
            try:
                sent = invite(db, account, initial_password=initial, instructions=instructions)
            except Exception:
                db.rollback()
                current_app.logger.error('Training delivery failed for employee %s', employee_id)
                sent = False
            flash('Courses saved. Instructions sent.' if sent else
                  'Courses saved. Email not delivered. Use Resend instructions.', 'info' if sent else 'error')
            return redirect(url_for('registry_courses', employee_id=employee_id))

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
