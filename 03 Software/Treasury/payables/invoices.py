import boto3,json,time
from boto3.dynamodb.types import TypeDeserializer
from decimal import Decimal
def fetch(kind):
 d=boto3.client("dynamodb")
 attrs=['id','name','confirmed','created_at','status','version','receiving_status']
 names={'#'+x:x for x in attrs}
 for page in d.get_paginator('query').paginate(TableName='rfone-purchasing-standalone-staging',IndexName='by_kind',
      KeyConditionExpression='gpk=:k',ExpressionAttributeValues={':k':{'S':kind}},
      Select='SPECIFIC_ATTRIBUTES',ProjectionExpression=','.join(names),ExpressionAttributeNames=names):
  for rec in page['Items']:
   yield {k:TypeDeserializer().deserialize(v) for k,v in rec.items()}
def invoice(i,companies):
 c=i.get('confirmed') or {}
 h=c.get('header') or {}
 a=c.get('arithmetic') or {}
 company=companies.get(c.get('company_id'))
 total=a.get('total_minor')
 if total is None and h.get('total') is not None:
  try:total=int(Decimal(str(h['total']))*100)
  except Exception:total=None
 curr=h.get('currency')
 issues=[]
 if i.get('status')!='VERIFIED' or not c.get('complete_source'):issues.append('Awaiting invoice verification')
 if not company or not c.get('supplier_id') or not h.get('invoice_number') or not h.get('supplier_name'):issues.append('Missing payer, supplier or invoice number')
 if curr!='USD':issues.append('Check currency')
 if a.get('status')!='OK' or a.get('difference_minor')!=0 or not total or total<0:issues.append('Check total or credit')
 if i.get('receiving_status') not in ('MATCHED','RECEIVED','COMPLETE','NOT_APPLICABLE','VERIFIED') or c.get('exception_note'):issues.append('Review receiving / exceptions')
 terms=str(h.get('payment_terms') or '').lower()
 if any(t in terms for t in ['auto','direct debit','paid','card','check','ach debit']):issues.append('Check existing payment or automatic debit')
 return dict(id=i['id'],version=str(i.get('version')),entity=c.get('company_id'),company=company,
  vendor=c.get('supplier_id'),supplier=h.get('supplier_name'),number=h.get('invoice_number'),
  issued=h.get('invoice_date'),due=h.get('due_date'),currency=curr,total=int(total) if total else None,
  terms=terms,issues=issues)
def handler(event,context):
 companies={r['id']:r['name'] for r in fetch('COMPANY')}
 rows=[invoice(i,companies) for i in fetch('INVOICE')]
 boto3.client('s3').put_object(Bucket='rfone-staging-build-418674484214-us-east-1',Key='treasury-uat/projected/invoices.json',Body=json.dumps(dict(at=time.time(),rows=rows)).encode(),ServerSideEncryption='AES256')
 return dict(invoices=len(rows),eligible=sum(not x['issues'] for x in rows))
