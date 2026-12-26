"""Owner-facing RF-One Control Center (diagnostic and read-only)."""
from __future__ import annotations

from flask import abort, render_template, request
from pathlib import Path
import json

from control_center_logic import (
    catalog_from_file, collect_aws_services, collect_github_prs, evaluate, portfolio
)


def account_is_owner(account):
    """The immutable installation Owner flag, not Admin or a display-name match."""
    return bool(account is not None and account.is_owner and account.status == "ACTIVE")


def register_control_center_routes(app, *, require_login, SessionFactory, load_current_account, require_csrf):
    @app.route("/admin/control-center", methods=["GET", "POST"])
    @require_login
    def control_center_home():
        # The direct URL and refresh POST share the same server-side Owner gate.
        with SessionFactory() as db:
            if not account_is_owner(load_current_account(db)):
                abort(403)
        catalog = catalog_from_file()
        aws_services, github_prs = None, None
        errors = []
        refreshed = request.method == "POST"
        if refreshed:
            require_csrf()
            aws_services, aws_error = collect_aws_services()
            github_prs, github_error = collect_github_prs()
            errors = [error for error in (aws_error, github_error) if error]
        report = evaluate(catalog, aws_services=aws_services,
                          github_prs=github_prs, probe_errors=errors)
        with (Path(__file__).with_name("control_center_evidence.json")).open(encoding="utf-8") as stream:
            evidence_snapshot = json.load(stream)
        portfolio(report, evidence_snapshot, aws_services)
        by_id = {row["id"]: row for row in report["components"]}
        return render_template(
            "control_center.html", report=report, refreshed=refreshed,
            by_id=by_id, evidence_snapshot=evidence_snapshot,
            data_policy=catalog["refresh_policy"]
        )
