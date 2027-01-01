"""Non-destructive production image overlay for RF Communications Desk.

This patch is appended to the EXACT image currently running rfone-web.
It does not rebuild RF-One from an older Git tree or enable anonymous preview.
Only owner/admin authenticated users may access the new module.
"""
from pathlib import Path

root=Path("/app/RF-One Web")
app=root/"app.py"
home=root/"templates/home.html"

assert app.is_file() and home.is_file(), "Production image layout did not match"
app_src=app.read_text(encoding="utf-8")
home_src=home.read_text(encoding="utf-8")
assert "require_login" in app_src and "load_current_account" in app_src and "SessionFactory" in app_src
assert "app = Flask" in app_src and "render_template" in app_src
assert 'RFONE_COMMUNICATIONS_PRODUCTION_ENABLED' not in app_src, "Review existing Communications registration before release"
marker="# RFONE_COMMUNICATIONS_AUTH_PRODUCTION_V1_20270101"

if marker not in app_src:
    app_src+= (
        "\n\n"+marker+"\n"
        "from communications_routes import register_communications_routes\n"
        "register_communications_routes(app, require_login=require_login,\n"
        "    load_current_account=load_current_account, SessionFactory=SessionFactory,\n"
        "    require_csrf=require_csrf)\n"
    )
    app.write_text(app_src,encoding="utf-8")

if marker not in home_src:
    panel = """
{% if account.is_owner or account.is_admin %}
<section class="home-stack" aria-label="Communications Desk">
  <a class="domain-card domain-card-released" href="/communications">
    <div class="domain-name">Communications Desk</div>
    <div class="domain-description">Guest reviews, AI analysis, Kitchen/Registry references, manual inbox and history.</div>
  </a>
</section>
{% endif %}
"""
    anchor='<h2 class="myrf-menu-title" id="rfone-modules">'
    if anchor in home_src:
        home_src=home_src.replace(anchor,marker+"\n"+panel+"\n"+anchor,1)
    elif "{% endblock %}" in home_src:
        idx=home_src.rfind("{% endblock %}")
        home_src=home_src[:idx]+marker+"\n"+panel+"\n"+home_src[idx:]
    else:
        raise RuntimeError("Production home layout is not supported")
    home.write_text(home_src,encoding="utf-8")
print("COMMUNICATIONS_PRODUCTION_OVERLAY_OK")
