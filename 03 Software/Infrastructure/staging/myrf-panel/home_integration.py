"""Integrate My Schedule *inside* the existing RF1W MyRF home.

The source template already contains the role-specific dashboard and the
authoritative RF-One modules list. This patch does NOT replace either.
"""
from pathlib import Path

HOME = Path("/app/RF-One Web/templates/home.html")
MARKER = "<!-- MYRF_SCHEDULE_HOME_INTEGRATED_V2 -->"

LEGACY_TOP_LINK = """<div class="home-stack" aria-label="Personal execution calendar">
  <a class="domain-card domain-card-released" href="{{ url_for('myrf_schedule_home') }}">
    <div class="domain-name">My Schedule</div>
    <div class="domain-description">Schedule your tasks and Training courses; deadlines and completion remain in their original modules.</div>
  </a>
</div>
"""

HEADER_LINK = """    <a class="myrf-action" href="{{ url_for('myrf_schedule_home') }}">My Schedule</a>
"""

PREVIEW = """<!-- MYRF_SCHEDULE_HOME_INTEGRATED_V2 -->
{% if myrf_schedule_count %}
<section class="myrf-panel" aria-label="Personal scheduled work">
  <div class="myrf-section">
    <div class="myrf-headrow">
      <h2>My Schedule · {{ myrf_schedule_count }} assigned</h2>
      <a href="{{ url_for('myrf_schedule_home') }}">View and schedule all</a>
    </div>
    {% for work in myrf_schedule_items %}
    <a class="myrf-task" href="{{ url_for('myrf_schedule_home') }}#{{ work.source|lower }}-{{ work.id }}">
      <span>
        <strong>{{ work.title }}</strong>
        <small>{{ work.source|title }}
          {% if work.scheduled_date %} · Scheduled {{ work.scheduled_date }}{% else %} · Not scheduled{% endif %}
          {% if work.due %} · Due {{ work.due }}{% endif %}
        </small>
      </span>
      <span class="myrf-pill">{{ work.status }}</span>
    </a>
    {% endfor %}
  </div>
</section>
{% endif %}
"""


def integrate(source):
    """Only touch the My Schedule placement and a stable module-list anchor."""
    if MARKER in source:
        return source
    checks = {
        "role home": '<header class="myrf-heading">',
        "role actions": '<div class="myrf-heading-actions">',
        "role body": '</header>\n{% if dashboard.release_only %}',
        "released modules": '<h2 class="myrf-menu-title">RF-One modules</h2>',
        "module ownership": '{% for domain in domains_view %}',
    }
    for name, anchor in checks.items():
        if source.count(anchor) != 1:
            raise RuntimeError("Refusing unexpected MyRF layout: " + name)

    # Remove only the superseded *standalone* card above the user dashboard.
    if source.count(LEGACY_TOP_LINK) != 1:
        raise RuntimeError("The original schedule link changed; refusing ambiguous merge")
    source = source.replace(LEGACY_TOP_LINK, "", 1)
    source = source.replace(
        '<div class="myrf-heading-actions">',
        '<div class="myrf-heading-actions">\n' + HEADER_LINK,
        1,
    )
    source = source.replace(
        '</header>\n{% if dashboard.release_only %}',
        '</header>\n' + PREVIEW + '\n{% if dashboard.release_only %}',
        1,
    )
    source = source.replace(
        '<h2 class="myrf-menu-title">RF-One modules</h2>',
        '<h2 class="myrf-menu-title" id="rfone-modules">RF-One modules</h2>',
        1,
    )
    if source.count('id="rfone-modules"') != 1 or source.count(MARKER) != 1:
        raise RuntimeError("Home module links or schedule preview were not preserved")
    return source


def main():
    if not HOME.is_file():
        raise RuntimeError("MyRF home template unavailable")
    old = HOME.read_text(encoding="utf8")
    updated = integrate(old)
    from jinja2 import Environment
    Environment().parse(updated)
    HOME.write_text(updated, encoding="utf8")
    print("MYRF_HOME_INTEGRATED: role dashboard and module catalogue preserved")


if __name__ == "__main__":
    main()
