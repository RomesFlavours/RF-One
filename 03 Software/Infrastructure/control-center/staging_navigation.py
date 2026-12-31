from pathlib import Path
def change(filename,edits):
 p=Path(filename)
 s=p.read_text()
 for before,after in edits:
  assert s.count(before)==1,(filename,before,s.count(before))
  s=s.replace(before,after)
 p.write_text(s)
change('static/mob/sign.js',[(f"location.replace('{path}')",f"location.replace(location.pathname==='/login' && new URLSearchParams(location.search).get('next')==='/admin/control-center' ? '/admin/control-center'+(location.hash==='#flussi'?'#flussi':location.hash==='#mobile-matrix'?'#mobile-matrix':'') : '{path}')") for path in ['/','/?enroll=1']])
change('templates/base.html',[('sign.js?v=mailb1','sign.js?v=cc31')])
change('templates/mobile_home.html', [('''<a class="rfmatrix" href="{{ url_for('control_center_home') }}#mobile-matrix">''','''<a class="rfmatrix" href="{{ url_for('control_center_home') }}">RF-One Control Center ↗</a> <a class="rfmatrix" href="{{ url_for('control_center_home') }}#mobile-matrix">''')])
