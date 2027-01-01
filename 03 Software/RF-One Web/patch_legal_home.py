"""Remove only the old standalone Workweek navigation from existing Home.

The live production base includes modules that might not yet be in main;
patching in place avoids replacing their Home template with an older copy.
"""
from pathlib import Path
p=Path("/app/RF-One Web/templates/home.html")
text=p.read_text(encoding="utf-8")
old='''    {% if account.is_admin %}
      <a class="home-row" href="{{ url_for('admin_workweek') }}"><strong>Workweek</strong> &mdash; The day each Restaurant's Workweek starts.</a>
    {% endif %}'''
if old in text:
    text=text.replace(old,"",1)
elif "admin_workweek" in text:
    raise RuntimeError("Unrecognized Workweek link in live Home. Refuse modification.")
p.write_text(text,encoding="utf-8")
