"""Full HTTP workflow on disposable DynamoDB/S3; never touches AWS account."""
from __future__ import annotations
import io,json,os,re,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from moto import mock_aws
import boto3
from app import init_app
from store import Store
from domain import HEADER_NAMES
from PIL import Image

LOGIN={'username':'stage-owner','password':'example-stage-password-never-production'}

class PurchasingHttpTest(unittest.TestCase):
    def setUp(self):
        self.aws=mock_aws();self.aws.start()
        os.environ.update(AWS_DEFAULT_REGION='us-east-1',AWS_ACCESS_KEY_ID='testing',AWS_SECRET_ACCESS_KEY='testing',
            PURCHASING_TABLE='purchasing-standalone-unit',PURCHASING_BUCKET='rfone-staging-purchasing-unit',
            PURCHASING_INVENTORY_TABLE='inventory-standalone-unit',
            PURCHASING_LOGIN_CREDENTIALS=json.dumps(LOGIN),PURCHASING_SESSION_SECRET='test-stage-session-key-not-for-use-in-production')
        self.dynamodb=boto3.resource('dynamodb',region_name='us-east-1')
        self.dynamodb.create_table(TableName=os.environ['PURCHASING_TABLE'],
            KeySchema=[{'AttributeName':'pk','KeyType':'HASH'},{'AttributeName':'sk','KeyType':'RANGE'}],
            AttributeDefinitions=[{'AttributeName':'pk','AttributeType':'S'},{'AttributeName':'sk','AttributeType':'S'},
                                  {'AttributeName':'gpk','AttributeType':'S'},{'AttributeName':'gsk','AttributeType':'S'}],
            GlobalSecondaryIndexes=[{'IndexName':'by_kind','KeySchema':[{'AttributeName':'gpk','KeyType':'HASH'},{'AttributeName':'gsk','KeyType':'RANGE'}],
                'Projection':{'ProjectionType':'ALL'}}],BillingMode='PAY_PER_REQUEST')
        self.dynamodb.create_table(TableName=os.environ['PURCHASING_INVENTORY_TABLE'],
            KeySchema=[{'AttributeName':'pk','KeyType':'HASH'},{'AttributeName':'sk','KeyType':'RANGE'}],
            AttributeDefinitions=[{'AttributeName':'pk','AttributeType':'S'},{'AttributeName':'sk','AttributeType':'S'},
                                  {'AttributeName':'gpk','AttributeType':'S'},{'AttributeName':'gsk','AttributeType':'S'}],
            GlobalSecondaryIndexes=[{'IndexName':'by_kind','KeySchema':[{'AttributeName':'gpk','KeyType':'HASH'},
                {'AttributeName':'gsk','KeyType':'RANGE'}],'Projection':{'ProjectionType':'ALL'}}],
            BillingMode='PAY_PER_REQUEST')
        self.s3=boto3.client('s3',region_name='us-east-1');self.s3.create_bucket(Bucket=os.environ['PURCHASING_BUCKET'])
        self.store=Store(); self.application=init_app(store=self.store,testing=True)
        self.application.config['TESTING']=True
        self.client=self.application.test_client()

    def tearDown(self):self.aws.stop()
    def csrf(self,res):
        m=re.search(rb'name="csrf" value="([^"]+)"',res.data)
        self.assertIsNotNone(m);return m.group(1).decode()
    def post(self,url,**data):
        with self.client.session_transaction() as s:token=s['csrf']
        return self.client.post(url,data={**data,'csrf':token},follow_redirects=True)
    def auth(self):
        page=self.client.get('/login');token=self.csrf(page)
        r=self.client.post('/login',data={'username':LOGIN['username'],'password':LOGIN['password'],'csrf':token},follow_redirects=True)
        self.assertEqual(r.status_code,200)
    def fixtures(self):
        self.auth()
        c=self.post('/companies',name='Angeli e Demoni LLC')
        v=self.post('/suppliers',name='Cheney Brothers')
        self.assertEqual(len(self.store.companies()),1,
                         'Company creation failed. Raw items='+str(self.store.table.scan().get('Items',[]))+' Body='+c.data.decode()[:1100])
        self.assertEqual(len(self.store.suppliers()),1,
                         'Supplier creation failed: '+v.data.decode()[-900:])
        supplier=self.store.suppliers()[0];company=self.store.companies()[0]
        self.post(f'/suppliers/{supplier["id"]}/companies',company_id=company['id'])
        self.post('/locations',name='Winter Park',address='Winter Park, FL',company_id=company['id'])
        return supplier,company,self.store.locations()[0]
    def ai_result(self,invoice_id,complete=True,total='27.00'):
        header={k:None for k in HEADER_NAMES};header.update(supplier_name='Cheney Brothers',invoice_number='7143',invoice_date='2026-12-16',total=total,currency='USD')
        extraction={'header':header,'complete':complete,'issues':[] if complete else ['Second page missing'],
          'fields':[{'key':'supplier_name','text':'Cheney Brothers','page':1,'bbox':[10,10,400,50],'readability':'CLEAR',
                     'snippet_key':f'purchasing-results/private/{invoice_id}/snippets/field-000.jpg'}],
          'lines':[{'description':'Olive Oil','item_code':'OO-3','pack_size':'12x1L','quantity':'2','unit':'bottles','unit_price':'12.50','amount':'25.00',
                    'kind':'PRODUCT','page':1,'bbox':[5,60,800,110],'readability':'CLEAR',
                    'snippet_key':f'purchasing-results/private/{invoice_id}/snippets/line-001.jpg'},
                   {'description':'Fuel','quantity':None,'unit':None,'unit_price':None,'amount':'2.00','kind':'SURCHARGE',
                    'page':1,'bbox':[5,110,800,150],'readability':'CLEAR',
                    'snippet_key':f'purchasing-results/private/{invoice_id}/snippets/line-002.jpg'}]}
        image=Image.new('RGB',(300,80),'white');stream=io.BytesIO();image.save(stream,format='JPEG')
        for key in ('pages/01.jpg','snippets/field-000.jpg','snippets/line-001.jpg','snippets/line-002.jpg'):
            self.s3.put_object(Bucket=self.store.bucket,Key=f'purchasing-results/private/{invoice_id}/{key}',Body=stream.getvalue())
        payload={'id':invoice_id,'status':'AI_READY','page_count':1,'extraction':extraction}
        self.s3.put_object(Bucket=self.store.bucket,Key=f'purchasing-results/private/{invoice_id}/result.json',Body=json.dumps(payload))
        return extraction
    def review_form(self,extraction,supplier,company,location):
        header=extraction['header']
        form={f'header_{k}':header.get(k) or '' for k in HEADER_NAMES}
        form.update({f'check_{k}':'yes' for k in HEADER_NAMES})
        for i,line in enumerate(extraction['lines']):
            form[f'check_line_{i}']='yes'
            form.update({f'line_{k}_{i}':line.get(k) or '' for k in ('description','quantity','unit','unit_price','amount','item_code','pack_size')})
        form.update(supplier_id=supplier['id'],company_id=company['id'],location_id=location['id'])
        return form

    def test_auth_csrf_supplier_acquire_review_receiving(self):
        self.assertEqual(self.client.get('/health').status_code,200)
        self.assertEqual(self.client.get('/invoices').status_code,302)
        supplier,company,location=self.fixtures()
        self.assertEqual(len(self.store.supplier_companies(supplier['id'])),1)
        self.assertEqual(self.client.post('/suppliers',data={'name':'Unauthorized'}).status_code,400)
        self.post(f'/suppliers/{supplier["id"]}/alias',alias='CHENEY BROS')
        self.assertIn('CHENEY BROS',self.store.supplier(supplier['id'])['aliases'])
        sample=b'%PDF-1.4\n%Test only\n%%EOF\n'
        result=self.post('/invoices/upload',channel='SCANNER',files=(io.BytesIO(sample),'sample.pdf'))
        self.assertEqual(result.status_code,200)
        self.assertIn(b'OpenAI is reading',result.data)
        inv=self.store.invoices()[0]
        self.assertEqual(inv['status'],'ACQUIRED')
        self.assertEqual(len(self.store.invoices()),1)
        self.post('/invoices/upload',channel='SCANNER',files=(io.BytesIO(sample),'same.pdf'))
        self.assertEqual(len(self.store.invoices()),1)
        extraction=self.ai_result(inv['id'])
        screen=self.client.get(f'/invoices/{inv["id"]}')
        self.assertEqual(screen.status_code,200)
        self.assertIn(b'Checked against original',screen.data)
        self.assertIn(b'Olive Oil',screen.data)
        self.assertIn(b'not a calibrated probability',screen.data.lower())
        self.assertEqual(self.client.get(f'/invoices/{inv["id"]}/asset/page/1').status_code,200)
        form=self.review_form(extraction,supplier,company,location)
        form.pop('check_invoice_number')
        self.post(f'/invoices/{inv["id"]}/confirm',**form)
        self.assertEqual(self.store.invoice(inv['id'])['status'],'ACQUIRED')
        form['check_invoice_number']='yes'
        result=self.post(f'/invoices/{inv["id"]}/confirm',**form)
        self.assertEqual(result.status_code,200)
        recorded=self.store.invoice(inv['id'])
        self.assertEqual(recorded['status'],'VERIFIED')
        self.assertIn('source_pack_size',recorded['confirmed']['lines'][0])
        self.assertEqual(recorded['confirmed']['lines'][0]['source_item_code'],'OO-3')
        self.assertEqual(recorded['confirmed']['lines'][0]['source_pack_size'],'12x1L')
        from supplier_invoice_catalog import SupplierInvoiceCatalog
        self.assertEqual(len(SupplierInvoiceCatalog(self.store).unmatched()),1)
        self.assertEqual(SupplierInvoiceCatalog(self.store).unmatched()[0]['last_price'],'12.50')
        self.assertEqual(self.store.receipt(inv['id']),None)
        # Invoices are commercial checks only. Invoice Receiving is removed.
        rejected=self.post(f'/invoices/{inv["id"]}/receive',received_0='1',damaged_0='0')
        self.assertEqual(rejected.status_code,410)
        self.assertIsNone(self.store.receipt(inv['id']))

    def test_missing_page_never_verified_and_no_receiving(self):
        supplier,company,location=self.fixtures()
        inv,_=self.store.create_invoice([('missing.pdf',b'%PDF-1.4\n%%EOF')],'stage-owner','SCANNER')
        extraction=self.ai_result(inv['id'],complete=False)
        form=self.review_form(extraction,supplier,company,location)
        form['incomplete_note']='Page 2 missing'
        self.post(f'/invoices/{inv["id"]}/confirm',**form)
        self.assertEqual(self.store.invoice(inv['id'])['status'],'PARTIAL')
        response=self.post(f'/invoices/{inv["id"]}/receive',received_0='2',damaged_0='0')
        self.assertEqual(response.status_code,410)

if __name__=='__main__':unittest.main()
