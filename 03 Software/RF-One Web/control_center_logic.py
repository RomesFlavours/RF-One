"""RF-One Control Center: read-only evidence reconciliation, never a release oracle.

Business status lives in a reviewed catalog. Probes are observations, not authorization.
No database mutations, GitHub writes, deployment, or credentials are required here.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo
import json
from pathlib import Path
from urllib.request import Request, urlopen

CATALOG_PATH = Path(__file__).with_name("control_center_catalog.json")
GITHUB_PULLS_URL = "https://api.github.com/repos/RomesFlavours/RF-One/pulls?state=all&per_page=100"
GOOD_AWS = {"RUNNING"}


def catalog_from_file(path=CATALOG_PATH):
    with open(path, "r", encoding="utf-8") as stream:
        doc = json.load(stream)
    validate_catalog(doc)
    return doc


def validate_catalog(doc):
    rows = doc["components"]
    identifiers = [row["id"] for row in rows]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("Duplicate component identifiers")
    ids = set(identifiers)
    for row in rows:
        if not set(row["required"]).issubset(ids):
            raise ValueError(f"Missing dependency in {row['id']}")
        if row["id"] in row["required"]:
            raise ValueError(f"Self dependency in {row['id']}")
        if not set(row.get("optional", [])).issubset(ids):
            raise ValueError(f"Unknown optional relation in {row['id']}")
        for field in ("code_status", "staging_status", "production_status"):
            if not isinstance(row.get(field), str):
                raise ValueError(f"Invalid {field} in {row['id']}")
    # A dependency may be planned, but cycles must not be accepted silently.
    active, seen = set(), set()
    by_id = {row["id"]: row for row in rows}
    def visit(identifier):
        if identifier in active:
            raise ValueError(f"Cyclic dependency at {identifier}")
        if identifier in seen:
            return
        active.add(identifier)
        for dep in by_id[identifier]["required"]:
            visit(dep)
        active.remove(identifier)
        seen.add(identifier)
    for identifier in identifiers:
        visit(identifier)


def collect_aws_services():
    """An explicit Owner-triggered read-only probe, scoped to us-east-1."""
    try:
        import boto3
        client = boto3.client("apprunner", region_name="us-east-1")
        services = {}
        paginator = client.get_paginator("list_services")
        for page in paginator.paginate():
            for svc in page.get("ServiceSummaryList", []):
                services[svc["ServiceName"]] = {
                    "status": svc.get("Status", "UNKNOWN"),
                    "arn": svc.get("ServiceArn"),
                    "url": svc.get("ServiceUrl"),
                }
        # Version evidence is essential for identifying staging/production drift.
        # Failure to describe one service is recorded as uncertainty, not a release failure.
        for name, record in services.items():
            if not name.startswith("rfone-"):
                continue
            try:
                detail = client.describe_service(ServiceArn=record["arn"])["Service"]
                image = (detail.get("SourceConfiguration", {})
                         .get("ImageRepository", {}).get("ImageIdentifier"))
                record["image"] = image.rsplit("/", 1)[-1] if image else None
            except Exception as error:
                record["inspection_error"] = type(error).__name__
        return services, None
    except Exception as error:
        return None, f"AWS probe unavailable: {type(error).__name__}"


def collect_github_prs():
    """No token or write operations. A failed HTTP request is UNKNOWN."""
    try:
        req = Request(GITHUB_PULLS_URL, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "rf-one-control-center/1.0",
        })
        with urlopen(req, timeout=7) as response:
            raw = json.load(response)
        return {pr["number"]: {"state": pr.get("state"),
                               "draft": bool(pr.get("draft")),
                               "merged": pr.get("merged_at") is not None,
                               "updated_at": pr.get("updated_at")}
                for pr in raw}, None
    except Exception as error:
        return None, f"GitHub probe unavailable: {type(error).__name__}"


def evaluate(catalog, *, aws_services=None, github_prs=None, probe_errors=()):
    """Suggest follow-ups from evidence; NEVER promote status or claim E2E tests."""
    rows = catalog["components"]
    by_id = {row["id"]: row for row in rows}
    consumers = {identifier: [] for identifier in by_id}
    for consumer in rows:
        for dependency in consumer["required"]:
            consumers[dependency].append(consumer["id"])
    out = []
    alerts = []
    for row in rows:
        x = dict(row)
        x["observations"] = []
        x["findings"] = []
        x["consumed_by"] = consumers[row["id"]]
        if aws_services is not None:
            for phase, service_key in (("staging", "stage_service"),
                                        ("production", "production_service")):
                service_name = row.get(service_key)
                if not service_name:
                    continue
                live = aws_services.get(service_name, {})
                status = live.get("status", "NOT_FOUND")
                image = live.get("image")
                x["observations"].append(f"{phase}: {service_name} = {status}"
                                         + (f" · image {image}" if image else ""))
                expected = row.get("expected_" + phase + "_image")
                if image and expected and image != expected:
                    x["findings"].append(
                        f"{phase} image changed since audited baseline: {image} (was {expected}). Recheck release proof.")
                if live.get("inspection_error"):
                    x["findings"].append(f"{phase} image inspection unavailable: {live['inspection_error']}.")
                if status not in GOOD_AWS:
                    x["findings"].append(
                        f"Verify {phase} service {service_name}: {status}."
                    )
        if github_prs is not None:
            for ev in row.get("evidence", []):
                if ev.get("kind") != "github_pr":
                    continue
                try:
                    pr_number = int(ev["label"].replace("PR #", ""))
                except (KeyError, ValueError):
                    continue
                pr = github_prs.get(pr_number)
                if pr is None:
                    x["observations"].append(f"PR #{pr_number}: not included in current GitHub probe")
                else:
                    label = "MERGED" if pr["merged"] else (
                        "OPEN DRAFT" if pr["state"] == "open" and pr["draft"] else pr["state"].upper())
                    x["observations"].append(f"PR #{pr_number}: {label}")
                    if pr["state"] == "open":
                        x["findings"].append(f"PR #{pr_number} remains unmerged; review scope before release.")
        if row["production_status"] == "production":
            missing = [by_id[d]["name"] for d in row["required"]
                       if by_id[d]["production_status"] != "production"]
            if missing:
                x["findings"].append("Production-level dependencies not all confirmed: "
                                     + ", ".join(missing) + ".")
        if row["code_status"] == "planned":
            x["findings"].append("Planned only: no verified implementation in this baseline.")
        if not row.get("evidence"):
            x["findings"].append("No PR-level evidence linked in this preliminary baseline; verify independently.")
        x["finding_count"] = len(x["findings"])
        out.append(x)
        for issue in x["findings"]:
            if "Verify " in issue and "service" in issue:
                alerts.append({"component": row["name"], "reason": issue})
    return {
        "timestamp": datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M ET"),
        "baseline_date": catalog["baseline_date"],
        "components": out,
        "count": len(out),
        "planned_count": sum(x["code_status"] == "planned" for x in out),
        "prod_count": sum(x["production_status"] == "production" for x in out),
        "stage_count": sum(x["staging_status"] == "staging" for x in out),
        "alerts": alerts,
        "probe_errors": list(probe_errors),
        "sources_probed": {"aws": aws_services is not None, "github": github_prs is not None},
    }


def portfolio(report, snapshot, live=None):
    services = {s["name"]:s for s in snapshot["aws"]["app_runner"]} if live is None else live
    for row in report["components"]:
        for env, key in (("staging","stage_service"), ("production","production_service")):
            service = row.get(key)
            row.pop(env+"_url", None)
            obs = services.get(service, {})
            status = row[env+"_status"]
            label = {"partial":"Parziale", "sandbox":"Simulazione", "tested_synthetic":"Test simulati",
                     "tested_no_ui":"Test senza interfaccia","not_deployed":"Non pubblicato",
                     "production":"Pubblicato","staging":"In prova"}.get(status,"Da verificare")
            if service:
                state = obs.get("status")
                if state != "RUNNING":
                    label = {"PAUSED":"Servizio sospeso","OPERATION_IN_PROGRESS":"Aggiornamento"}.get(state,"Da verificare")
                elif service == "rfone-purchasing-standalone-staging":
                    label = "Acquisti · prova"
                elif service == "rfone-staging-talent-preview":
                    label = "Anteprima"
                elif service == "rfone-staging-world" and status == "staging":
                    label = "RF1W"
                elif row["id"] == "pos":
                    label = "Prototipo"
            row[env+"_label"] = label
            row[env+"_version"] = obs.get("image")
            if service and obs.get("status") == "RUNNING" and row['id'] in ('bank','purchasing','talent','myrf','selection','training','tips','kitchen','kitchen_call','kitchen_board','control'):
                url = obs.get('url')
                if url and url.endswith('.us-east-1.awsapprunner.com'):
                    row[env+'_url'] = 'https://' + url + ('/admin/control-center' if row['id']=='control' else '/')
        if row["phase"] == "Operativo" and row["production_label"] != "Pubblicato":
            row["phase"] = "Da verificare"
        if not row.get('verified_stage'):
            continue
        svc = row.get('stage_service')
        current = services.get(svc, {})
        row.pop('staging_url', None)
        if svc and current.get('status') != 'RUNNING':
            continue
        if svc and live is not None and current.get('image') != row.get('expected_staging_image'):
            row['staging_label'] = 'Versione cambiata' if current.get('image') else 'Versione non letta'
            continue
        row['staging_label'] = row['verified_stage']
        path = row.get('verified_path')
        if row['id'] in ('talent','bank','mobile'):
            path = '/'
        url = current.get('url','')
        if path and url and url.endswith('.us-east-1.awsapprunner.com'):
            row['staging_url'] = 'https://' + url + path
