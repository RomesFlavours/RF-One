"""Cross-module MyRF read-only operational bridge.

Read already-published Attention Items from the shared Organization/Attention
domain, not guessed events from other modules. Identify action/access gaps in
the Owner view. No task creation, domain mutations or changes to source routing.
"""
from datetime import datetime
from zoneinfo import ZoneInfo
from sqlalchemy import select
from rfone_data_store import (
    models as m, management_service as management,
    rfone_web_session as access, employee_directory as directory,
)
from management_routes import can_control

ZONE = ZoneInfo("America/New_York")


def allowed_source(db, account, source_domain):
    """Allow a routed item only when its source domain is authorized."""
    domain = (source_domain or "").upper()
    if domain == "MANAGEMENT":
        return access.account_may_use_domain_item(db, account, "MANAGEMENT", "personal")
    return bool(domain and access.account_may_enter_domain(db, account, domain))


def personal_alerts(db, account):
    """Use existing Attention routing; no inference by names or display roles."""
    if management.person_id(db, account) is None or len(management.own_identities(db, account)) != 1:
        return []
    items = [x for x in management.personal_attention(db, account)
             if allowed_source(db, account, x.source_domain)]
    return sorted(items, key=lambda x: (
        {"CRITICAL":0,"HIGH":1,"MEDIUM":2,"LOW":3}.get(x.priority,4), x.id))


def owner_gaps(db, account):
    """Owner-only visibility into unresolved responsibilities and access gaps.

    This never grants PROJECTS to a staff member, nor assumes an unconfirmed
    Registry identity. The Owner uses the existing Registry/Organization UI
    to resolve genuine missing authorization.
    """
    if not (getattr(account,"is_owner",False) and can_control(db,account)):
        return None
    unresolved = list(db.scalars(select(m.AttentionItem).where(
        m.AttentionItem.status.in_(("OPEN","ACKNOWLEDGED")),
        m.AttentionItem.resolved_recipient_acting_identity_id.is_(None))))
    blocked = []
    for candidate in db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.status=="ACTIVE")):
        if access.account_may_enter_domain(db, candidate, "PROJECTS"):
            continue
        if management.person_id(db, candidate) is None:
            continue
        try:
            jobs = management.personal_projects(db,candidate)
        except ValueError:
            continue
        if not jobs:
            continue
        blocked.append(dict(
            account_id=candidate.id,
            display_name=candidate.display_name or candidate.username,
            task_count=len(jobs),
        ))
    blocked.sort(key=lambda a:(-a["task_count"],a["display_name"].casefold()))
    pending=[a for a in management.activity_rows(db,closed=True)
             if a.status=="DONE" and a.verified_at is None]
    return dict(
        unrouted_attention=len(unresolved),
        project_access_gaps=blocked,
        project_access_gap_tasks=sum(x["task_count"] for x in blocked),
        awaiting_management_verification=len(pending),
    )


def operational_snapshot(db, account):
    """Shared read-only facts for MyRF Home / Daily Brief."""
    alerts=personal_alerts(db,account)
    return dict(
        myrf_routed_attention=alerts[:10],
        myrf_routed_attention_count=len(alerts),
        myrf_operational_gaps=owner_gaps(db,account),
    )
