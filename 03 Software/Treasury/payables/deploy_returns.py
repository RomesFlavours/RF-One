"""Patch a copy of each running staging image. Fail on unrecognized layouts."""
from pathlib import Path
import sys,re,ast
service=sys.argv[1]
if service=='world':
    p=Path('app.py')
    src=p.read_text()
    assert 'register_treasury_routes' in src and 'SessionFactory' in src and 'boot_returns' not in src
    p.write_text(src+'\nfrom export_ledger import boot as boot_returns\nboot_returns(SessionFactory,app.logger)\n')
elif service=='purchasing':
    p=Path('app.py')
    src=p.read_text()
    assert src.count('\n    return app\n')==1 and 'def secure(' in src
    p.write_text(src.replace('\n    return app\n','''
    from native_returns import mount
    mount(app,'purchasing',lambda: session.get("auth")=="owner")
    return app
'''))
    t=Path("templates/invoices.html")
    h=t.read_text()
    match=re.search(r'{%\s*for (\w+) in invoices\s*%}',h)
    assert match
    var=match.group(1)
    h=h.replace('</h1>','</h1><p><a href="/purchasing/payment-status">Payment status and balances</a></p>',1)
    h=h.replace('<th>Acquired</th>','<th>Payment / balance</th><th>Acquired</th>',1)
    h,n=re.subn(r'({%\s*for \w+ in invoices\s*%}.*?<tr[^>]*>)',lambda m:m[1]+'<td>{{ rf_purchasing_payment('+var+'.id,'+var+'.version) }}</td>',h,count=1,flags=re.S)
    assert n
    t.write_text(h)
    t=Path("templates/review.html")
    t.write_text(t.read_text().replace('</h1>','</h1><p>Payment · {{ rf_purchasing_payment(invoice.id,invoice.version) }}</p>',1))
elif service=='bank':
    p=Path('staging_bank_server.py')
    src=p.read_text()
    assert src.count('\n    return app\n')==1 and 'def staging_boundary' in src
    p.write_text(src.replace('\n    return app\n','''
    from native_returns import mount
    def can_view_payment_links():
        from flask import g
        if not hasattr(g,"rf_return_access"):
            with SessionFactory() as db:
                viewer=auth.load_current_account(db)
                g.rf_return_access=bool(viewer and viewer.username==allowed_username and viewer.status=="ACTIVE")
        return g.rf_return_access
    mount(app,"bank",can_view_payment_links)
    return app
'''))
else:raise ValueError(service)
ast.parse(p.read_text())
