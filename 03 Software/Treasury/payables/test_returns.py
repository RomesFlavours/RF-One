import unittest,copy,time
from flask import Flask
from werkzeug.datastructures import MultiDict
from jinja2 import StrictUndefined
from payables import build,example,operate,start,today
from returns import project,render_view

class ReturnTest(unittest.TestCase):
    def setUp(self):
        self.rows,self.bank=example()
        self.state=start()
        self.refresh()
    def refresh(self):
        self.data=build(self.rows,self.bank+self.state['tests'],self.state)
        views=project(self.data,self.bank+self.state['tests'],self.state,time.time())
        self.pur,self.book=views['purchasing'],views['bank']
        self.inv=self.pur['invoices']
        self.mov=self.book['movements']
    def op(self,op,**kw):
        operate(self.state,self.data,MultiDict(dict(op=op,**kw)),11,True)
        self.refresh()
    def authorize(self,**values):
        args=dict(day=str(today()),inv=list(values))
        for uid,amt in values.items():
            args['ver_'+uid]='1'
            args['amt_'+uid]=str(amt)
        self.op('authorize',**args)
    def pay(self,order):
        self.op('post_test',order=order['id'])
    def test_two_companies_and_four_invoices(self):
        self.authorize(**{'WP-1':120,'WP-2':60,'MD-1':100,'MD-2':80})
        self.assertEqual(len(self.book['pending']),2)
        self.assertFalse(self.inv['WP-1']['movements'])
        self.assertEqual(self.inv['WP-1']['balance'],12000)
        for o in self.state['orders']:
            self.pay(o)
            m=self.mov[o['bank']]
            self.assertEqual(m['order'],o['id'])
            self.assertEqual(m['amount'],18000)
            self.assertEqual(len(m['allocations']),2)
            for part in m['allocations']:
                self.assertEqual(part['id'][:2],o['company'])
                self.assertEqual(self.inv[part['id']]['movements'][0]['order'],o['id'])
        self.assertEqual([self.inv[i]['balance'] for i in ['WP-1','WP-2','MD-1','MD-2']],[0,2000,2000,0])
        self.assertEqual(len(self.book['pending']),0)
        old=copy.deepcopy(self.mov)
        self.refresh()
        self.assertEqual(old,self.mov)
    def test_card_then_order(self):
        for site in ('WP','MD'):
            uid=site+'-7'
            self.assertEqual(self.inv[uid]['balance'],5000)
            self.assertIsNone(self.mov['TEST-'+uid]['order'])
            self.authorize(**{uid:50})
            self.assertEqual(self.inv[uid]['balance'],5000)
            self.assertEqual(self.inv[uid]['reserved'],5000)
            self.assertEqual(self.inv[uid]['paid'],2600)
            self.pay(self.state['orders'][-1])
            self.assertEqual(self.inv[uid]['balance'],0)
            self.assertEqual(len(self.inv[uid]['movements']),2)
            self.assertEqual(self.inv[uid]['status'],'PAID')
    def test_review(self):
        for site in ('WP','MD'):
            uid=site+'-8'
            self.assertEqual(self.inv[uid]['status'],'BANK REVIEW')
            self.assertEqual(self.inv[uid]['paid'],0)
            self.op('match',uid=uid,movement='TEST-'+uid,reason='confirmed')
            self.assertEqual(self.inv[uid]['paid'],4200)
    def test_withdrawn_and_wrong_company(self):
        self.authorize(**{'MD-1':100})
        o=self.state['orders'][0]
        self.pay(o)
        mid=o['bank']
        self.state['tests'][0]['company']='unrelated'
        self.refresh()
        self.assertNotIn(mid,self.mov)
        self.assertEqual(self.inv['MD-1']['status'],'REVIEW')
        self.assertEqual(self.inv['MD-1']['balance'],12000)
        self.assertIsNone(self.inv['MD-1']['orders'][0]['movement'])
        self.assertFalse(self.data['MD-1']['ready'])
    def test_suspended_and_return(self):
        for site in ('WP','MD'):
            self.op('suspend',uid=site+'-1',reason='hold')
            self.op('return',uid=site+'-2',reason='receiving')
            self.assertEqual(self.inv[site+'-1']['status'],'SUSPENDED')
            self.assertEqual(self.inv[site+'-2']['status'],'RETURNED')
    def test_absent_total(self):
        self.rows[2]['total']=None
        self.refresh()
        self.assertIsNone(self.inv['WP-3']['balance'])
    def test_unbalanced(self):
        self.authorize(**{'MD-1':20})
        self.state['orders'][0]['total']+=1
        with self.assertRaises(ValueError):self.refresh()
    def test_ui_and_stale_data(self):
        app=Flask(__name__,template_folder='.')
        app.jinja_env.undefined=StrictUndefined
        self.authorize(**{'WP-1':30,'WP-2':50})
        self.pay(self.state['orders'][0])
        mid=self.state['orders'][0]['bank']
        with app.test_request_context():
            p=render_view('purchasing',self.pur,'WP-1').get_data(as_text=True)
            self.assertIn('$90.00',p)
            self.assertIn(mid,p)
            self.assertNotIn('MD-1',p)
            b=render_view('bank',self.book,mid).get_data(as_text=True)
            self.assertIn('WP-1',b)
            self.assertIn('WP-2',b)
            self.assertNotIn('MD-1',b)
            self.assertIn('Direct payment',render_view('bank',self.book).get_data(as_text=True))
            self.assertIn('No confirmed',render_view('bank',self.book,'unknown').get_data(as_text=True))
            with self.assertRaises(ValueError):render_view('bank',dict(self.book,at=0))
if __name__=='__main__':unittest.main()
