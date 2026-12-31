"""Payroll disclosure is separate from Registry administration."""
import base64
from flask import abort, make_response, redirect, render_template, request, url_for
from sqlalchemy import select, text
from rfone_data_store import employee_banking as bank, models as m, employee_directory as directory
from payroll_invitation import payroll, STAGE

DDL = """CREATE TABLE IF NOT EXISTS payroll_view_grant (
 employee_id BIGINT NOT NULL, account_id BIGINT NOT NULL,
 granted_by BIGINT NOT NULL, granted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(employee_id,account_id))"""
LABELS = dict(ssn='Social Security Number', id_number='ID / Driver’s License Number',
              street='Street address',unit='Apartment / Unit',city='City',state='State',
              zip_code='ZIP code',routing_number='Routing number',account_number='Account number',
              account_type='Account type',zelle_registration='Zelle')
DOCS = dict(license_file='ID / Driver’s License',ssn_file='Social Security Card')

def allowed(db,actor,eid):
    if not actor.is_admin or actor.status!='ACTIVE':
        return False
    if actor.is_owner:
        return True
    if STAGE:
        db.execute(text(DDL))
    return bool(db.execute(text('SELECT 1 FROM payroll_view_grant WHERE employee_id=:e AND account_id=:a'),
                           dict(e=eid,a=actor.id)).scalar())

def panel(db,actor,eid):
    choices=[]
    if actor.is_owner:
        if STAGE:
            db.execute(text(DDL))
        granted=set(db.execute(text('SELECT account_id FROM payroll_view_grant WHERE employee_id=:e'),dict(e=eid)).scalars())
        a=m.RFOneAccount
        for row in db.scalars(select(a).where(a.is_admin.is_(True),a.is_owner.is_(False),a.status=='ACTIVE').order_by(a.display_name)):
            choices.append((row.id,row.display_name,row.username,row.id in granted))
    return dict(owner=actor.is_owner,can_view=allowed(db,actor,eid),choices=choices)

def masked(db,eid):
    return {k:v for k,v in payroll.summary(db,eid).items() if k in ('ssn','id_number','license_file','ssn_file')}

def register(app,factory,require_admin,authorized,csrf):
    @app.post('/admin/roles/employees/<int:employee_id>/payroll-access')
    @require_admin
    def payroll_access(employee_id):
        csrf()
        with factory() as db:
            actor,employee=authorized(db,employee_id)
            if employee.active is False:
                abort(404)
            action=request.form.get('operation')
            back=url_for('registry_banking',employee_id=employee_id)
            if action in ('grant','revoke'):
                if not actor.is_owner:
                    abort(403)
                aid=request.form.get('account_id',type=int)
                target=db.get(m.RFOneAccount,aid) if aid else None
                if not target or target.is_owner:
                    abort(400)
                if STAGE:
                    db.execute(text(DDL))
                if action=='grant':
                    if not target.is_admin or target.status!='ACTIVE':
                        abort(400)
                    db.execute(text('INSERT INTO payroll_view_grant(employee_id,account_id,granted_by) VALUES (:e,:a,:o) ON CONFLICT(employee_id,account_id) DO NOTHING'),dict(e=employee_id,a=aid,o=actor.id))
                else:
                    db.execute(text('DELETE FROM payroll_view_grant WHERE employee_id=:e AND account_id=:a'),dict(e=employee_id,a=aid))
                directory._event(db,'PAYROLL_ACCESS_'+action.upper(),employee_id=employee_id,account_id=actor.id,details={'target_account':aid})
                db.commit()
                return redirect(back)
            if not allowed(db,actor,employee_id):
                abort(403)
            if action not in ('view',*DOCS):
                abort(400)
            try:
                data=payroll.read(db,employee_id)
                if action=='view':
                    payments=bank._read(bank._record(db,employee_id),bank._cipher())
                    fields=[(label,(payments if k in bank.FIELDS else data).get(k)) for k,label in LABELS.items()]
                    docs=[(k,label) for k,label in DOCS.items() if data.get(k)]
                    out=make_response(render_template('payroll_private.html',employee=employee,fields=fields,docs=docs,back=back))
                else:
                    if not data.get(action):
                        abort(404)
                    raw=base64.b64decode(data[action],validate=True)
                    ext=next((ext for head,ext in [(b'%PDF-','pdf'),(b'\xff\xd8\xff','jpg'),(b'\x89PNG\r\n\x1a\n','png')] if raw.startswith(head)),None)
                    if not ext:
                        abort(422)
                    out=make_response(raw)
                    out.headers['Content-Type']='application/octet-stream'
                    out.headers['Content-Disposition']=f'attachment; filename="{action}.{ext}"'
            except bank.BankingUnavailable:
                abort(503)
            out.headers.update({'Cache-Control':'private, no-store, max-age=0','Pragma':'no-cache','Referrer-Policy':'no-referrer',
                'X-Content-Type-Options':'nosniff','X-Robots-Tag':'noindex, nofollow',
                'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})
            directory._event(db,'PAYROLL_VIEW' if action=='view' else 'PAYROLL_DOWNLOAD',employee_id=employee_id,account_id=actor.id,details={'operation':action})
            db.commit()
            return out
