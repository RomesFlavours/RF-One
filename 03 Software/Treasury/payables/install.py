from pathlib import Path
p=Path("treasury_routes.py")
s=p.read_text()
assert 'def treasury_home():' in s and 'import payables' not in s
s=s.replace('import os\n','import os\nimport payables\n',1)
s=s.replace('    @app.get("/treasury")','    @app.route("/treasury",methods=["GET","POST"])')
s=s.replace('            user = _scope(db)','''            user = _scope(db)
            if request.method=="POST":
                require_csrf()
                if request.args.get("ap")!="1":
                    abort(400)
            if request.args.get("ap")=="1":
                return payables.screen(db,user)''',1)
s=s.replace('entries=rows,','entries=rows, ap_access=payables.allowed(user),',1)
assert "payables.screen" in s
p.write_text(s)
p=Path("templates/treasury.html")
s=p.read_text().replace('</h1>','''</h1>
{% if ap_access %}<section class="panel"><h2>Purchasing &amp; Bank</h2>
<a href="/treasury?ap=1">Supplier payments and reconciliation</a> &nbsp; · &nbsp;
<a href="/treasury?ap=1&amp;demo=1">WP / MD test</a></section>{% endif %}''',1)
p.write_text(s)
p=Path('staging_guard.py')
p.write_text(p.read_text()+'''
_before_ap=allowed_path
def allowed_path(path,method):
    if path=='/treasury' and method=='POST':
        return _before_ap('/treasury','GET')
    return _before_ap(path,method)
''')
