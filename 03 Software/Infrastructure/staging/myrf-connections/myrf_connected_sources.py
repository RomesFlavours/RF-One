"""MyRF connected modules: show only proven source adapters and actual authorization.

A published RF-One link is not a MyRF data integration. Only entries with
a verified reader / source state are registered here; adding a future module
requires a tested adapter, not another card in the template.
No source rows are added or updated by this module.
"""
from collections import Counter

from sqlalchemy import inspect
from rfone_data_store import rfone_web_session as access
from rfone_data_store import management_service as mg


# Operational task sources already implemented by myrf_schedule_panel.canonical_items.
# Tips is deliberately not listed as a task source: only its subset of routed
# Attention is integrated, and its standalone route is not always available in
# the isolated RF1W staging world.
TASK_SOURCES = frozenset({"MANAGEMENT", "PROJECT", "TRAINING"})

def _route_exists(app, path):
    return any(rule.rule.rstrip("/") == path.rstrip("/") for rule in app.url_map.iter_rules())

def _route_allowed_in_stage(path):
    try:
        import os
        if os.environ.get("RFONE_STAGING_WORLD_MODE") != "1":
            return True
        from staging_guard import allowed_path
        return bool(allowed_path(path, "GET"))
    except (ImportError, AttributeError, TypeError):
        return False

def _registered(app, name, path):
    return name in app.view_functions and _route_exists(app, path) and _route_allowed_in_stage(path)

def modules_for_user(db, account, app, work_items):
    """Return only active integrations available to this authenticated person.

    A zero task count is not a disconnected module: connectivity is proven by
    implemented source reader + source schema + actual user entitlement.
    """
    from myrf_schedule_panel import SOURCES
    from training_integration import check_training_authorization

    sources = set(SOURCES)
    counts = Counter(item.get("source") for item in work_items)
    inspector = inspect(db.get_bind())
    output = []
    person = mg.person_id(db, account)

    if ("MANAGEMENT" in sources and
        person is not None and inspector.has_table("management_activities") and
        access.account_may_use_domain_item(db, account, "MANAGEMENT", "personal") and
        _registered(app, "management_personal", "/management/personal")):
        output.append(dict(
            code="MANAGEMENT", name="RF Management",
            description="Incarichi, routine, avanzamento e verifiche.",
            type="Attività personali", url="/management/personal",
            task_count=counts["MANAGEMENT"]))

    # Management Personal has an intentionally limited assigned-project view:
    # do not grant general PROJECTS access merely because this view exists.
    project_grant = access.account_may_enter_domain(db, account, "PROJECTS")
    assigned_view = access.account_may_use_domain_item(db, account, "MANAGEMENT", "personal")
    if ("PROJECT" in sources and
        person is not None and inspector.has_table("project_task") and
        ((project_grant and _registered(app,"projects_list","/projects")) or
         (assigned_view and _registered(app,"management_personal","/management/personal")))):
        direct = bool(project_grant and _registered(app,"projects_list","/projects"))
        output.append(dict(
            code="PROJECTS", name="Project Management" if direct else "Progetti assegnati",
            description=("Task e avanzamento dei progetti autorizzati." if direct else
                         "Solo i task assegnati, consultabili tramite My Activities."),
            type="Attività personali", url="/projects" if direct else "/management/personal#my-project-tasks",
            task_count=counts["PROJECT"]))

    if ("TRAINING" in sources and
        inspector.has_table("training_assignments") and
        _route_exists(app, "/training") and _route_allowed_in_stage("/training") and
        check_training_authorization(db, account).training_account is not None):
        output.append(dict(
            code="TRAINING", name="Training",
            description="Corsi assegnati e progressi di apprendimento.",
            type="Corsi personali", url="/training",
            task_count=counts["TRAINING"]))

    # Tips is an authenticated cross-service Attention producer; not the
    # complete Tips workflow. Never present it as a full task integration.
    if (inspector.has_table("attention_items") and
        access.account_may_enter_domain(db, account, "TIPS") and
        _route_allowed_in_stage("/tips")):
        from rfone_data_store import models as m
        from sqlalchemy import select, func
        # Count only already-routed alerts for this person, never all merchant data.
        ids = [i.id for i in mg.own_identities(db, account)]
        count = (db.scalar(select(func.count()).select_from(m.AttentionItem).where(
            m.AttentionItem.source_domain=="TIPS",
            m.AttentionItem.status.in_(("OPEN","ACKNOWLEDGED")),
            m.AttentionItem.resolved_recipient_acting_identity_id.in_(ids))) if ids else 0)
        output.append(dict(
            code="TIPS", name="Tips · Segnalazioni",
            description="Solo anomalie di pagamento già instradate da Attention.",
            type="Segnalazioni collegate", url="/tips",
            task_count=count or 0))
    return output
