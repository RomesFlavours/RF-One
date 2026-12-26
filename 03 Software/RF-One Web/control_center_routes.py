"""Owner-facing RF-One Control Center (diagnostic and read-only)."""
from __future__ import annotations

from flask import render_template, request
from pathlib import Path
import json

from control_center_logic import (
    catalog_from_file, collect_aws_services, collect_github_prs, evaluate
)


def register_control_center_routes(app, *, require_admin, require_csrf):
    @app.route("/admin/control-center", methods=["GET", "POST"])
    @require_admin
    def control_center_home():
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
        by_id = {row["id"]: row for row in report["components"]}
        return render_template(
            "control_center.html", report=report, refreshed=refreshed,
            by_id=by_id, evidence_snapshot=evidence_snapshot,
            data_policy=catalog["refresh_policy"]
        )
