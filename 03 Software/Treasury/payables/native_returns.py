"""Read-only components for authenticated staging views. Never emit financial data on a public route."""
from flask import abort,request,make_response
from markupsafe import Markup,escape
from returns import render_view
import json,time,os
from urllib.parse import urlencode

BUCKET='rfone-staging-build-418674484214-us-east-1'
PREFIX='treasury-uat/returns/'
def read(module):
    import boto3
    from botocore.config import Config
    if module not in ('purchasing','bank'):raise ValueError()
    if module=='bank' and os.getenv('BANK_STAGING_STATE_KEY')!='bank-uat/private/state.sqlite3':
        raise RuntimeError('Wrong Bank environment')
    if module=='purchasing' and os.getenv('PURCHASING_TABLE')!='rfone-purchasing-standalone-staging':
        raise RuntimeError('Wrong Purchasing environment')
    s=boto3.client('s3',region_name='us-east-1',config=Config(connect_timeout=2,read_timeout=4,retries={'max_attempts':1}))
    result=json.loads(s.get_object(Bucket=BUCKET,Key=PREFIX+module+'.json')['Body'].read())
    if result.get('module')!=module or result.get('demo') is not False or not -30<=time.time()-result['at']<=900:
        raise ValueError('Return snapshot unavailable')
    return result

def mount(app,module,authorized,loader=read):
    """authorized() must check the host's active session and financial view permission."""
    if module not in ('purchasing','bank'):raise ValueError()
    from jinja2 import ChoiceLoader, FileSystemLoader
    from pathlib import Path
    app.jinja_loader=ChoiceLoader([app.jinja_loader,FileSystemLoader(str(Path(__file__).parent/'templates'))])
    path='/bank/payment-links'  if module=='bank' else '/purchasing/payment-status'
    is_bank=module=='bank'
    def snapshot():
        from flask import g
        attr='_rf_returns_'+module
        if not hasattr(g,attr):
            try:
                value=loader(module)
                if value.get('demo') is not False or value.get('module')!=module or not -30<=time.time()-value['at']<=900:
                    value=None
            except Exception:
                value=None
            setattr(g,attr,value)
        return getattr(g,attr)
    def page():
        if not authorized():abort(403)
        data=snapshot()
        if data is None:return make_response('Payment status unavailable. Refresh after the next sync.',503,{'Cache-Control':'no-store'})
        return render_view(module,data,request.args.get('record'),world=False)
    app.add_url_rule(path,endpoint='rf_'+module+'_payments',view_func=page,methods=['GET'])
    def badge(record,version=None):
        if not authorized():return ''
        data=snapshot()
        if data is None:return 'Payment data unavailable'
        row=data['movements' if is_bank else 'invoices'].get(str(record))
        if not row:return 'No confirmed link' if is_bank else 'Awaiting sync'
        if is_bank:
            caption=('Order '+row['order'] if row['order'] else 'Direct payment')+' · '+str(len(row['allocations']))+' invoice(s)'
        else:
            if version is not None and str(version)!=str(row['version']):return 'Awaiting invoice update'
            caption=row['status']+' · '+('Balance not verified' if row['balance'] is None else 'Due $%.2f'%(row['balance']/100))
        return Markup('<a class="rf-payment" href="{}?{}">{}</a>').format(path,urlencode({'record':str(record)}),escape(caption))
    app.jinja_env.globals['rf_'+module+'_payment']=badge
    if is_bank:
        @app.after_request
        def link_from_bank(resp):
            if (request.path not in ('/bank/movimenti','/bank/review') or request.method!='GET'
                or resp.status_code!=200 or resp.mimetype!='text/html' or resp.direct_passthrough
                or resp.headers.get('Content-Encoding') or not authorized()):
                return resp
            import re
            html=resp.get_data(as_text=True)
            nav='<div style="padding:10px 16px;background:#ecf4fa"><a href="/bank/payment-links">Treasury · Payment orders and invoices</a></div>'
            html=re.sub(r'(<body\b[^>]*>)',lambda m:m[1]+nav,html,count=1,flags=re.I)
            def inline(m):
                return m[0]+'<div>'+str(escape(badge(m[1])))+'</div>'
            html=re.sub(r'<tr\b[^>]*data-(?:transaction|movement|tx)-id="([0-9]+)"[^>]*>\s*<td\b[^>]*>',inline,html)
            resp.set_data(html)
            return resp
    return path
