"""Patch only the Home's Management action grid on the deployed Web image.

Refuse to change an unexpected template, to avoid overwriting concurrent
production features. The operation is idempotent for later tagged builds.
"""
from pathlib import Path
p=Path("/app/RF-One Web/templates/home.html")
s=p.read_text(encoding="utf-8")
new='    <a class="myrf-action" href="{{ url_for(\'rf_shift\') }}"><strong>Shift</strong><span>Staff planning, Gantt and weekly landscape print.</span></a>'
if 'href="{{ url_for(\'rf_shift\') }}"' in s:
    print("Home Shift entry already present")
else:
    anchor='    <a class="myrf-action" href="{{ url_for(\'management_decisions\',control_view=dashboard.control) }}"><strong>Decision Log</strong><span>Record decisions and check outcomes.</span></a>'
    if s.count(anchor)!=1:
        raise RuntimeError("Home Management action anchor changed; refusing release")
    s=s.replace(anchor,anchor+"\n"+new)
    p.write_text(s,encoding="utf-8")
print("SHIFT_HOME_PATCHED")
