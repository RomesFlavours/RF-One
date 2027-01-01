import urllib.request as u,urllib.error as e
class Stop(u.HTTPRedirectHandler):
 def redirect_request(self,*args):return None
op=u.build_opener(Stop)
for host,paths in [('ztfr9wqfvq',['/health','/treasury?ap=1&demo=1','/treasury?ap=1&demo=1&view=bank','/treasury?ap=1&demo=1&view=purchasing','/bank']),('q5pnyrdr6h',['/health','/bank/payment-links','/bank/movimenti']),('mcyz6c2vdh',['/health','/purchasing/payment-status','/invoices'])]:
 for path in paths:
  try:r=op.open('https://'+host+'.us-east-1.awsapprunner.com'+path,timeout=16)
  except e.HTTPError as err:r=err
  print('RF',path,r.status,r.headers.get('Location','').split('?')[0][:85])
  if path=='/health':assert r.status==200
  else:assert r.status in [302,303,307,401,403]
