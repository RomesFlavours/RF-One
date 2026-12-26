"""Production-only additive overlay over the EXACT pinned rfone-web image.

Must not copy the RF1W staging app, database, environment, auth or service files.
Only appending a route registration and owner-only Home navigation is permitted.
"""
from pathlib import Path

ROOT = Path("/app/RF-One Web")
APP = ROOT / "app.py"
HOME = ROOT / "templates" / "home.html"

REGISTER = """
# RF-One Control Center: Owner-only, read-only project oversight.
from control_center_routes import register_control_center_routes
register_control_center_routes(
    app, require_login=require_login, SessionFactory=SessionFactory,
    load_current_account=load_current_account, require_csrf=require_csrf,
)
"""

OWNER_LINK = """{% if account.is_owner %}
<div class="home-stack" aria-label="Owner project oversight">
  <a class="domain-card domain-card-released" href="{{ url_for('control_center_home') }}">
    <div class="domain-name">RF-One Control Center</div>
    <div class="domain-description">Project status, dependencies, GitHub and AWS evidence.</div>
  </a>
</div>
{% endif %}
"""


def main():
    if not APP.is_file() or not HOME.is_file():
        raise RuntimeError("Unexpected production layout; refusing release.")
    source = APP.read_text(encoding="utf-8")
    if "register_control_center_routes(" in source:
        raise RuntimeError("Control Center already present; refusing duplicate.")
    expected = ("def home():", "SessionFactory", "load_current_account",
                "require_login", "require_csrf")
    if not all(marker in source for marker in expected):
        raise RuntimeError("Expected production account/auth lifecycle missing.")
    template = HOME.read_text(encoding="utf-8")
    anchor = "<h2>MyRFOne</h2>"
    if template.count(anchor) != 1 or "control_center_home" in template:
        raise RuntimeError("Production Home differs from reviewed baseline.")
    APP.write_text(source + "\n\n" + REGISTER, encoding="utf-8")
    HOME.write_text(template.replace(anchor, anchor + "\n" + OWNER_LINK, 1),
                    encoding="utf-8")
    print("PRODUCTION_OWNER_CONTROL_CENTER_OVERLAY: ONLY app registration and Owner Home link")


if __name__ == "__main__":
    main()
