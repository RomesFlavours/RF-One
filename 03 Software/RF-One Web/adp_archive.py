"""Compensation ADP archive and read-only reconciliation projection ."""
import hashlib, json, os
from pathlib import Path
from sqlalchemy import text
import payroll_reader as reader

LOCK=86270155

def projection_target():
    bucket=os.environ.get('RFONE_ADP_PROJECTION_BUCKET')
    key=os.environ.get('RFONE_ADP_PROJECTION_KEY')
    if not bucket or not key: raise RuntimeError('ADP projection destination is not configured')
    return bucket,key

def require_archive(db):
    if db.get_bind().dialect.name != 'postgresql':
        raise RuntimeError('ADP archive requires PostgreSQL')
    db.execute(text('select pg_advisory_xact_lock(:n)'),{'n':LOCK})

def ensure_columns(db):
    require_archive(db)

def attach(db,digest,filename,raw,imported=''):
    if hashlib.sha256(raw).hexdigest()!=digest: raise ValueError('Original ADP digest mismatch')
    result=db.execute(text("update compensation_adp_reports set filename=:filename, original=:raw, source_imported_at=:stamp where digest=:digest and (original is null or original=:raw)"),dict(digest=digest,filename=Path(filename).name,raw=raw,stamp=imported))
    if result.rowcount!=1: raise ValueError('ADP archive reference mismatch')

def records(db):
    return db.execute(text("select digest,company,first_day,last_day,filename,source_imported_at,jsonb_array_length(lines::jsonb) as line_count,original is not null as has_original from compensation_adp_reports order by first_day, company")).mappings().all()

def client():
    import boto3
    return boto3.client('s3',region_name='us-east-1')

def projection(db):
    """Read-only, derived contract. No workbook bytes or raw cells are exposed."""
    out=[]
    for digest,company,name,original,stamp in db.execute(text('select digest,company,filename,original,source_imported_at from compensation_adp_reports order by first_day, company')):
        if original is None: raise RuntimeError('ADP original missing')
        raw=bytes(original)
        if hashlib.sha256(raw).hexdigest()!=digest: raise RuntimeError('Invalid ADP archive')
        data=reader.parse_adp(raw)
        days={}
        for line in data['lines']:
            day=days.setdefault(line['check_date'],dict(check_date=line['check_date'],direct_deposit_minor=0,tax_and_employer_minor=0,rows=0))
            day['rows']+=1
            if line['payment_details'].upper().startswith('DD'):
                day['direct_deposit_minor']+=line['net_pay_minor']
            day['tax_and_employer_minor']+=line['tax_withheld_minor']+line['employer_liability_minor']
        out.append(dict(company=company,file_name=name,digest=digest,imported_at=stamp,rows=len(data['lines']),days=list(days.values())))
    return {'version':1,'owner':'Compensation','reports':out}

def publish(db,s3=None):
    require_archive(db)
    db.execute(text('select pg_advisory_xact_lock(:n)'),{'n':LOCK})
    payload=projection(db)
    bucket,key=projection_target()
    (s3 or client()).put_object(Bucket=bucket,Key=key,Body=json.dumps(payload,separators=(',',':'),ensure_ascii=False).encode(),ContentType='application/json',ServerSideEncryption='AES256')
    return len(payload['reports'])
