from pathlib import Path
for name,code in [('compensation_snapshot_detail','COMPENSATION'),('tips_validation_runs','TIPS')]:
 p=Path('templates/'+name+'.html')
 if not p.exists():continue
 s=p.read_text()
 if '</h1>' in s and '/treasury#' not in s:
  s=s.replace('</h1>', '''</h1>
{% if treasury_module_access is defined and treasury_module_access %}
<a class="btn" href="/treasury#'''+code+'''">RF-Treasury · Review requests</a>
{% endif %}''',1)
  p.write_text(s)
