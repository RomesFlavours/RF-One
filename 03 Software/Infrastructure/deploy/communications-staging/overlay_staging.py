"""Minimal overlay into the CURRENT staging image; never copies older main app.py.

The staging base image is an independently evolving, production-shaped snapshot.
Patch in the isolated Communications Desk without overwriting concurrent features.
"""
from pathlib import Path

root = Path("/app/RF-One Web")
app_file = root / "app.py"
home_file = root / "templates/home.html"
app_src = app_file.read_text(encoding="utf-8")
home_src = home_file.read_text(encoding="utf-8")

marker = "# RFONE_COMMUNICATIONS_STAGE_UAT_V1"
if marker not in app_src:
    assert "app = Flask(" in app_src, "Unknown RF-One Web application layout"
    assert "load_current_account" in app_src and "SessionFactory" in app_src, "Required auth context unavailable"
    app_src += (
        "\n\n" + marker + "\n"
        "from communications_routes import register_communications_routes\n"
        "register_communications_routes(app, require_login=require_login,\n"
        "    load_current_account=load_current_account, SessionFactory=SessionFactory,\n"
        "    require_csrf=require_csrf)\n"
    )
    app_file.write_text(app_src, encoding="utf-8")

if marker not in home_src:
    panel = """\n{% if account.is_owner or account.is_admin %}
<div class="home-stack" aria-label="Staging communications module">
  <a class="domain-card domain-card-released" href="/communications">
    <div class="domain-name">Communications Desk · STAGING</div>
    <div class="domain-description">One inbox across Google, Yelp, email, messaging and other channels (UAT; connections not active).</div>
  </a>
</div>
{% endif %}\n"""
    anchor = '<h2 class="myrf-menu-title" id="rfone-modules">'
    if anchor in home_src:
        home_src = home_src.replace(anchor, marker + "\n" + panel + "\n" + anchor, 1)
    else:
        assert "{% endblock %}" in home_src, "Unknown RF-One home template"
        idx = home_src.rfind("{% endblock %}")
        home_src = home_src[:idx] + marker + "\n" + panel + "\n" + home_src[idx:]
    home_file.write_text(home_src, encoding="utf-8")
print("COMMUNICATIONS_STAGING_OVERLAY_OK")
