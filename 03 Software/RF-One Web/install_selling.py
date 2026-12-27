from pathlib import Path
from jinja2 import Environment
def patch(path,anchor,value):
    p=Path(path)
    t=p.read_text()
    assert t.count(anchor)==1,path
    p.write_text(t.replace(anchor,value))
patch("app.py","register_performance(app, require_login)","""register_performance(app, require_login)
from selling_routes import register_selling
register_selling(app,SessionFactory,require_admin,require_csrf,current_account_id)""")
patch("staging_hub.py","SAFE_EXACT.update({\"/performance\",\"/performance/foh\"})","""SAFE_EXACT.update({"/performance","/performance/foh","/performance/selling"})""")
patch("templates/performance_control.html","<h2>FOH Performance</h2>",'''<h2>Selling · Clover</h2>
{% if selling_cards is defined %}
<div style="display:flex;flex-wrap:wrap;justify-content:center;gap:18px">
{% for k,name,h,t,auto in selling_cards(site,start,end) %}
<a style="padding:14px;background:white;border-radius:12px;text-decoration:none" href="/performance/selling?site={{k}}&shift={{h}}&start={{start}}&end={{end}}">{{name}} · {{h}}<br>
<svg width="158" height="100" viewBox="0 0 160 100" role="img" aria-label="Selling index {{('%.1f'|format(t.score) if t.score is not none else '—')}}">
<path d="M12 80 A68 68 0 0 1 148 80" stroke="#e1ebe7" stroke-width="12" fill="none"/>
{% if t.score is not none %}<path d="M12 80 A68 68 0 0 1 148 80" stroke="#167565" stroke-width="12" pathLength="200" stroke-dasharray="{{t.score}} 200" fill="none"/>{% endif %}
<text x="80" y="73" text-anchor="middle" font-size="24">{{('%.1f'|format(t.score) if t.score is not none else '—')}}</text><text x="80" y="96" text-anchor="middle">Selling · 100 target</text></svg><br>
{{t.orders|int}} orders · {{t.coverage|int}}% covered<br>{{'Period average = 100' if auto else 'Custom targets'}}</a>
{% else %}<p>No Clover orders in this period.</p>{% endfor %}</div>{% endif %}
<p><a href="/performance/selling?site={{site}}&start={{start}}&end={{end}}">Open selected period →</a> · <a href="/performance/selling">Latest 28 days & KPI rules →</a></p>
<hr style="margin:28px auto;width:70%;border:1px solid #dde6df"><h2>FOH Performance · Excel reference</h2>''')
for name in ['selling','performance_control']:
    Environment().parse(Path('templates/'+name+'.html').read_text())
