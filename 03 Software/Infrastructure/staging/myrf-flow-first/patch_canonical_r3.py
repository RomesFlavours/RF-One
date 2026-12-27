"""RF1W MyRF Functional Flow First — narrow additive patch of CURRENT staging image.

Never copies stale Git domain files into the current staging image.
Adds a unified agenda on top of the currently deployed native source-date model.
Rejects unexpected source anchors rather than silently replacing modules.
"""
from pathlib import Path
import ast
import re

ROOT = Path("/app/RF-One Web")
ADAPTER = ROOT / "myrf_schedule_panel.py"
HOME = ROOT / "templates/home.html"
BRIEF = ROOT / "templates/management_brief.html"
SCHEDULE_HTML = ROOT / "templates/myrf_schedule.html"
MANAGEMENT_ROUTES = ROOT / "management_routes.py"
MARKER = "<!-- MYRF_FLOW_FIRST_V1_20261227 -->"

CANONICAL = '''
def canonical_items(db, account):
    """Read only confirmed assigned work with the source module's permission."""
    from rfone_data_store import models as m
    from rfone_data_store import management_service as mg
    from rfone_data_store import rfone_web_session as access
    from rfone_data_store.training import service as training
    from training_integration import check_training_authorization

    items = []
    person = _person_id(db, account)
    if person is not None and access.account_may_use_domain_item(
            db, account, "MANAGEMENT", "personal"):
        if inspect(db.get_bind()).has_table("management_activities"):
            for row in mg.activity_rows(db, account):
                items.append(dict(source="MANAGEMENT", id=row.id, title=row.title,
                                  due=row.due_date, status=row.status,
                                  link="/management/personal#activity-" + str(row.id)))
    if person is not None and access.account_may_enter_domain(db, account, "PROJECTS"):
        for task, project, due in mg.personal_projects(db, account):
            items.append(dict(source="PROJECT", id=task.id, title=task.title, due=due,
                              status=str(task.percent_complete) + "% completed",
                              link="/projects/" + str(project.id)))

    # Reuse Training's canonical sign-in / implicit trainer authorization,
    # rather than inventing new rights based on a name or display-only role.
    authorized = check_training_authorization(db, account).training_account
    if authorized is None:
        return items
    courses = db.scalars(
        select(m.TrainingAssignment)
        .join(m.TrainingNeed, m.TrainingAssignment.need_id == m.TrainingNeed.id)
        .join(m.RFOneTrainingIdentityLink,
              m.TrainingNeed.student_account_id == m.RFOneTrainingIdentityLink.training_account_id)
        .where(m.RFOneTrainingIdentityLink.rfone_account_id == account.id,
               m.TrainingNeed.student_account_id == authorized.id)
        .order_by(m.TrainingAssignment.id)
    ).all()
    for course in courses:
        state = training.assignment_status(db, course)
        if state == training.ASSIGNMENT_COMPLETED:
            continue
        items.append(dict(source="TRAINING", id=course.id, title=course.pill.title,
                          due=None, status=state.replace("_", " ").title(),
                          link="/training/assignments/" + str(course.id)))
    return items


'''

WORK_SUMMARY = '''
def summarize_work(items, *, day=None):
    """Separate scheduled execution from deadlines, with no copied source records."""
    day = day or datetime.now(LOCAL_ZONE).date()
    planned_today = [i for i in items if i.get("scheduled_date") == day]
    scheduled_late = [i for i in items
                      if i.get("scheduled_date") is not None and i["scheduled_date"] < day]
    due_today = [i for i in items if i.get("due") == day]
    due_late = [i for i in items if i.get("due") is not None and i["due"] < day]
    needs_date = [i for i in items if i.get("scheduled_date") is None]
    urgent = {}
    for batch in (due_late, scheduled_late, planned_today, due_today):
        for i in batch:
            urgent[(i["source"], i["id"])] = i
    ordered = sorted(
        urgent.values(),
        key=lambda i: (
            not (i.get("due") is not None and i["due"] < day),
            not (i.get("scheduled_date") is not None and i["scheduled_date"] < day),
            i.get("scheduled_date") or i.get("due") or date.max,
            i["title"].casefold(),
        ))
    return {
        "myrf_work_total": len(items),
        "myrf_scheduled_today": planned_today,
        "myrf_schedule_late": scheduled_late,
        "myrf_deadline_today": due_today,
        "myrf_deadline_late": due_late,
        "myrf_needs_schedule": needs_date,
        "myrf_agenda_actions": ordered,
    }


'''

PERSIST = '''
def persist_choice(db, account_id, source, source_id, value):
    """Typed source-owned Scheduled Date update (not generic dynamic SQL).

    The request route already locks the row and rechecks ownership. The task,
    deadline, state, progress, course completion and historical record remain
    untouched. This uses the exact native source model of the current stage.
    """
    from rfone_data_store import models as m

    models = {
        "MANAGEMENT": m.ManagementActivity,
        "PROJECT": m.ProjectTask,
        "TRAINING": m.TrainingAssignment,
    }
    cls = models.get(source)
    if cls is None or source_id <= 0:
        raise ValueError("Invalid source assignment.")
    row = db.get(cls, source_id)
    if row is None:
        raise ValueError("Source assignment not found.")
    if not hasattr(row, "scheduled_date"):
        raise ValueError("Source module does not support scheduled execution.")
    row.scheduled_date = value
    db.flush()


'''

CONTEXT = '''
    @app.context_processor
    def myrf_schedule_home_preview():
        """Use exactly one authorized work feed for MyRF and Daily Brief."""
        from flask import current_app
        from management_routes import management_published

        if not management_published(current_app) or request.path not in (
                "/", "/myrf/staging", "/management/personal/brief",
                "/management/control/brief"):
            return {}
        with session_factory() as db:
            account = load_current_account(db)
            if account is None:
                return {"myrf_schedule_items": [], "myrf_schedule_count": 0,
                        **summarize_work([])}
            items = attach_schedule(db, account, canonical_items(db, account))
            return {"myrf_schedule_items": items[:4],
                    "myrf_schedule_count": len(items),
                    **summarize_work(items)}

'''

HOME_PANEL = '''<!-- MYRF_FLOW_FIRST_V1_20261227 -->
<section class="myrf-panel" aria-label="MyRF today's execution plan">
  <div class="myrf-section">
    <div class="myrf-headrow">
      <h2>My Work · Today</h2>
      <a href="{{ url_for('myrf_schedule_home') }}">Open full My Schedule</a>
    </div>
    <div class="myrf-stats">
      <div><small>Scheduled today</small><strong>{{ myrf_scheduled_today|length }}</strong></div>
      <div><small>Past deadline</small><strong>{{ myrf_deadline_late|length }}</strong></div>
      <div><small>Due today</small><strong>{{ myrf_deadline_today|length }}</strong></div>
      <div><small>Needs scheduling</small><strong>{{ myrf_needs_schedule|length }}</strong></div>
    </div>
    {% for item in myrf_agenda_actions[:5] %}
    <a class="myrf-task" href="{{ url_for('myrf_schedule_home') }}#{{ item.source|lower }}-{{ item.id }}">
      <span>
        <strong>{{ item.title }}</strong>
        <small>{{ item.source|title }}
          {% if item.scheduled_date %} · Execution {{ item.scheduled_date }}{% endif %}
          {% if item.due %} · Deadline {{ item.due }}{% endif %}
        </small>
      </span>
      <span class="myrf-pill">{{ item.status }}</span>
    </a>
    {% else %}
    <p class="myrf-muted">No personal work due or scheduled today. Future assignments remain in My Schedule.</p>
    {% endfor %}
  </div>
</section>
'''

BRIEF_PANEL = '''<!-- MYRF_FLOW_FIRST_V1_20261227 -->
<section class="myrf-panel" aria-label="My scheduled work in today's brief">
  <h2>My scheduled execution and due work</h2>
  <p class="myrf-muted">An execution appointment is not a deadline or proof of completion. Open the original task to perform the work.</p>
  <div class="myrf-stats">
    <div><small>Scheduled today</small><strong>{{ myrf_scheduled_today|length }}</strong></div>
    <div><small>Execution dates passed</small><strong>{{ myrf_schedule_late|length }}</strong></div>
    <div><small>Deadlines passed</small><strong>{{ myrf_deadline_late|length }}</strong></div>
    <div><small>Unscheduled work</small><strong>{{ myrf_needs_schedule|length }}</strong></div>
  </div>
  {% for item in myrf_agenda_actions %}
  <a class="myrf-task" href="{{ url_for('myrf_schedule_home') }}#{{ item.source|lower }}-{{ item.id }}">
    <span><strong>{{ item.title }}</strong>
      <small>{{ item.source|title }}
        {% if item.scheduled_date %} · Execution {{ item.scheduled_date }}{% endif %}
        {% if item.due %} · Deadline {{ item.due }}{% endif %}</small>
    </span><span class="myrf-pill">{{ item.status }}</span>
  </a>
  {% else %}
  <p class="myrf-muted">No personal work is scheduled or due today.</p>
  {% endfor %}
</section>
'''


def exact(source, old, new, where):
    count = source.count(old)
    if count != 1:
        raise RuntimeError(f"Refusing changed {where} anchor: {count} matches")
    return source.replace(old, new, 1)


def between(source, start, end, replacement, where):
    if source.count(start) != 1 or source.count(end) != 1:
        raise RuntimeError(f"Refusing unexpected {where} layout")
    a = source.index(start)
    b = source.index(end, a + len(start))
    return source[:a] + replacement + source[b:]


def update_adapter(source):
    if "def summarize_work(" in source:
        return source
    source = between(source, "def canonical_items(db, account):\n",
                     "def oversight_counts(db, account):\n",
                     CANONICAL, "canonical authorized source feed")
    source = between(source, "def persist_choice(db, account_id, source, source_id, value):\n",
                     "def register_myrf_schedule_panel(app, *, session_factory, require_login,\n",
                     WORK_SUMMARY + PERSIST, "native source schedule adapter")
    source = between(source, "    @app.context_processor\n    def myrf_schedule_home_preview():\n",
                     '    @app.get("/myrf/schedule")\n',
                     CONTEXT, "MyRF Home and Daily Brief shared agenda")
    ast.parse(source, filename=str(ADAPTER))
    return source


def update_home(source):
    if MARKER in source:
        return source
    anchor = '<!-- MYRF_SCHEDULE_HOME_INTEGRATED_V2 -->'
    end = '{% if dashboard.release_only %}'
    if source.count(anchor) != 1:
        raise RuntimeError("Missing original MyRF schedule block")
    source = between(source, anchor, end, HOME_PANEL + "\n", "existing MyRF home")
    if source.count('<h2 class="myrf-menu-title" id="rfone-modules">RF-One modules</h2>') != 1:
        raise RuntimeError("Original released-module navigation is not preserved")
    return source


def update_brief(source):
    if MARKER in source:
        return source
    anchor = '<div class="myrf-stats">\n'
    return exact(source, anchor, BRIEF_PANEL + "\n" + anchor, "Daily Brief")


def update_schedule_html(source):
    if MARKER in source:
        return source
    anchor = '  <p class="schedule-sub">'
    if source.count(anchor) != 1:
        raise RuntimeError("Missing My Schedule introduction")
    start = source.index(anchor)
    return (source[:start] + "  " + MARKER + "\n"
            + source[start:].replace(
                "Choose when you intend to do your work.",
                "Choose the execution date. This updates the original assignment's scheduled date but never its deadline or completion.",
                1))


def update_management_view(source):
    """Gate project data consistently in MyRF's Management presentation.

    This changes only Management HTTP adapter presentation/authorization,
    not tasks, business services, Registry or source data.
    """
    if "# MYRF_FLOW_PROJECT_GATE_20261227" in source:
        return source
    source = exact(
        source,
        "project_tasks = mg.personal_projects(db, account) if personal else []",
        "project_tasks = mg.personal_projects(db, account) if (personal and access.account_may_enter_domain(db, account, 'PROJECTS')) else []",
        "MyRF Manager Projects permission")
    source = exact(
        source,
        "project_tasks=mg.personal_projects(db, account, closed=True), attention=mg.personal_attention(db, account),",
        "project_tasks=mg.personal_projects(db, account, closed=True) if access.account_may_enter_domain(db, account, 'PROJECTS') else [], attention=mg.personal_attention(db, account),",
        "Management personal Projects permission")
    source = exact(
        source,
        "            # The one confirmed assignee may update only the progress field.",
        "            # MYRF_FLOW_PROJECT_GATE_20261227: confirmed assignee ALSO needs PROJECTS access.\n"
        "            if not access.account_may_enter_domain(db, account, 'PROJECTS'):\n"
        "                abort(403)\n"
        "            # The one confirmed assignee may update only the progress field.",
        "Management project progress access")
    source = exact(
        source,
        '            return render_template("management_brief.html", brief=mg.daily_brief(db, account, control=control_view),',
        '            brief = mg.daily_brief(db, account, control=control_view)\n'
        '            if not access.account_may_enter_domain(db, account, "PROJECTS"):\n'
        '                brief["projects"] = []\n'
        '            return render_template("management_brief.html", brief=brief,',
        "Daily Brief Projects access")
    ast.parse(source, filename=str(MANAGEMENT_ROUTES))
    return source


def main():
    files = (ADAPTER, HOME, BRIEF, SCHEDULE_HTML, MANAGEMENT_ROUTES)
    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        raise RuntimeError("Unsupported current staging image: " + ",".join(missing))
    old = {p:p.read_text(encoding="utf8") for p in files}
    new = {
        ADAPTER:update_adapter(old[ADAPTER]),
        HOME:update_home(old[HOME]),
        BRIEF:update_brief(old[BRIEF]),
        SCHEDULE_HTML:update_schedule_html(old[SCHEDULE_HTML]),
        MANAGEMENT_ROUTES:update_management_view(old[MANAGEMENT_ROUTES]),
    }
    from jinja2 import Environment
    for p in (HOME, BRIEF, SCHEDULE_HTML):
        Environment().parse(new[p])
    for p,body in new.items():
        p.write_text(body,encoding="utf8")
    print("MYRF_CANONICAL_FLOW_PATCH_OK: source business models untouched")


if __name__ == "__main__":
    main()
