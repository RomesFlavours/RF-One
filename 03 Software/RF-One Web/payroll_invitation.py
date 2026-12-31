"""One active request per employee. Never put the bearer secret in HTTP URLs."""
import hashlib, os, re, secrets, time
from flask import request, render_template, make_response, abort, url_for, redirect, flash
from sqlalchemy import text, select
from sqlalchemy.exc import SQLAlchemyError
from rfone_data_store import employee_banking as bank, models as m, employee_directory as directory
from rfone_data_store.technical import account_email
import registry_payroll as payroll

STAGE = bool(os.getenv('RFONE_STAGING_MODE'))
ORIGIN = ('https://ztfr9wqfvq.us-east-1.awsapprunner.com' if STAGE else 'https://rfone.romesflavours.com')
DDL = """CREATE TABLE IF NOT EXISTS payroll_requests (
 employee_id BIGINT PRIMARY KEY, digest VARCHAR(64) UNIQUE NOT NULL,
 recipient VARCHAR(64) NOT NULL, requested_by BIGINT NOT NULL,
 issued BIGINT NOT NULL, expires BIGINT NOT NULL, completed BIGINT)"""

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def address(person):
    return (person.email or '').strip().lower()

def response(template, status=200, **kw):
    r = make_response(render_template(template, **kw),status)
    r.headers.update({'Cache-Control':'no-store','Referrer-Policy':'no-referrer',
        'X-Robots-Tag':'noindex, nofollow','X-Content-Type-Options':'nosniff',
        'Content-Security-Policy':"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})
    return r

def register(app,factory,require_admin,authorized,csrf):
    @app.post('/admin/roles/employees/<int:employee_id>/payroll-request')
    @require_admin
    def payroll_request(employee_id):
        csrf()
        with factory() as db:
            actor,person=authorized(db,employee_id)
            target=address(person)
            if person.active is False:
                abort(404)
            back=url_for('registry_banking',employee_id=employee_id)
            if not re.fullmatch(r'[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+',target) or target!=request.form.get('recipient','').strip().lower():
                flash('Check the employee email in Registry and try again.','error')
                return redirect(back)
            if STAGE:
                db.execute(text(DDL))
            now=int(time.time())
            token=secrets.token_urlsafe(32)
            link=ORIGIN+'/payroll/complete#'+token
            db.execute(text("""INSERT INTO payroll_requests
                (employee_id,digest,recipient,requested_by,issued,expires)
                VALUES (:id,:digest,:recipient,:actor,:now,:expires)
                ON CONFLICT(employee_id) DO UPDATE SET digest=excluded.digest,
                recipient=excluded.recipient,requested_by=excluded.requested_by,
                issued=excluded.issued,expires=excluded.expires,completed=NULL"""),
                dict(id=employee_id,digest=digest(token),recipient=digest(target),actor=actor.id,now=now,expires=now+86400))
            subject="Rome’s Flavours | Complete your payroll information"
            body=("Hello,\n\nPlease complete your payroll information using this private link within 24 hours. "
                  "It works for one successful submission.\n\n"+link+
                  "\n\nDo not forward this link or email personal documents. If you did not expect this request, contact your manager.\n\nRome’s Flavours")
            if not STAGE:
                try:
                    account_email.send_email(to_address=target,from_address=os.getenv('RFONE_EMAIL_FROM_ADDRESS'),
                        region_name=os.getenv('AWS_REGION','us-east-1'),subject=subject,text_body=body)
                except Exception:
                    db.rollback()
                    flash('Email delivery failed. No new link was activated.','error')
                    return redirect(back)
            db.commit()
            if STAGE:
                return response('payroll_complete.html',preview=True,link=link,body=body,subject=subject,back=back)
            flash('Payroll request sent. The link expires in 24 hours.','info')
            return redirect(back)

    @app.route('/payroll/complete',methods=['GET','POST'])
    def payroll_complete():
        def page(status=200,**kw):
            return response('payroll_complete.html',status,stage=STAGE,**kw)
        if request.method=='GET':
            return page()
        if request.content_length and request.content_length>3500000:
            return page(413,message='Files too large. Reopen the email and use smaller files.')
        csrf()
        token=request.form.get('ticket','')
        def invalid():
            return page(410,message='This link is no longer valid. Please ask your manager for a new one.')
        if not re.fullmatch('[A-Za-z0-9_-]{43}',token):
            return invalid()
        key=digest(token)
        with factory() as db:
            try:
                eid=db.execute(text('SELECT employee_id FROM payroll_requests WHERE digest=:d'),dict(d=key)).scalar()
                if not eid:
                    return invalid()
                person=db.scalar(select(m.Employee).where(m.Employee.id==eid).with_for_update())
                if not person or person.active is False or directory.resolve_employee_id(db,eid)!=eid:
                    return invalid()
                row=db.execute(text("""UPDATE payroll_requests SET completed=:now
                    WHERE employee_id=:eid AND digest=:d AND recipient=:recipient AND completed IS NULL
                    AND expires>:now RETURNING requested_by"""),
                    dict(now=int(time.time()),eid=eid,d=key,recipient=digest(address(person)))).first()
                if not row:
                    return invalid()
                if request.form.get('action')=='open':
                    db.rollback()
                    return page(ticket=token)
                form=request.form
                if any(not form.get(k,'').strip() for k in payroll.fields if k!='unit'):
                    raise ValueError('Complete all required fields.')
                payment={k:form.get(k,'').strip() for k in ('routing_number','account_number','account_type','zelle_registration')}
                if any(payment.values()):
                    if any(bank.summary(db,eid).values()):
                        raise ValueError('Payment details are already on file. Leave payment fields blank and contact your manager for changes.')
                    if any(list(payment.values())[:3]) and not all(list(payment.values())[:3]):
                        raise ValueError('Enter routing, account number and account type together.')
                    bank.save(db,eid,None,**payment)
                payroll.save(db,eid,None,form,request.files)
                db.commit()
            except ValueError as exc:
                db.rollback()
                return page(422,error=str(exc),ticket=token)
            except (SQLAlchemyError,bank.BankingUnavailable):
                db.rollback()
                return page(503,message='Unable to save. Reopen your email to retry or contact your manager.')
        return page(message='Thank you. Your payroll information was saved. You can close this page.')
