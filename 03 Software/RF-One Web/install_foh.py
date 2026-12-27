from pathlib import Path
import json
from jinja2 import Environment, DictLoader
def patch(file,anchor,replacement):
    p=Path(file)
    t=p.read_text()
    assert t.count(anchor)==1, file
    p.write_text(t.replace(anchor,replacement))
patch('staging_hub.py','SAFE_EXACT.add("/performance")','SAFE_EXACT.update({"/performance","/performance/foh"})')
anchor='register_performance(app, require_login)'
patch('app.py',anchor,anchor+'''

@app.get("/performance/foh")
@require_admin
def foh_reference():
    from pathlib import Path
    import json
    from flask import make_response, render_template
    data=json.loads(Path(__file__).with_name("foh.json").read_text())
    response=make_response(render_template("foh_perf.html",rows=data))
    response.headers["Cache-Control"]="private, no-store"
    return response
''')
patch('templates/performance_control.html','<h2>No controls published yet</h2>\n<p>Performance gauges will appear here as each control goes live.</p>',"""
<h2>FOH Performance</h2>
{% if site=='wp' and start.isoformat()=='2026-12-07' and end.isoformat()=='2026-12-20' %}
<p>Excel snapshot · Guest counts under review</p>
{% else %}
<p>No live data for this selection.</p>
{% endif %}
<p style="margin-top:16px"><a href="/performance/foh">View Winter Park · Dec 7–20, 2026 →</a> · Admin preview</p>
""")
rows=json.loads(Path('foh.json').read_text())
assert len(rows)==76 and rows['82'][1]==70274.98
env=Environment(loader=DictLoader({'base.html':'{% block content %}{% endblock %}'}))
html=env.from_string(Path('templates/foh_perf.html').read_text()).render(rows=rows)
assert html.count('data-split=')==75 and '770,718' in html
env.parse(Path('templates/performance_control.html').read_text())
