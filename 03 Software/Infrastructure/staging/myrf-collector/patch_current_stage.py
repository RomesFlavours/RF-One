"""Overlay an Operational Inbox on the *currently deployed* RF1W stage.

No domain model, business service, database migration, Bank/Purchasing
standalone app, or existing MyRF schedule is replaced.
"""
from pathlib import Path

ROOT = Path("/app/RF-One Web")
APP = ROOT / "app.py"
GUARD = ROOT / "staging_guard.py"
HOME = ROOT / "templates/home.html"
BRIEF = ROOT / "templates/management_brief.html"
MARKER = "<!-- MYRF_COLLECTOR_20261227 -->"

APP_REGISTER = '''
# MyRF source collector: read-only state and preexisting routed Attention.
from myrf_operational_collector import register_operational_collector
register_operational_collector(app, session_factory=SessionFactory,
    require_login=require_login, load_current_account=load_current_account)
from myrf_source_followup import register_source_followup
register_source_followup(app, session_factory=SessionFactory,
    require_login=require_login, load_current_account=load_current_account,
    require_csrf=require_csrf)
'''

HOME_SECTION = '''<!-- MYRF_COLLECTOR_20261227 -->
<section class="myrf-panel" aria-label="Cross-module operational inbox">
  <div class="myrf-section">
    <div class="myrf-headrow">
      <h2>Operational Inbox</h2>
      <a href="{{ url_for('myrf_operations_home') }}">View connected sources and work</a>
    </div>
    {% if myrf_routed_alert_count %}
      <p><strong>{{ myrf_routed_alert_count }}</strong> open Attention Items routed to you by Organization.</p>
    {% else %}
      <p class="myrf-muted">No open Attention Items are currently routed to you.</p>
    {% endif %}
    {% if myrf_owner_review %}
      <p><strong>{{ myrf_owner_review.local_indicators }}</strong> review indicators in accessible shared-domain tables. Some modules use a separate application and are not synchronized here.</p>
      {% if myrf_owner_review.unrouted_attention %}
        <p><strong>{{ myrf_owner_review.unrouted_attention }}</strong> open Attention Items lack a confirmed responsible person.</p>
      {% endif %}
      <p class="myrf-muted">Source review cases are not personal assignments until the responsible module or Management makes the assignment.</p>
    {% endif %}
  </div>
</section>
'''

BRIEF_SECTION = '''<!-- MYRF_COLLECTOR_20261227 -->
{% if myrf_owner_review and control_view %}
<section class="myrf-panel" aria-label="Cross-module exceptions to review">
  <h2>Source review · Owner</h2>
  <p><strong>{{ myrf_owner_review.local_indicators }}</strong> indicators from accessible shared-domain records.
    This count does not certify the separate Bank/Purchasing/Selection/Tips services are synchronized.</p>
  {% if myrf_owner_review.unrouted_attention %}
    <p><strong>{{ myrf_owner_review.unrouted_attention }}</strong> open Attention Items have no confirmed recipient.</p>
  {% endif %}
  <p><a href="{{ url_for('myrf_operations_home') }}">Review operational sources and missing connections</a></p>
</section>
{% endif %}
'''


def exactly(text, old, replacement, label):
    if text.count(old) != 1:
        raise RuntimeError(f"RF1W staging changed ({label}): {text.count(old)} anchors")
    return text.replace(old, replacement, 1)


def patch_app(text):
    if "register_source_followup(app," in text:
        return text
    if "register_operational_collector(app," in text:
        return text + "\n" + '''
from myrf_source_followup import register_source_followup
register_source_followup(app, session_factory=SessionFactory,
    require_login=require_login, load_current_account=load_current_account,
    require_csrf=require_csrf)
'''
    if "register_myrf_schedule_panel(app," not in text:
        raise RuntimeError("Missing the current MyRF schedule registration")
    return text + "\n" + APP_REGISTER


def patch_guard(text):
    flag='SAFE_EXACT.add("/myrf/operations")'
    if flag in text and 'SAFE_EXACT.add("/myrf/operations/assign")' in text:
        return text
    if "def allowed_path(path, method)" not in text or "SAFE_EXACT" not in text:
        raise RuntimeError("Unexpected stage access guard")
    return (text + "\n# MyRF Operations Inbox, and explicit Owner-only follow-up form.\n"
            + flag + "\n"
            + 'SAFE_EXACT.add("/myrf/operations/assign")' + "\n")


def patch_home(text):
    if MARKER in text:
        return text
    return exactly(text, "<!-- MYRF_FLOW_FIRST_V1_20261227 -->",
                   HOME_SECTION + "\n<!-- MYRF_FLOW_FIRST_V1_20261227 -->",
                   "MyRF Home")


def patch_brief(text):
    if MARKER in text:
        return text
    return exactly(text, "<!-- MYRF_FLOW_FIRST_V1_20261227 -->",
                   BRIEF_SECTION + "\n<!-- MYRF_FLOW_FIRST_V1_20261227 -->",
                   "Management Daily Brief")


def main():
    files=(APP,GUARD,HOME,BRIEF)
    missing=[str(x) for x in files if not x.is_file()]
    if missing:raise RuntimeError("Unknown staging image layout: "+",".join(missing))
    old={x:x.read_text(encoding="utf8") for x in files}
    new={APP:patch_app(old[APP]), GUARD:patch_guard(old[GUARD]),
         HOME:patch_home(old[HOME]), BRIEF:patch_brief(old[BRIEF])}
    from jinja2 import Environment
    for file in (HOME,BRIEF):
        Environment().parse(new[file])
    compile(new[APP],str(APP),"exec")
    compile(new[GUARD],str(GUARD),"exec")
    for file,body in new.items():
        file.write_text(body, encoding="utf8")
    print("MYRF_OPERATIONAL_COLLECTOR_OVERLAY_OK")


if __name__=="__main__":
    main()
