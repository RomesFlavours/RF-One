import io,json,time,unittest
from flask import Flask,render_template_string,session
from payables import start,example,build,operate
from werkzeug.datastructures import MultiDict
from returns import public_state
from native_returns import mount,PREFIX
from publish_returns import refresh
class Memory:
    def __init__(self):
        self.data={}
    def put_object(self,Key,Body,**kw):
        self.data[Key]=json.loads(Body)
    def get_object(self,Key,**kw):
        return dict(ETag='a',Body=io.BytesIO(json.dumps(self.data[Key]).encode()))
    def head_object(self,**kw):return dict(ETag='a')

class NativeTest(unittest.TestCase):
    def setUp(self):
        self.store=Memory()
        rows,bank=example()
        state=start()
        data=build(rows,bank,state)
        ids=['WP-1','WP-2','MD-1','MD-2']
        args=MultiDict([('op','authorize'),('day',str(__import__('payables').today()))])
        for k in ids:
            args.add('inv',k)
            args['amt_'+k]='30.00'
            args['ver_'+k]='1'
        operate(state,data,args,11,False)
        for o in state['orders']:
            ref='external-'+o['company']
            o['provider']=ref
            from bank_projection import key
            bank.append(dict(id='txn-'+o['company'],company=key(o['company']),vendor=key(o['supplier']),
                cents=6000,definite=True,kind='BANK_ACCOUNT',posted=o['date'],provider=key(ref),ref=None))
        self.store.data['treasury-uat/projected/invoices.json']=dict(at=time.time(),rows=rows)
        self.store.data['treasury-uat/projected/bank.json']=dict(at=time.time(),rows=bank)
        self.store.data[PREFIX+'state.json']=dict(mode='staging',state=public_state(state),revision=1)
        refresh(self.store)
        self.app=Flask(__name__,template_folder='.')
        self.app.secret_key='fixture'
        for m in ('purchasing','bank'):
            mount(self.app,m,lambda:session.get('access'),lambda mod:self.store.data[PREFIX+mod+'.json'])
        self.client=self.app.test_client()
        with self.client.session_transaction() as s:s['access']=True
    def test_links(self):
        for x in ('WP','MD'):
            a=self.client.get('/purchasing/payment-status?record='+x+'-1').text
            self.assertIn('$90.00',a)
            self.assertIn('txn-'+x,a)
            b=self.client.get('/bank/payment-links?record=txn-'+x).text
            self.assertIn('Invoice '+x+'-1',b)
            self.assertIn('Invoice '+x+'-2',b)
            self.assertEqual(b.count('$30.00'),2)
            oid=self.store.data[PREFIX+'bank.json']['movements']['txn-'+x]['order']
            self.assertIn(oid,b)
            self.assertIn(oid,a)
    def test_badges(self):
        with self.app.test_request_context():
            session['access']=True
            self.assertIn('Due $90.00',render_template_string('{{rf_purchasing_payment("MD-1",1)}}'))
            self.assertIn('2 invoice(s)',render_template_string('{{rf_bank_payment("txn-WP")}}'))
            self.assertIn('Awaiting invoice update',render_template_string('{{rf_purchasing_payment("MD-1",2)}}'))
    def test_stale(self):
        self.store.data[PREFIX+'bank.json']['at']=0
        self.assertEqual(self.client.get('/bank/payment-links').status_code,503)
    def test_scope(self):
        self.store.data[PREFIX+'state.json']['mode']='demo'
        with self.assertRaises(ValueError):refresh(self.store)
        self.store.data[PREFIX+'bank.json']['demo']=True
        self.assertEqual(self.client.get('/bank/payment-links').status_code,503)
    def test_denied(self):
        for path in ['/bank/payment-links','/purchasing/payment-status']:
            self.assertEqual(self.app.test_client().get(path).status_code,403)
            self.assertEqual(self.client.post(path).status_code,405)
    def test_race(self):
        self.store.head_object=lambda **kw:dict(ETag='b')
        with self.assertRaises(ValueError):refresh(self.store)
