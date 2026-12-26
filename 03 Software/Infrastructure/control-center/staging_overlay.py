"""Apply RF-One Control Center to the *existing* RF1W staging container.

This additive overlay MUST NOT copy app.py or home.html from Git main:
the staging image contains newer parallel-world functionality.
"""
from pathlib import Path

ROOT = Path("/app/RF-One Web")
APP = ROOT / "app.py"
HOME = ROOT / "templates" / "home.html"
REGISTER = """
# RF1W Control Center; additive only. Production RF-One is not affected.
from control_center_routes import register_control_center_routes
register_control_center_routes(app, require_login=require_login, SessionFactory=SessionFactory, load_current_account=load_current_account, require_csrf=require_csrf)
"""
LINK = """{% if account.is_owner %}
<div class="home-stack" aria-label="RF-One project oversight">
  <a class="domain-card domain-card-released" href="{{ url_for('control_center_home') }}">
    <div class="domain-name">RF-One Control Center</div>
    <div class="domain-description">Project inventory, release evidence, dependencies and audit findings.</div>
  </a>
</div>
{% endif %}
"""


def main():
    if not APP.is_file() or not HOME.is_file():
        raise RuntimeError("Unknown RF1W staging image layout; refusing overlay")
    app = APP.read_text(encoding="utf-8")
    legacy = "register_control_center_routes(app, require_admin=require_admin, require_csrf=require_csrf)"
    if legacy in app:
        if not all(k in app for k in ("require_login", "SessionFactory", "load_current_account")):
            raise RuntimeError("Missing owner authentication helpers")
        app = app.replace(legacy, REGISTER.strip().splitlines()[-1])
        APP.write_text(app, encoding="utf-8")
    if "register_control_center_routes(app," not in app:
        if "def home():" not in app or "require_admin" not in app:
            raise RuntimeError("Unknown RF1W route authorization; refusing overlay")
        APP.write_text(app + "\n\n" + REGISTER, encoding="utf-8")
    source = APP.read_text(encoding="utf-8")
    if source.count(REGISTER.strip().splitlines()[-1]) != 1:
        raise RuntimeError("Unexpected Owner registration")
    compile(source, "app.py", "exec")
    home = HOME.read_text(encoding="utf-8")
    if "url_for('control_center_home')" not in home:
        anchor = "{% block content %}"
        if home.count(anchor) != 1:
            raise RuntimeError("Unknown Home template; refusing overlay")
        HOME.write_text(home.replace(anchor, anchor + "\n" + LINK, 1), encoding="utf-8")
    else:
        import re
        home = re.sub(r"""<a\b[^>]*url_for\('control_center_home'\)[^>]*>.*?</a>""",
                      lambda m: "{% if account.is_owner %}" + m.group() + "{% endif %}",
                      home, flags=re.S)
        HOME.write_text(home, encoding="utf-8")
    print("CONTROL_CENTER_OVERLAY_OK: only additive routes/home and new isolated files")


if __name__ == "__main__":
    main()
