import base64, json, re
from sqlalchemy import text
from rfone_data_store import employee_banking as bank, employee_directory as directory

fields = ('ssn','id_number','street','unit','city','state','zip_code')
docs = ('license_file','ssn_file')

def read(db, eid):
    blob = db.execute(text('SELECT payload FROM registry_payroll WHERE employee_id=:id'),dict(id=eid)).scalar()
    if blob is None:
        return {}
    try:
        values=json.loads(bank._cipher().decrypt(bytes(blob)))
        if values.pop('employee_id')!=eid:
            raise ValueError
        return values
    except Exception:
        raise bank.BankingUnavailable() from None

def summary(db,eid):
    values=read(db,eid)
    return {k:(bank._mask(v) if k in ('ssn','id_number') else 'On file' if k in docs else v) for k,v in values.items()}

def save(db,eid,actor,form,files):
    data=read(db,eid)
    changes={}
    for k in fields:
        v=form.get(k,'').strip()
        if not v:
            continue
        if len(v)>120 or not v.isprintable():
            raise ValueError('Check the length and format of your payroll details.')
        if k=='ssn':
            if not re.fullmatch(r'[0-9]{3}-?[0-9]{2}-?[0-9]{4}',v):
                raise ValueError('Enter a nine-digit SSN.')
            v=v.replace('-','')
        if k=='id_number' and not re.fullmatch(r'[A-Za-z0-9 -]{4,32}',v):
            raise ValueError('Check the ID number.')
        if k=='state':
            v=v.upper()
            if not re.fullmatch('[A-Z]{2}',v):
                raise ValueError('Enter a two-letter state code.')
        if k=='zip_code' and not re.fullmatch(r'[0-9]{5}(-[0-9]{4})?',v):
            raise ValueError('Enter a valid ZIP code.')
        if data.get(k)!=v:
            changes[k]=v
    for k in docs:
        f=files.get(k)
        if not f or not f.filename:
            continue
        raw=f.read(1572865)
        if len(raw)>1572864 or not ((raw.startswith(b'\xff\xd8\xff') and raw.endswith(b'\xff\xd9')) or (raw.startswith(b'\x89PNG\r\n\x1a\n') and raw.endswith(b'IEND\xaeB\x60\x82')) or (raw.startswith(b'%PDF-') and raw.rstrip().endswith(b'%%EOF'))):
            raise ValueError('Upload a JPG, PNG or PDF up to 1.5 MB per document.')
        changes[k]=base64.b64encode(raw).decode()
    if changes:
        blob=bank._cipher().encrypt(json.dumps(dict(data,employee_id=eid,**changes)).encode())
        db.execute(text('INSERT INTO registry_payroll(employee_id,payload) VALUES (:id,:blob) ON CONFLICT(employee_id) DO UPDATE SET payload=excluded.payload'),dict(id=eid,blob=blob))
        directory._event(db,'BANKING_INFORMATION_CHANGED',employee_id=eid,account_id=actor,details={'changed_fields':list(changes),'cleared':False})
