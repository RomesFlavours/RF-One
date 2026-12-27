"""MyRF cross-module operational collector — staging-only read adapters.

No task copies, automatic approvals, payments, Inventory movements, hire
decisions, or fabricated Attention events. Source systems remain authoritative.
Actual routed Attention is displayed via the existing Organization service.

The operational signals below are a *read-only review queue*, NOT personal
assignments. No module with independent data storage is called 'synchronized'
until a real connector is tested against that source.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import abort, render_template, request
from sqlalchemy import and_, func, inspect, or_, select

from rfone_data_store import models as m
from rfone_data_store import management_service as mg
from rfone_data_store import rfone_web_session as access
from management_routes import can_control

ZONE = ZoneInfo("America/New_York")


def _all_signals():
    """Each predicate is grounded in the source module's existing state model."""
    return (
        dict(code="BANK", title="Bank", link="/bank", external=True,
             description="Movements, proposed reconciliations and incomplete source periods.",
             checks=(
                 ("Movements requiring review", m.FinancialTransaction,
                  m.FinancialTransaction.review_status == "REQUIRES_REVIEW"),
                 ("Invoice matches proposed", m.BankInvoiceMatch,
                  m.BankInvoiceMatch.status == "PROPOSED"),
                 ("Source months incomplete", m.BankMonthlySourcePeriod,
                  m.BankMonthlySourcePeriod.status == "INCOMPLETE"),
             )),
        dict(code="COMPENSATION", title="Compensation", link="/compensation", external=False,
             description="Calculated payroll awaiting approval, provider import exceptions and unmatched reconciliation.",
             checks=(
                 ("Payroll calculations awaiting approval", m.CompensationPreparationRun,
                  m.CompensationPreparationRun.status == "CALCULATED"),
                 ("Open payroll import issues", m.PayrollImportIssue,
                  or_(m.PayrollImportIssue.status.is_(None),
                      m.PayrollImportIssue.status == "OPEN")),
                 ("Unresolved payroll differences", m.CompensationReconciliationLine,
                  and_(m.CompensationReconciliationLine.status != "MATCH",
                       m.CompensationReconciliationLine.resolution_status == "OPEN")),
             )),
        dict(code="SELECTION", title="Selection & Recruitment", link="/selection", external=True,
             description="Unresolved follow-ups and confirmed upcoming interviews.",
             checks=(
                 ("Selection reminders due", m.SelectionReminder,
                  and_(m.SelectionReminder.is_resolved.is_(False),
                       m.SelectionReminder.due_date <= datetime.now(ZONE))),
                 ("Upcoming confirmed interviews", m.InterviewAppointment,
                  and_(m.InterviewAppointment.status == "CONFIRMED",
                       m.InterviewAppointment.slot_start_at >= datetime.now(ZONE),
                       m.InterviewAppointment.slot_start_at < datetime.now(ZONE) + timedelta(days=7))),
             )),
        dict(code="PURCHASING", title="Purchasing / Receiving", link="https://mcyz6c2vdh.us-east-1.awsapprunner.com/", external=True,
             description="Unresolved purchasing alerts. Staging Purchasing uses a separate application; these counts cover only the shared RF1W database.",
             checks=(
                 ("Unresolved Purchasing alerts", m.PurchasingAlert,
                  m.PurchasingAlert.status.in_(("OPEN", "ACKNOWLEDGED"))),
             )),
        dict(code="EMPLOYEES", title="Registry / Clover", link="/admin/roles?tab=people", external=False,
             description="Employee/role synchronization discrepancies without a resolved status.",
             checks=(
                 ("Unresolved Registry reconciliation issues", m.RestaurantProfileReconciliationIssue,
                  m.RestaurantProfileReconciliationIssue.status.is_(None)),
             )),
        dict(code="TIPS", title="Tips", link="/tips", external=True,
             description="Payment instructions requiring attention. Some are also routed through shared Attention.",
             checks=(
                 ("Tip payment instructions needing attention", m.TipPaymentInstruction,
                  m.TipPaymentInstruction.status == "NEEDS_ATTENTION"),
             )),
    )


STANDALONE = (
    dict(code="KITCHEN", title="Kitchen / Kitchen Board / Kitchen Call",
         description="Kitchen calls, overdue tickets and Help are handled in separate runtime services. No verified shared Attention producer for these events."),
    dict(code="POS", title="POS / Clover Orders",
         description="The POS integration has no verified producer of MyRF work on failed or blocked orders."),
    dict(code="INVENTORY", title="Inventory",
         description="PO → Receiving → physical Inventory updates belong to Purchasing/Inventory. No verified Inventory event producer feeds MyRF."),
    dict(code="WINES", title="Wines / Knowledge Studio",
         description="Catalog and learning material are informational until an explicit review/Training assignment exists."),
    dict(code="DEV_JOURNAL", title="Development Journal / Control Center",
         description="Owner development evidence and release review are not automatically operational tasks."),
)

# An empty local table in one environment does NOT confirm that a standalone
# producer has no work in its own separate database.
SEPARATE_DATABASE = frozenset({"BANK", "PURCHASING", "SELECTION", "TIPS"})


def _domain_allowed(db, account, domain):
    if domain == "PURCHASING":
        from domain_registry import DOMAINS_BY_CODE
        if domain not in DOMAINS_BY_CODE:
            return False
    return access.account_may_enter_domain(db, account, domain)


def _count(db, model, condition, tables):
    if model.__tablename__ not in tables:
        return None
    return db.scalar(select(func.count()).select_from(model).where(condition))


def owner_review(db, account):
    """Source-specific read-only information for a confirmed Owner controller.

    Returns no Company/Finance/Selection cross-person data to Manager/Employee.
    """
    if not getattr(account, "is_owner", False) or not can_control(db, account):
        return None

    tables = set(inspect(db.get_bind()).get_table_names())
    groups = []
    for source in _all_signals():
        if not _domain_allowed(db, account, source["code"]):
            continue
        checks = []
        for title, model, condition in source["checks"]:
            count = _count(db, model, condition, tables)
            checks.append(dict(label=title, count=count))
        known = [c["count"] for c in checks if c["count"] is not None]
        groups.append(dict(
            code=source["code"], title=source["title"], link=source["link"],
            description=source["description"], external=source["external"],
            connected_to_shared_db=(len(known) == len(checks)),
            standalone_source=source["code"] in SEPARATE_DATABASE,
            indicators=checks,
            count=sum(known),
        ))

    from domain_registry import DOMAINS_BY_CODE
    disconnected = [dict(**s) for s in STANDALONE
                    if s["code"] in DOMAINS_BY_CODE and _domain_allowed(db, account, s["code"])]
    if account.is_owner:
        # Inventory and Control Center are not always registered Domains.
        for source in STANDALONE:
            if source["code"] not in DOMAINS_BY_CODE:
                disconnected.append(dict(**source))

    open_attention = (m.AttentionItem.status.in_(("OPEN", "ACKNOWLEDGED")))
    if m.AttentionItem.__tablename__ in tables:
        unresolved = db.scalar(select(func.count()).select_from(m.AttentionItem)
            .where(open_attention, m.AttentionItem.resolved_recipient_acting_identity_id.is_(None)))
    else:
        unresolved = None

    return dict(
        groups=groups, disconnected=disconnected,
        local_indicators=sum(g["count"] for g in groups),
        unrouted_attention=unresolved,
        source_connection_note="Shared database counts only. Standalone modules require their own event connector before their queue can be certified complete.",
    )


def personal_attention(db, account):
    """Only already-routed items, with source-domain visibility respected.

    Never expose confidential details from a domain the employee cannot open.
    Organization can still route an alert to a person who needs an access
    decision; in that case MyRF shows a generic access-required notice.
    """
    if mg.person_id(db, account) is None or len(mg.own_identities(db, account)) != 1:
        return []
    output = []
    for item in mg.personal_attention(db, account):
        allowed = (
            access.account_may_use_domain_item(db, account, "MANAGEMENT", "personal")
            if item.source_domain == "MANAGEMENT" else
            _domain_allowed(db, account, item.source_domain)
        )
        output.append(dict(
            id=item.id, domain=item.source_domain, priority=item.priority,
            status=item.status,
            title=item.reason if allowed else "Attention routed to you — source access required",
            action=item.proposed_action if allowed else "Ask your manager to review the source-domain permission.",
            details_available=bool(allowed),
        ))
    return output


def snapshot(db, account):
    """One shared projection usable by MyRF Home, Daily Brief, and Work Inbox."""
    alerts = personal_attention(db, account)
    return dict(myrf_routed_alerts=alerts, myrf_routed_alert_count=len(alerts),
                myrf_owner_review=owner_review(db, account))


def register_operational_collector(app, *, session_factory, require_login, load_current_account):
    @app.context_processor
    def myrf_work_context():
        if request.path not in ("/", "/myrf/staging", "/management/personal/brief", "/management/control/brief"):
            return {}
        with session_factory() as db:
            account = load_current_account(db)
            return snapshot(db, account) if account is not None else {}

    @app.get("/myrf/operations")
    @require_login
    def myrf_operations_home():
        with session_factory() as db:
            account = load_current_account(db)
            if account is None:
                abort(401)
            data = snapshot(db, account)
            from myrf_source_followup import source_cases
            return render_template("myrf_operations.html", **data,
                myrf_source_cases=source_cases(db, account),
                myrf_default_due=(datetime.now(ZONE).date() + timedelta(days=3)).isoformat())
