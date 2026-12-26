# RF-One Control Center — Owner-only production release (26 Dec 2026)

## Scope
Publish the existing Control Center inventory/evidence view in the **production RF-One Web Home**, linked and server-accessible exclusively to the installation Owner (`RFOneAccount.is_owner`). General administrators and other accounts must receive HTTP 403 on both GET and refresh POST.

## Reviewed production baseline
- App Runner service: `rfone-web`.
- Prior production image: `rfone-web:bank-r14-same-origin-20261226-r2`, SHA-256 digest `0cb0051370973d5b6497903b9ef63a75ac51eb9829bacd1122b67ca3554c460d`.
- The new image is a **pinned-image overlay**; it does not use the RF1W staging image or copy its database, runtime environment, credentials or operating modules.
- No database migrations or data writes are required for the Control Center.

## Security
- `/admin/control-center` has the existing `require_login` session gate and an additional server-side `account.is_owner` test before reading the source evidence; this runs on every GET/POST.
- The Home card is rendered only inside `{% if account.is_owner %}`.
- POST refresh retains the existing CSRF validation and remains observational (App Runner List/Describe and GitHub metadata).
- The production App Runner instance role has only the added read-only App Runner `ListServices` and scoped `DescribeService` IAM permissions for this feature.

## Build, source and test
- Tested source Git commit: `cedbfa5ae03af8edef8fe0adc865d9458b69a7bd` on `release/control-center-owner-production-20261226`.
- CodeBuild: `rfone-web-build:93486e6c-a4a6-4788-9726-67aa33703f7a`, **SUCCEEDED**.
- New ECR image: `rfone-web:control-center-owner-production-20261226-r1`.
- New immutable digest: `sha256:ee77182e0ed61a48ea2fe70163303fd4a5eb47d2d9a8e9b33aa8484c74bfe383`.
- 9/9 isolated logic and owner-authorization tests passed, Python compilation and both Jinja template parsing checks passed.
- A running App Runner service and these tests do not constitute E2E acceptance of all 36 RF-One domains.

## Deployment and rollback
- Product Owner explicitly authorized production promotion on 26 Dec 2026.
- App Runner `UpdateService` operation ID: `421179c767da4129a1dbf8995321cc04`.
- Target `rfone-web` only; production `SourceConfiguration` cloned from the active service, with just the ECR image identifier changed.
- Rollback if required: restore the prior pinned image `rfone-web@sha256:0cb0051370973d5b6497903b9ef63a75ac51eb9829bacd1122b67ca3554c460d` with the unchanged service configuration. The production read-only IAM policy can separately be removed.
- Final deploy status and public HTTP results must be written after the update completes; do not infer them from successful build alone.

## Evidence inventory
The on-screen dated baseline includes 36 components, 51 required links, 35 optional integrations, 97 GitHub PR snapshots, 17 App Runner service snapshots and approved project decisions. A refresh never upgrades a development phase into production readiness on its own.


## Verified AWS release outcome
- App Runner `rfone-web`: **RUNNING**, operation `421179c767da4129a1dbf8995321cc04`: **SUCCEEDED**.
- Production release image: `rfone-web:control-center-owner-production-20261226-r1`; prior image retained for rollback.
- Canonical production host: `https://rfone.romesflavours.com`.
- HTTP smoke CodeBuild `rfone-web-build:cd911e38-e940-4cc0-9996-d866f91e03cb` **SUCCEEDED**:
  - `/login` HTTP 200;
  - `/` HTTP 302 to login;
  - `/admin/control-center` HTTP 302 to login when unauthenticated;
  - `/bank`, `/compensation`, `/projects`, `/selection`, and `/tips/` HTTP 302 to appropriate login (no 5xx observed).
  - Direct App Runner origin intentionally returns 301 to canonical domain; first smoke using a direct-origin 200 expectation was overstrict, corrected in the successful smoke.
- **Remaining test limitation:** A real Owner login and refresh through the production UI has not been performed in this release session. The Owner/non-Owner logic is covered by 9/9 isolated tests, but user acceptance is separate.
