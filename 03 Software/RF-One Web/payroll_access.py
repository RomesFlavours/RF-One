"""Use the same server-side authorization as Registry payroll editing."""
import base64, secrets
from flask import abort, make_response, redirect, render_template, request, url_for
from rfone_data_store import employee_banking as bank, models as m, employee_directory as directory
from payroll_invitation import payroll

LABELS = dict(ssn='Social Security Number', id_number='ID / Driver’s License Number',
              street='Street address',unit='Apartment / Unit',city='City',state='State',
              zip_code='ZIP code',routing_number='Routing number',account_number='Account number',
              account_type='Account type',zelle_registration='Zelle')
DOCS = dict(license_file='ID / Driver’s License',ssn_file='Social Security Card')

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
            if not actor or actor.status!='ACTIVE' or not (actor.is_admin or actor.is_owner):
                abort(403)
            nonce=secrets.token_urlsafe(24)
            if action not in ('view',*DOCS):
                abort(400)
            try:
                data=payroll.read(db,employee_id)
                if action=='view':
                    payments=bank._read(bank._record(db,employee_id),bank._cipher())
                    fields=[(label,(payments if k in bank.FIELDS else data).get(k)) for k,label in LABELS.items()]
                    docs=[(k,label) for k,label in DOCS.items() if data.get(k)]
                    out=make_response(render_template('payroll_private.html',nonce=nonce,employee=employee,fields=fields,docs=docs,back=back))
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
                'Content-Security-Policy':f"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{nonce}'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})
            directory._event(db,'PAYROLL_VIEW' if action=='view' else 'PAYROLL_DOWNLOAD',employee_id=employee_id,account_id=actor.id,details={'operation':action})
            db.commit()
            return out
