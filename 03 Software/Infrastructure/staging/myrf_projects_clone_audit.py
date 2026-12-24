"""Read-only integrity audit for MyRF / Projects on the quarantined staging clone.

Do not run against production. No writes, migrations, external API calls, or PII output.
Run as the staging application identity after a safe clone has been provisioned.
"""
from __future__ import annotations

import json
import os
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from db import SessionFactory
from rfone_data_store import models as m
from rfone_data_store import employee_directory as directory
from rfone_data_store import management_service as management
from rfone_data_store.projects import service as projects


def require_staging() -> None:
    """Stop before even opening a connection if the URL is not the staged host."""
    mode = os.environ.get("RFONE_STAGING_MODE", "")
    expected_host = os.environ.get("RFONE_STAGING_DB_HOST", "")
    if mode != "management" or os.environ.get("RFONE_STAGING_WORLD_MODE") != "1":
        raise RuntimeError("STAGING GUARD: an isolated Management world is required")
    if not expected_host or not os.environ.get("RFONE_DATABASE_URL"):
        raise RuntimeError("STAGING GUARD: database URL and pinned host are required")
    url = make_url(os.environ["RFONE_DATABASE_URL"])
    if url.host != expected_host or "rfone-dev" in (url.host or ""):
        raise RuntimeError("STAGING GUARD: unexpected database host")
    if url.database != "rfone_staging_management":
        raise RuntimeError("STAGING GUARD: database was not prepared as the staging-only database")


def collect(db) -> dict:
    """Compare source assignments against the individual MyRF projection.

    A legacy text-only assignee must not be guessed from a matching name.
    Duplicate/ambiguous identity links must not silently transfer another
    employee's work. Only aggregate counters are returned.
    """
    counts = Counter()
    linked_by_person: dict[int, set[int]] = {}
    for task in db.scalars(select(m.ProjectTask)):
        counts["all_tasks"] += 1
        if task.percent_complete == 100:
            counts["completed_tasks"] += 1
        if task.responsible_id is None:
            counts["unassigned_tasks"] += 1
            continue
        try:
            pid = directory.context_person_id(
                db, "PROJECT_RESPONSIBLE", task.responsible_id
            )
        except ValueError:
            counts["ambiguous_person_links"] += 1
            continue
        if pid is None:
            counts["text_only_responsibles"] += 1
            continue
        counts["registry_linked_tasks"] += 1
        if task.percent_complete < 100:
            linked_by_person.setdefault(pid, set()).add(task.id)
            counts["linked_open_tasks"] += 1

    active_account_people: dict[int, int] = {}
    for account in db.scalars(
        select(m.RFOneAccount).where(m.RFOneAccount.status == "ACTIVE")
    ):
        counts["active_accounts"] += 1
        pid = management.person_id(db, account)
        if pid is None:
            counts["accounts_without_unique_registry_person"] += 1
            continue
        active_account_people[account.id] = pid
        myrf = management.personal_projects(db, account)
        actual = {task.id for task, _, _ in myrf}
        expected = linked_by_person.get(pid, set())
        # Confirm no leakage and no loss between the source plan and MyRF.
        if actual != expected:
            counts["account_projection_discrepancies"] += 1
        for task, project, due in myrf:
            if due != projects.planned_end(
                task.planned_start_date, task.planned_duration_days
            ):
                counts["incorrect_due_dates"] += 1
        counts["myrf_open_task_visibilities"] += len(myrf)
    counts["accounts_with_registry_person"] = len(active_account_people)
    counts["projects"] = db.scalar(select(func.count(m.Project.id))) or 0
    counts["chapters"] = db.scalar(select(func.count(m.ProjectChapter.id))) or 0
    return dict(sorted(counts.items()))


def main():
    require_staging()
    with SessionFactory() as db:
        report = collect(db)
        db.rollback()  # explicit no-write exit
    print(json.dumps(report, sort_keys=True), flush=True)
    if report.get("ambiguous_person_links", 0):
        raise SystemExit("REVIEW REQUIRED: ambiguous ProjectResponsible links")
    if report.get("account_projection_discrepancies", 0):
        raise SystemExit("FAIL: Project Management -> MyRF projection mismatch")
    if report.get("incorrect_due_dates", 0):
        raise SystemExit("FAIL: Project Management -> MyRF due date mismatch")
    print("PROJECTS_MYRF_STAGING_INTEGRITY_PASS", flush=True)


if __name__ == "__main__":
    main()
