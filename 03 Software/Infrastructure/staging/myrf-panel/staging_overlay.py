"""Add the standalone MyRF schedule to the *current* RF1W staging image.

Does not copy any base modules (Registry/Training/Projects/Management) from Git.
Refuses unexpected layouts, and never targets the production image.
"""
from pathlib import Path

ROOT = Path("/app/RF-One Web")
APP = ROOT / "app.py"
HOME = ROOT / "templates" / "home.html"
GUARD = ROOT / "staging_guard.py"
REGISTER = """
# Independent MyRF scheduling view for RF1W staging (no edits to source modules).
from myrf_schedule_panel import register_myrf_schedule_panel
register_myrf_schedule_panel(app, session_factory=SessionFactory,
    require_login=require_login, load_current_account=load_current_account,
    require_csrf=require_csrf)
"""
LINK = """<div class="home-stack" aria-label="Personal execution calendar">
  <a class="domain-card domain-card-released" href="{{ url_for('myrf_schedule_home') }}">
    <div class="domain-name">My Schedule</div>
    <div class="domain-description">Schedule your tasks and Training courses; deadlines and completion remain in their original modules.</div>
  </a>
</div>
"""


def patch_app(source):
    if "register_myrf_schedule_panel(app," in source:
        return source
    for required in ("def home():", "SessionFactory", "require_login", "load_current_account", "require_csrf"):
        if required not in source:
            raise RuntimeError("Unknown RF1W staging app layout: " + required)
    anchor = '\nif __name__ == "__main__":'
    if source.count(anchor) == 1:
        return source.replace(anchor, "\n" + REGISTER + anchor, 1)
    # Gunicorn imports app.py; an appended registration is also supported.
    return source + "\n" + REGISTER


def patch_home(source):
    if "url_for('myrf_schedule_home')" in source:
        return source
    anchor = "{% block content %}"
    if source.count(anchor) != 1:
        raise RuntimeError("Unknown RF1W home layout: missing content block")
    return source.replace(anchor, anchor + "\n" + LINK, 1)


def main():
    if not APP.is_file() or not HOME.is_file() or not GUARD.is_file():
        raise RuntimeError("Unknown RF1W staging image layout")
    original_app = APP.read_text(encoding="utf8")
    original_home = HOME.read_text(encoding="utf8")
    updated_app = patch_app(original_app)
    updated_home = patch_home(original_home)
    compile(updated_app, str(APP), "exec")
    from jinja2 import Environment
    Environment().parse(updated_home)
    # Only this exact endpoint; all other staging fail-closed paths remain unchanged.
    old_guard = GUARD.read_text(encoding="utf8")
    allowance = 'SAFE_EXACT.add("/myrf/schedule")'
    if allowance in old_guard:
        new_guard = old_guard
    else:
        if "def allowed_path(path, method):" not in old_guard or "SAFE_EXACT" not in old_guard:
            raise RuntimeError("Unknown staging allowlist; refusing broad permission change")
        new_guard = old_guard + "\n# Private, authenticated MyRF schedule endpoint only.\n" + allowance + "\n"
    compile(new_guard, str(GUARD), "exec")
    APP.write_text(updated_app, encoding="utf8")
    HOME.write_text(updated_home, encoding="utf8")
    GUARD.write_text(new_guard, encoding="utf8")
    print("MYRF_SCHEDULE_STAGING_OVERLAY_OK: exact path allowlisted only")


if __name__ == "__main__":
    main()
