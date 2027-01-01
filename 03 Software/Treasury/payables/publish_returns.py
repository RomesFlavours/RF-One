"""Compute both views from the same staging snapshot. No access to raw Purchasing or Bank."""
import json,time
from native_returns import BUCKET,PREFIX
from payables import build,start
from returns import project

def refresh(store):
    def get(k):
        r=store.get_object(Bucket=BUCKET,Key=k)
        return json.loads(r['Body'].read()),r['ETag']
    source='treasury-uat/projected/'
    keys=[source+'invoices.json',source+'bank.json',PREFIX+'state.json']
    (a,va),(b,vb),(ledger,vl)=map(get,keys)
    if ledger.get('mode')!='staging' or ledger['state'].get('tests'):raise ValueError('Invalid scope')
    if any(not -30<=time.time()-x['at']<=900 for x in (a,b)):raise ValueError('Stale input')
    state=dict(start(),**ledger['state'])
    data=build(a['rows'],b['rows'],state)
    result=project(data,b['rows'],state,min(a['at'],b['at']))
    for k,tag in zip(keys,[va,vb,vl]):
        if store.head_object(Bucket=BUCKET,Key=k)['ETag']!=tag:raise ValueError('Input changed during refresh')
    for module,snapshot in result.items():
        payload=dict(snapshot,module=module,demo=False,revision=ledger['revision'])
        store.put_object(Bucket=BUCKET,Key=PREFIX+module+'.json',ServerSideEncryption='AES256',
                         ContentType='application/json',Body=json.dumps(payload).encode())
    return {m:len(v.get('movements',v.get('invoices'))) for m,v in result.items()}

def handler(event,context):
    import boto3
    return refresh(boto3.client('s3',region_name='us-east-1'))
