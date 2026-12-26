#!/usr/bin/env python3
"""RF-One paired App Runner deployment.

A release is eligible only if its two ECR images bear the same Git SHA marker.
The staging image MUST retain its staging-only runtime guards. Never copy
production secrets, environment variables or databases into staging.

The command defaults to a read-only preflight; --execute is required to deploy.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

ACCOUNT = "418674484214"
REGION = "us-east-1"
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
IMAGE_RE = re.compile(r"^(\d{12})\.dkr\.ecr\.([\w-]+)\.amazonaws\.com/([\w./-]+):([\w.-]+)$")


class ReleaseError(RuntimeError):
    pass


def aws(args, *, profile, region=REGION):
    command = ["aws", *args, "--region", region, "--profile", profile, "--output", "json"]
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    if proc.returncode:
        # Avoid leaking potentially credential-containing CLI stderr to logs.
        raise ReleaseError(f"AWS command failed: {args[0]} {args[1] if len(args)>1 else ''} (exit {proc.returncode})")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ReleaseError("AWS returned invalid JSON") from exc


def find_service(name, *, profile):
    result = aws(["apprunner", "list-services"], profile=profile)
    matches = [s for s in result.get("ServiceSummaryList", []) if s.get("ServiceName") == name]
    if len(matches) != 1:
        raise ReleaseError(f"Service {name} is missing or ambiguous")
    return aws(["apprunner", "describe-service", "--service-arn", matches[0]["ServiceArn"]], profile=profile)["Service"]


def verify_images(production_image, staging_image, commit, *, profile):
    sha12 = commit[:12]
    resolved = []
    for image in (production_image, staging_image):
        match = IMAGE_RE.fullmatch(image)
        if not match or match[1] != ACCOUNT or match[2] != REGION or sha12 not in match[4]:
            raise ReleaseError("ECR image must belong to RF-One account/region and carry the release Git SHA prefix")
        desc = aws(["ecr", "describe-images", "--repository-name", match[3], "--image-ids", f"imageTag={match[4]}"], profile=profile)
        images = desc.get("imageDetails", [])
        if len(images) != 1 or not re.fullmatch(r"sha256:[a-f0-9]{64}", images[0].get("imageDigest", "")):
            raise ReleaseError("ECR image missing or digest invalid")
        resolved.append(f"{match[1]}.dkr.ecr.{match[2]}.amazonaws.com/{match[3]}@{images[0]['imageDigest']}")
    return resolved


def verify_isolation(prod, stage):
    if prod["ServiceName"] != "rfone-web" or stage["ServiceName"] != "rfone-staging-world":
        raise ReleaseError("This release procedure is only for rfone-web -> rfone-staging-world")
    if prod.get("Status") != "RUNNING" or stage.get("Status") != "RUNNING":
        raise ReleaseError("Both services must be RUNNING before release")
    cfgp = prod["SourceConfiguration"]["ImageRepository"]["ImageConfiguration"]
    cfgs = stage["SourceConfiguration"]["ImageRepository"]["ImageConfiguration"]
    pe = cfgp.get("RuntimeEnvironmentVariables", {})
    se = cfgs.get("RuntimeEnvironmentVariables", {})
    ps = cfgp.get("RuntimeEnvironmentSecrets", {})
    ss = cfgs.get("RuntimeEnvironmentSecrets", {})
    if se.get("RFONE_STAGING_WORLD_MODE") != "1" or se.get("RFONE_MYRF_RELEASE_MODE") != "uat":
        raise ReleaseError("Staging guard/mode missing")
    if se.get("RFONE_STAGING_MODE") != "management" or "staging" not in se.get("RFONE_STAGING_DB_HOST", ""):
        raise ReleaseError("Staging PostgreSQL environment is not independent")
    if stage.get("NetworkConfiguration", {}).get("EgressConfiguration", {}).get("EgressType") != "VPC":
        raise ReleaseError("Staging must retain isolated VPC egress")
    if not ss.get("RFONE_DATABASE_URL") or ss.get("RFONE_DATABASE_URL") == ps.get("RFONE_DATABASE_URL"):
        raise ReleaseError("Staging and production must have distinct DB secret references")
    if set(ps.values()) & set(ss.values()):
        raise ReleaseError("Staging cannot reuse any production secret ARN")
    if any(key in ss for key in ("RFONE_CLOVER_TOKEN__WP3NHX517C0M1", "RFONE_CLOVER_TOKEN__PYQYB7SKB6V31", "RFONE_SMTP_PASSWORD")):
        raise ReleaseError("Real provider tokens are forbidden in staging")
    if pe.get("RFONE_STAGING_WORLD_MODE"):
        raise ReleaseError("Production must never receive staging mode")


def deploy_image(service, new_image, *, profile):
    cfg = json.loads(json.dumps(service["SourceConfiguration"]))
    cfg["ImageRepository"]["ImageIdentifier"] = new_image
    return aws(["apprunner", "update-service", "--service-arn", service["ServiceArn"],
                "--source-configuration", json.dumps(cfg)], profile=profile)


def poll_success(service_arn, expected_operation_id, *, profile, timeout_seconds=900):
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        operations = aws(["apprunner", "list-operations", "--service-arn", service_arn], profile=profile).get("OperationSummaryList", [])
        target = next((op for op in operations if op.get("Id") == expected_operation_id), None)
        if target and target.get("Status") == "SUCCEEDED":
            return
        if target and target.get("Status") in ("FAILED", "ROLLBACK_SUCCEEDED", "CANCELLED"):
            raise ReleaseError(f"App Runner deployment failed ({target.get('Status')})")
        time.sleep(8)
    raise ReleaseError("App Runner deployment did not finish before timeout")


def check_login(service_url):
    """Smoke test only: protected login must respond. Does NOT certify end-to-end functionality."""
    url = "https://" + service_url.strip("/") + "/login"
    try:
        with urlopen(url, timeout=20) as response:
            if response.status != 200:
                raise ReleaseError(f"Login smoke returned HTTP {response.status}")
    except HTTPError as exc:
        raise ReleaseError(f"Login smoke returned HTTP {exc.code}") from exc
    except URLError as exc:
        raise ReleaseError("Login smoke failed") from exc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--commit", required=True, help="The complete 40-character source commit SHA")
    ap.add_argument("--production-image", required=True, help="ECR image with release SHA prefix in tag")
    ap.add_argument("--staging-image", required=True, help="ECR staging image with same release SHA prefix in tag")
    ap.add_argument("--profile", default="rfone-dev-login")
    ap.add_argument("--execute", action="store_true", help="Perform the staged release; without this flag only preflight")
    ap.add_argument("--stage-check", help="Local Python staging end-to-end test script; required for --execute")
    args = ap.parse_args(argv)
    commit = args.commit.lower()
    if not COMMIT_RE.fullmatch(commit):
        raise ReleaseError("A full 40-character source Git commit SHA is mandatory")
    if args.execute and not args.stage_check:
        raise ReleaseError("--stage-check is required for real release; HTTP health alone is insufficient")
    identity = aws(["sts", "get-caller-identity"], profile=args.profile)
    if identity.get("Account") != ACCOUNT:
        raise ReleaseError("AWS account mismatch")
    prod, stage = find_service("rfone-web", profile=args.profile), find_service("rfone-staging-world", profile=args.profile)
    verify_isolation(prod, stage)
    prod_image, stage_image = verify_images(args.production_image, args.staging_image, commit, profile=args.profile)
    print(f"PREFLIGHT OK: release {commit}, independent stage/prod DB and secrets; prod untouched")
    if not args.execute:
        print("DRY RUN ONLY. Add --execute --stage-check <script.py> to deploy.")
        return 0
    stage_operation = deploy_image(stage, stage_image, profile=args.profile)
    poll_success(stage["ServiceArn"], stage_operation["OperationId"], profile=args.profile)
    check_login(stage["ServiceUrl"])
    proc = subprocess.run([sys.executable, args.stage_check, stage["ServiceUrl"], commit], check=False)
    if proc.returncode:
        raise ReleaseError("Staging end-to-end tests failed: production deployment REFUSED")
    print("STAGING PASSED: deploying the same source revision to production")
    prod_operation = deploy_image(prod, prod_image, profile=args.profile)
    poll_success(prod["ServiceArn"], prod_operation["OperationId"], profile=args.profile)
    check_login(prod["ServiceUrl"])
    print(f"DUAL RELEASE COMPLETE: {commit}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReleaseError as exc:
        print(f"RELEASE STOPPED: {exc}", file=sys.stderr)
        raise SystemExit(2)