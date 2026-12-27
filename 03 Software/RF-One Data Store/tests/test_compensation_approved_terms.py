from rfone_data_store.payroll_calculation import terms_ai as s
from decimal import Decimal
import unittest
class Rules(unittest.TestCase):
    def test_interpret(self):
        ans=s.interpret('Give $50 to employee 7 each payroll period',[{'id':7,'name':'A'}],lambda p:{'status':'OK','name':'Test','spec':{'kind':'FIXED','value':'50','employee_ids':[7]}})
        self.assertEqual(ans['spec']['value'],'50')
        with self.assertRaises(ValueError):s.validate(ans['spec'],[8])
    def test_invalid(self):
        for spec in ({'kind':'FIXED','value':'NaN','employee_ids':[7]}, {'kind':'FIXED','value':'12.123','employee_ids':[7]}, {'kind':'NET_SALES_PERCENT','value':'101','employee_ids':[7]}, {'kind':'FIXED','value':'2','employee_ids':[7,7]}):
            with self.assertRaises(ValueError):s.validate(spec)
    def test_kitchen(self):
        spec=s.validate(s.kitchen.INITIAL)
        self.assertEqual(spec['sales_percent'],'16')
        result=s.kitchen.calculate(spec,{'net_cents':100000,'rows':[{'employee_id':7,'role':'head_chef','hours':'10','wage_cents':10000}]})
        self.assertEqual(result['pool_cents'],6000)
        self.assertEqual(result['rows'][0]['bonus_cents'],3000)
if __name__=='__main__':unittest.main()
