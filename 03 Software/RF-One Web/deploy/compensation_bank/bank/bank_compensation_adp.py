"""Read-only Compensation evidence; never imports ADP into Bank."""
from datetime import date
import json
import re
import logging
import os
from collections import defaultdict

LOG=logging.getLogger(__name__)

def fetch():
    import boto3
    try:
        bucket=os.environ['RFONE_ADP_PROJECTION_BUCKET']
        key=os.environ['RFONE_ADP_PROJECTION_KEY']
        obj=boto3.client('s3',region_name='us-east-1').get_object(Bucket=bucket,Key=key)
        with obj['Body'] as body:
            data=json.loads(body.read(4000001))
        if data.get('version')!=1 or data.get('owner')!='Compensation' or not isinstance(data.get('reports'),list):
            raise ValueError('Invalid ADP contract')
        return data
    except Exception:
        LOG.warning('COMPENSATION_ADP_UNAVAILABLE')
        return None

def norm(company):
    return re.sub(r'[^A-Z0-9]', '', (company or '').upper())

def reconcile_hint(data,company,description,day,amount,currency='USD'):
    if not data or currency!='USD' or amount>=0 or not company or not day:
        return None
    desc=(description or '').upper()
    if re.search(r'ORIG CO NAME:\s*ADP\s+WAGE\s+PAY\b',desc):
        field='direct_deposit_minor'; label='Direct deposit'
    elif re.search(r'ORIG CO NAME:\s*ADP\s+TAX\b',desc):
        field='tax_and_employer_minor'; label='Tax + employer liability'
    else:
        return None
    d=date.fromisoformat(str(day)[:10])
    hits=[]
    for report in data['reports']:
        if norm(report['company'])!=norm(company): continue
        for row in report['days']:
            delta=abs((date.fromisoformat(row['check_date'])-d).days)
            if delta<=3 and row[field]==-amount and row[field]>0:
                hits.append((report,row))
    if len(hits)!=1: return None
    report,row=hits[0]
    return f"Compensation ADP · {report['company']} · {row['check_date']} · {label} USD {-amount/100:,.2f} · {report['file_name']} · {report['digest'][:12]} · corrispondenza da verificare"
