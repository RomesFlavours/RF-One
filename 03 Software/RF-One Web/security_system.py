"""RF-One Security System canonical login (password / email OTP / WebAuthn).

Derived from the approved staging prototype; contains NO experimental mobile
agenda, push worker, staging database mutation or automatic migrations.
Schema creation is a separate, explicit operator task.
"""
import os, secrets, hmac, time, json, base64, re, unicodedata
from flask import session, request, abort, jsonify, render_template
from sqlalchemy import select, text, func
from rfone_data_store import models as m
from webauthn import generate_registration_options, verify_registration_response, generate_authentication_options, verify_authentication_response, options_to_json
from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement
from webauthn.helpers.exceptions import WebAuthnException
import boto3
RP = os.environ.get('RFONE_SECURITY_RP_ID', 'rfone.romesflavours.com')
ORIGIN='https://'+RP
UV=UserVerificationRequirement.REQUIRED
def norm(x):return ' '.join(unicodedata.normalize('NFKC',x or '').casefold().split())
def surname(name,last):
    name=norm(name)
    last=norm(last)
    return len(last)>0 and (name==last or name.endswith(' '+last) or (',' in name and name.split(',')[0].strip()==last))
def linked(db, a):
    """RF-One authenticated account, independently of incomplete staff directory links.

    The one-time code confirms control of its *existing* account email.\n    A verified password session may enroll a passkey even without an email.
    Employee/Company/Location authority remains with Registry after sign-in.
    """
    return a if (a is not None and a.status == 'ACTIVE'
                 and a.display_name) else None


def lookup(db, email, last):
    if not re.fullmatch(r'[^@\s<>;,]+@[^@\s<>;,]+\.[^@\s<>;,]+', email):
        return None
    accounts = db.scalars(select(m.RFOneAccount).where(
        func.lower(func.trim(m.RFOneAccount.email)) == email,
        m.RFOneAccount.status == 'ACTIVE')).all()
    if len(accounts) != 1:
        return None  # fail closed on duplicate/ambiguous account emails
    account = accounts[0]
    if not linked(db, account) or not surname(account.display_name, last):
        return None
    return account, account

def attach2(app,S,auth):
    def mac(x):return hmac.digest(str(app.secret_key).encode(),('mobile2:'+x).encode(),'sha256').hex()
    def execq(db,sql,**kw):return db.execute(text(sql),kw)
    def send(addr,code):
        from botocore.config import Config
        return boto3.client('sesv2',region_name='us-east-1',config=Config(connect_timeout=3,read_timeout=5,retries={'total_max_attempts':1})).send_email(FromEmailAddress='rfone@romesflavours.com',Destination={'ToAddresses':[addr]},Content={'Simple':{'Subject':{'Data':'MyRF · Sign-in code'},'Body':{'Text':{'Data':f'Your MyRF sign-in code is {code}. It expires in 5 minutes. Never share this code. If you did not request it, ignore this message.'}}}})
    def check():
        auth.require_csrf()
        if request.headers.get('Origin')!=ORIGIN or request.content_length is None or request.content_length>24576:abort(403)
    def fresh(a):
        return a and linked_now(a) and session.get('rf_fresh')==a.id and time.time()-session.get('rf_time',0)<600
    def linked_now(a):return a.status=='ACTIVE'
    def enter(a):
        auth.log_in(a.id,a.session_version)
        session.update(rf_fresh=a.id,rf_time=time.time())
        return jsonify(ok=True)

    @app.post('/security/code', endpoint='security_issue')
    def issue():
        check()
        if auth.current_account_id() is not None:abort(409)
        mail=norm(request.form.get('email'))[:255]
        last=norm(request.form.get('last'))[:100]
        token=secrets.token_urlsafe(32)
        code=f'{secrets.randbelow(1000000):06}'
        now=int(time.time())
        wait=int(session.get('rf_next',0))-now
        if wait>0:return jsonify(retry=wait),429
        with S() as db:
            execq(db,'DELETE FROM rf_mobile_challenge WHERE expiry<:n',n=now)
            for k,cap in [('ip:'+str(request.remote_addr),75),('mail:'+mail,4)]:
                n=execq(db,'INSERT INTO rf_mobile_budget(k,n) VALUES (:k,1) ON CONFLICT(k) DO UPDATE SET n=rf_mobile_budget.n+1 RETURNING n',k=str(now//900)+':'+mac(k)).scalar()
                if n>cap:
                    db.commit()
                    return jsonify(retry=900-now%900),429
            execq(db,"DELETE FROM rf_mobile_budget WHERE split_part(k,':',1)::bigint < :n",n=now//900-1)
            match=lookup(db,mail,last)
            if match:
                a,e=match
                target=e.email.strip()
                execq(db,"DELETE FROM rf_mobile_challenge WHERE uid=:u AND kind='code'",u=a.id)
                execq(db,"INSERT INTO rf_mobile_challenge VALUES (:t,'code',:u,:v,:x,:n,0)",t=mac(token),u=a.id,v=a.session_version,x=mac(token+code+mail+norm(e.display_name)),n=now+300)
                try:
                    response=send(target,code)
                    if response is not None and not response.get('MessageId'):raise RuntimeError('missing receipt')
                except Exception as ex:
                    db.rollback()
                    app.logger.error('MyRF mail failure %s %s',type(ex).__name__,getattr(ex,'response',{}).get('Error',{}).get('Code',''))
                    return jsonify(error='mail'),503
                app.logger.info('MyRF code accepted by SES')
            db.commit()
        session['rf_code']=token
        session['rf_next']=int(time.time())+30
        return jsonify(ok=True,retry=30)


    @app.post('/security/confirm', endpoint='security_confirm')
    def confirm():
        check()
        token=session.get('rf_code','')
        with S() as db:
            row=execq(db,"UPDATE rf_mobile_challenge SET tries=tries+1 WHERE token=:t AND kind='code' AND tries<5 AND expiry>:n RETURNING *",t=mac(token),n=int(time.time())).mappings().first()
            if row:
                a=db.get(m.RFOneAccount,row['uid'])
                e=linked(db,a)
                match = lookup(db, norm(e.email), norm(request.form.get('last'))) if e else None
                if (e and a.session_version == row['ver'] and match and match[0].id == a.id
                    and hmac.compare_digest(row['val'], mac(token + request.form.get('code','') + norm(e.email) + norm(e.display_name)))):
                    execq(db,'DELETE FROM rf_mobile_challenge WHERE token=:t',t=mac(token))
                    db.commit()
                    return enter(a)
            db.commit()
            abort(400)

    @app.post('/security/options', endpoint='security_options')
    def options():
        check()
        enroll=request.form.get('kind')=='register'
        t=secrets.token_urlsafe(32)
        with S() as db:
            uid=ver=0
            if enroll:
                a=auth.load_current_account(db)
                if not fresh(a) or not linked(db,a):abort(403)
                uid,ver=a.id,a.session_version
                opts=generate_registration_options(rp_id=RP,rp_name='RF-One Security System',user_id=bytes.fromhex(mac('user'+str(uid))),user_name=a.username,user_display_name=a.display_name,authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,user_verification=UV))
            else:
                if auth.current_account_id() is not None:abort(409)
                opts=generate_authentication_options(rp_id=RP,user_verification=UV)
            execq(db,'DELETE FROM rf_mobile_challenge WHERE expiry<:n',n=int(time.time()))
            execq(db,'INSERT INTO rf_mobile_challenge VALUES (:t,:k,:u,:v,:x,:n,0)',t=mac(t),k='register' if enroll else 'login',u=uid,v=ver,x=opts.challenge.hex(),n=int(time.time())+120)
            db.commit()
        session['rf_pk']=t
        return app.response_class(options_to_json(opts),mimetype='application/json')

    @app.post('/security/finish', endpoint='security_finish')
    def finish():
        check()
        with S() as db:
            row=execq(db,"DELETE FROM rf_mobile_challenge WHERE token=:t AND kind IN ('login','register') AND expiry>:n RETURNING *",t=mac(session.pop('rf_pk','')),n=int(time.time())).mappings().first()
            db.commit()
            if not row:abort(400)
            args=dict(expected_challenge=bytes.fromhex(row['val']),expected_rp_id=RP,expected_origin=ORIGIN,require_user_verification=True)
            try:
                cred=json.loads(request.form['cred'])
                if not isinstance(cred,dict):abort(400)
                if row['kind']=='register':
                    a=auth.load_current_account(db)
                    if not fresh(a) or not linked(db,a) or (a.id,a.session_version)!=(row['uid'],row['ver']):abort(403)
                    v=verify_registration_response(credential=cred,**args)
                    cid=base64.urlsafe_b64encode(v.credential_id).decode().rstrip('=')
                    if not execq(db,'INSERT INTO rf_mobile_keys VALUES (:c,:u,:v,:k,:n) ON CONFLICT DO NOTHING RETURNING uid',c=cid,u=a.id,v=a.session_version,k=v.credential_public_key.hex(),n=v.sign_count).first():abort(409)
                    db.commit()
                    return jsonify(ok=True)
                key=execq(db,'SELECT * FROM rf_mobile_keys WHERE cid=:c FOR UPDATE',c=cred['id']).mappings().first()
                if not key:abort(400)
                a=db.get(m.RFOneAccount,key['uid'])
                if not linked(db,a) or a.session_version!=key['ver']:abort(403)
                v=verify_authentication_response(credential=cred,credential_public_key=bytes.fromhex(key['pub']),credential_current_sign_count=key['counter'],**args)
                execq(db,'UPDATE rf_mobile_keys SET counter=:n WHERE cid=:c',n=v.new_sign_count,c=cred['id'])
                db.commit()
                return enter(a)
            except (WebAuthnException,ValueError,KeyError,TypeError):abort(400)
    @app.post('/security/revoke', endpoint='security_revoke')
    @auth.require_login
    def revoke():
        check()
        with S() as db:
            a=auth.load_current_account(db)
            if not fresh(a):abort(403)
            for table in ('rf_mobile_keys','rf_mobile_challenge'):
                execq(db,'DELETE FROM '+table+' WHERE uid=:u',u=a.id)
            db.commit()
        return jsonify(ok=True)


    @app.get('/security/passkeys')
    @auth.require_login
    def security_passkeys():
        with S() as db:
            account = auth.load_current_account(db)
            if not account or not linked(db, account):
                abort(403)
        return render_template('security_passkeys.html')

    def ensure_schema():
        """Explicit idempotent database initialization; never called at app startup."""
        with S() as db:
            execq(db, "SET LOCAL lock_timeout='5s'")
            execq(db, "SELECT pg_advisory_xact_lock(812875)")
            execq(db, """CREATE TABLE IF NOT EXISTS rf_mobile_challenge(
                token text primary key,kind text,uid integer,ver integer,
                val text,expiry bigint,tries integer)""")
            execq(db, """CREATE TABLE IF NOT EXISTS rf_mobile_budget(
                k text primary key,n integer)""")
            execq(db, """CREATE TABLE IF NOT EXISTS rf_mobile_keys(
                cid text primary key,uid integer,ver integer,pub text,counter bigint)""")
            db.commit()
    app.extensions['security_system_schema'] = ensure_schema
