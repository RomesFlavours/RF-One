"""Add existing cross-domain Attention & Owner access gaps to the CURRENT MyRF.

This patch is additive to the already deployed Flow First stage image. It
does not add task tables, modify source modules or issue external actions.
"""
from pathlib import Path
import ast

ROOT=Path("/app/RF-One Web")
PANEL=ROOT/"myrf_schedule_panel.py"
HOME=ROOT/"templates/home.html"
BRIEF=ROOT/"templates/management_brief.html"
MARKER="<!-- MYRF_OPS_BRIDGE_20261227 -->"

HOME_VIEW= '''<!-- MYRF_OPS_BRIDGE_20261227 -->
{% if myrf_routed_attention_count %}
<section class="myrf-panel" aria-label="Routed operational attention">
  <h2>My Attention · {{ myrf_routed_attention_count }}</h2>
  <p class="myrf-muted">Real, open events routed by Organization. Complete the work in its original module; MyRF never closes a source event.</p>
  {% for item in myrf_routed_attention %}
    <article class="myrf-task">
      <span><strong>{{ item.reason }}</strong>
        <small>{{ item.source_domain }} · {{ item.priority }} · {{ item.status }}
        {% if item.proposed_action %} · {{ item.proposed_action }}{% endif %}</small>
      </span>
    </article>
  {% endfor %}
</section>
{% endif %}
{% if myrf_operational_gaps %}
{% set gaps=myrf_operational_gaps %}
{% if gaps.unrouted_attention or gaps.project_access_gap_tasks or gaps.awaiting_management_verification %}
<section class="myrf-panel" aria-label="Owner operational exceptions">
  <h2>Owner · Action required</h2>
  <div class="myrf-stats">
    <div><small>Attention items without recipient</small><strong>{{ gaps.unrouted_attention }}</strong></div>
    <div><small>Assigned project tasks blocked by access</small><strong>{{ gaps.project_access_gap_tasks }}</strong></div>
    <div><small>Completed activities awaiting verification</small><strong>{{ gaps.awaiting_management_verification }}</strong></div>
  </div>
  {% if gaps.project_access_gaps %}
    <p class="myrf-muted">Assigned work is not a permission grant. Review these confirmed access gaps in Registry rather than showing private tasks to an unauthorized account.</p>
    {% for gap in gaps.project_access_gaps %}
      <p><strong>{{ gap.display_name }}</strong>: {{ gap.task_count }} assigned Project tasks cannot be opened.</p>
    {% endfor %}
    <p><a href="/admin/roles?tab=people">Review Registry permissions</a></p>
  {% endif %}
  {% if gaps.awaiting_management_verification %}
    <p><a href="{{ url_for('management_control') }}">Verify completed Management activities</a></p>
  {% endif %}
  {% if gaps.unrouted_attention %}
    <p><a href="/admin/org/attention">Review Organization attention routing</a></p>
  {% endif %}
</section>
{% endif %}
{% endif %}
'''

def exact(source,old,new,descr):
    if source.count(old)!=1:
        raise RuntimeError("Unexpected "+descr+" in current RF1W stage")
    return source.replace(old,new,1)


def patch_panel(source):
    if "MYRF_OPS_SNAPSHOT_20261227" in source:
        return source
    source=exact(
        source,
        '        with session_factory() as db:\n            account = load_current_account(db)\n            if account is None:\n                return {"myrf_schedule_items": [], "myrf_schedule_count": 0,\n                        **summarize_work([])}',
        '        with session_factory() as db:\n            # MYRF_OPS_SNAPSHOT_20261227: existing Attention is the only event source.\n'
        '            from myrf_operational_bridge import operational_snapshot\n'
        '            account = load_current_account(db)\n'
        '            if account is None:\n'
        '                return {"myrf_schedule_items": [], "myrf_schedule_count": 0,\n'
        '                        **summarize_work([]), "myrf_routed_attention": [],\n'
        '                        "myrf_routed_attention_count": 0,\n'
        '                        "myrf_operational_gaps": None}',
        "Work inbox context")
    source=exact(
        source,
        '                    **summarize_work(items)}',
        '                    **summarize_work(items),\n'
        '                    **operational_snapshot(db, account)}',
        "Personal work and attention integration")
    ast.parse(source,str(PANEL))
    return source


def patch_home(source):
    if MARKER in source:
        return source
    anchor='<!-- MYRF_FLOW_FIRST_V1_20261227 -->'
    return exact(source,anchor,HOME_VIEW+"\n"+anchor,"MyRF Work panel anchor")


def patch_brief(source):
    if MARKER in source:
        return source
    # The native Brief already shows all personal routed Attention.
    # Add ONLY Owner resolution gaps; no duplicate events.
    snippet='''<!-- MYRF_OPS_BRIDGE_20261227 -->
{% if control_view and myrf_operational_gaps %}
{% set gaps=myrf_operational_gaps %}
{% if gaps.unrouted_attention or gaps.project_access_gap_tasks %}
<section class="myrf-panel" aria-label="Unresolved access and routing">
  <h2>Action required · Ownership and access</h2>
  {% if gaps.unrouted_attention %}
    <p>{{ gaps.unrouted_attention }} open Attention items have no resolved recipient.
      <a href="/admin/org/attention">Inspect Organization routing</a></p>
  {% endif %}
  {% for row in gaps.project_access_gaps %}
    <p>{{ row.display_name }}: {{ row.task_count }} assigned Project tasks lack a corresponding PROJECTS grant.</p>
  {% endfor %}
  {% if gaps.project_access_gaps %}
    <p><a href="/admin/roles?tab=people">Review Registry permissions</a></p>
  {% endif %}
</section>
{% endif %}
{% endif %}
'''
    anchor='<!-- MYRF_FLOW_FIRST_V1_20261227 -->'
    return exact(source,anchor,snippet+"\n"+anchor,"Management Daily Brief anchor")


def main():
    for p in (PANEL,HOME,BRIEF):
        if not p.is_file():raise RuntimeError("Current RF1W layout changed: "+str(p))
    p=patch_panel(PANEL.read_text())
    h=patch_home(HOME.read_text())
    b=patch_brief(BRIEF.read_text())
    from jinja2 import Environment
    Environment().parse(h)
    Environment().parse(b)
    PANEL.write_text(p)
    HOME.write_text(h)
    BRIEF.write_text(b)
    print("MYRF_OPS_BRIDGE_PATCH_PASS")


if __name__=="__main__":
    main()
