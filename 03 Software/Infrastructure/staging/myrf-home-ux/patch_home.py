"""MyRF Home UX — consolidate accumulated shortcuts into one coherent workspace.

Overlay only the currently running RF1W staging HTML/CSS. No changes to
source business logic, Registry, module authentication, data or schemas.
Fail closed when template anchors differ from the audited RF1W base.
"""
from pathlib import Path

from jinja2 import Environment

ROOT=Path("/app/RF-One Web")
HOME=ROOT/"templates/home.html"
MARKER="<!-- MYRF_HOME_UX_REDESIGN_20261227 -->"

HERO='''{% block content %}
<div class="rf-home-shell">
<!-- MYRF_HOME_UX_REDESIGN_20261227 -->
<header class="rf-home-hero" aria-label="MyRF personal workspace" id="myrf-top">
  <div class="rf-home-hero-top">
    <span class="rf-home-brand">ROME'S FLAVOURS <span class="rf-home-brand-divider">/</span> RF-ONE</span>
    <span class="rf-home-environment">RF1W · STAGING</span>
  </div>
  <div class="rf-home-headline">
    <div class="rf-home-identity">
      <p class="rf-home-eyebrow">Il tuo pannello operativo</p>
      <h1>MyRF <span>{{ dashboard.profile }}</span></h1>
      <p class="rf-home-welcome">{{ account.display_name }} <span aria-hidden="true">·</span> {{ dashboard.today.strftime('%A, %B %d, %Y') }}</p>
    </div>
    <div class="rf-home-header-actions">
      <a class="rf-home-primary-link" href="{{ url_for('myrf_schedule_home') }}">My Schedule <span aria-hidden="true">↗</span></a>
      {% include '_how_works.html' %}
      <form class="rf-home-logout" method="post" action="{{ url_for('logout') }}">
        <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
        <button type="submit">Log out</button>
      </form>
    </div>
  </div>
  <nav class="rf-home-jumplinks" aria-label="Sezioni MyRF">
    <a href="#myrf-today">My Work</a>
    {% if not dashboard.release_only %}<a href="#myrf-operations">Attention</a>{% endif %}
    {% if myrf_connected_modules %}<a href="#myrf-connected">Connected modules</a>{% endif %}
    <a href="#rfone-modules">RF-One modules</a>
    <a href="#myrf-tools">Tools & settings</a>
  </nav>
</header>
'''

TOOLS='''<section class="rf-home-tools" id="myrf-tools" aria-label="Strumenti e amministrazione">
  <div class="rf-home-section-heading">
    <div>
      <p class="rf-home-kicker">ACCESSO ALLE FUNZIONI</p>
      <h2>Tools & administration</h2>
      <p>Strumenti di controllo e configurazione separati dalle attività quotidiane.</p>
    </div>
  </div>
  <div class="rf-home-tools-grid">
    <a class="rf-home-tool-card" href="{{ url_for('performance_home') }}">
      <span class="rf-home-tool-kicker">OPERATIONS</span>
      <strong>Performance Control <span aria-hidden="true">↗</span></strong>
      <span>Risultati, indicatori e miglioramento operativo.</span>
    </a>
    {% if account.is_owner %}
    <a class="rf-home-tool-card" href="{{ url_for('control_center_home') }}">
      <span class="rf-home-tool-kicker">OWNER</span>
      <strong>RF-One Control Center <span aria-hidden="true">↗</span></strong>
      <span>Moduli, release, dipendenze e avanzamento del progetto.</span>
    </a>
    <a class="rf-home-tool-card" href="https://mcyz6c2vdh.us-east-1.awsapprunner.com/" target="_blank" rel="noopener noreferrer">
      <span class="rf-home-tool-kicker">STAGING · APPLICAZIONE SEPARATA</span>
      <strong>Acquisti / Purchasing <span aria-hidden="true">↗</span></strong>
      <span>Ordini di acquisto, fornitori, fatture e receiving.</span>
    </a>
    {% endif %}
    <details class="rf-home-tool-card rf-home-mobile-tool">
      <summary>
        <span class="rf-home-tool-kicker">DISPOSITIVI</span>
        <strong>Mobile, accesso e notifiche</strong>
        <span>Impostazioni biometriche, notifiche e compatibilità mobile.</span>
      </summary>
      <div class="rf-home-mobile-contents">{% include 'mobile_home.html' %}</div>
    </details>
  </div>
  <h3 class="rf-home-subsection-title">Administration & settings</h3>
'''


def replace_one(text, before, after, label):
    count=text.count(before)
    if count!=1:
        raise RuntimeError(f"Unknown RF1W template ({label}): {count} anchors")
    return text.replace(before,after,1)


def transform(source):
    if MARKER in source:
        return source
    required = (
        "{% block content %}",
        '<header class="myrf-heading">',
        '{% include "mobile_home.html" %}',
        '<!-- MYRF_COLLECTOR_20261227 -->',
        '<!-- MYRF_FLOW_FIRST_V1_20261227 -->',
        '<h2 class="myrf-menu-title" id="rfone-modules">RF-One modules</h2>',
        '{% for domain in domains_view %}',
        '{% include \'_how_works.html\' %}',
    )
    for part in required:
        if source.count(part)!=1:
            raise RuntimeError(f"Unexpected MyRF layout around {part!r}: {source.count(part)}")

    # Replace only the accumulated pre-header navigation, moving every useful
    # link/form/help control into a consistent hero or the Tools section.
    start=source.index("{% block content %}")
    end=source.index("\n{% if not dashboard.release_only %}",start)
    prefix=source[start:end]
    if (prefix.count('url_for(\'performance_home\')')!=1 or
        prefix.count('url_for(\'control_center_home\')')!=1 or
        prefix.count("mcyz6c2vdh.us-east-1.awsapprunner.com")!=1 or
        prefix.count("url_for('logout')")!=1 or
        prefix.count('mobile_home.html')!=1):
        raise RuntimeError("One or more existing MyRF shortcuts differ from the verified stage")
    source=source[:start]+HERO+source[end:]

    # Make actual personal work the first data block, followed by Attention.
    old_attention_start=source.index("<!-- MYRF_COLLECTOR_20261227 -->")
    work_start=source.index("<!-- MYRF_FLOW_FIRST_V1_20261227 -->",old_attention_start)
    attention=source[old_attention_start:work_start].strip()
    source=source[:old_attention_start]+source[work_start:]
    work_stop="\n{% endif %}\n{% if dashboard.release_only %}"
    if source.count(work_stop)!=1:
        raise RuntimeError("MyRF work view boundary changed")
    source=source.replace(work_stop,"\n"+attention+"\n</div>"+work_stop,1)
    source=replace_one(
        source,
        "{% if not dashboard.release_only %}\n<!-- MYRF_FLOW_FIRST_V1_20261227 -->",
        "{% if not dashboard.release_only %}\n<div class=\"rf-home-main-grid\">\n<!-- MYRF_FLOW_FIRST_V1_20261227 -->",
        "Work section ordering",
    )
    source=replace_one(
        source,
        '<section class="myrf-panel" aria-label="MyRF today\'s execution plan">',
        '<section class="myrf-panel" aria-label="MyRF today\'s execution plan" id="myrf-today">',
        "Personal work anchor",
    )
    source=replace_one(
        source,
        '<section class="myrf-panel" aria-label="Cross-module operational inbox">',
        '<section class="myrf-panel" aria-label="Cross-module operational inbox" id="myrf-operations">',
        "Attention anchor",
    )
    # Release-only users still need a valid "My Work" jump target.
    # The template has one "Personal dashboard" in each exclusive branch.
    # Mark only the released branch: in the operational branch the Work panel
    # already owns this anchor and must not duplicate a page ID.
    released='<section aria-label="Personal dashboard" class="myrf-panel">'
    if source.count(released)!=2:
        raise RuntimeError("Unexpected RF1W role dashboard branches")
    source=source.replace(
        released,
        '<section aria-label="Personal dashboard" class="myrf-panel" id="myrf-today">',
        1,
    )
    source=replace_one(
        source,
        '<section class="myrf-panel" aria-label="Moduli collegati a MyRF">',
        '<section class="myrf-panel" aria-label="Moduli collegati a MyRF" id="myrf-connected">',
        "Connected module anchor",
    )
    # Keep authoritative release/module navigation entirely unchanged.
    anchor='\n<div class="home-stack">\n  {% if bank_available or clover_acquisition_available or can_manage_profiles or employees_available or account.is_admin %}'
    source=replace_one(source,anchor,"\n"+TOOLS+"\n"+anchor,"Administration entry")
    # Keep the original Administration, Settings and Services sections, now
    # grouped inside Tools. Do not remove their access gates or module links.
    source=replace_one(source,"\n{% endblock %}","\n</section>\n</div>\n{% endblock %}","Page closure")

    old_head='{% block head_extra %}<link rel="stylesheet" href="{{ url_for(\'static\', filename=\'css/rf-management.css\') }}?v=self-explain-1">{% endblock %}'
    new_head='{% block head_extra %}<link rel="stylesheet" href="{{ url_for(\'static\', filename=\'css/rf-management.css\') }}?v=self-explain-1"><link rel="stylesheet" href="{{ url_for(\'static\', filename=\'css/myrf-home-ux.css\') }}?v=20261227-ux1">{% endblock %}'
    source=replace_one(source,old_head,new_head,"Dashboard CSS include")

    # Essential contents are present once, in their intended sections.
    checks={
        "Performance":("url_for('performance_home')",1),
        "Control Center":("url_for('control_center_home')",1),
        "Purchasing":("mcyz6c2vdh.us-east-1.awsapprunner.com",1),
        "Mobile":("mobile_home.html",1),
        "How this works":("_how_works.html",1),
        "Logout":("url_for('logout')",1),
        "Module navigation":("{% for domain in domains_view %}",1),
        "Existing connected module feed":("myrf_connected_modules",2),
    }
    for name,(needle,count) in checks.items():
        if source.count(needle)<count:
            raise RuntimeError(f"MyRF {name} would be lost in the redesign")
    Environment().parse(source)
    return source


def main():
    if not HOME.is_file():
        raise RuntimeError("Current RF1W home not found")
    old=HOME.read_text(encoding="utf8")
    updated=transform(old)
    HOME.write_text(updated,encoding="utf8")
    print("MYRF_HOME_UX_REDISTRIBUTED_OK: role dashboards, links, mobile and modules retained")


if __name__=="__main__":
    main()
