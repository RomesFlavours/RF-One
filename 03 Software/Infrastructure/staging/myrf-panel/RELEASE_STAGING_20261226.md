# MyRF personal schedule — RF1W staging release, December 26, 2026 (EST)

## Result
- Staging App Runner service: `rfone-staging-world`
- Service URL: https://ztfr9wqfvq.us-east-1.awsapprunner.com/
- Page: `/myrf/schedule` after login.
- Image tag: `rfone-staging-foundation-web:myrf-schedule-addon-20261226-r2`
- Image digest: `sha256:3c9b496e1d77b2b258c22ddad05aaff64ebd84fd2fa4ae2addfad12cab2f5c5d`
- Deployment operation: `e661b6b2ab474bdca0122cd540024688` — SUCCEEDED.
- Prior staging image for rollback: `rfone-staging-foundation-web:cc-audit53-20261226-r1` (digest `sha256:41cf2bcc234aec427daedbc55f9fbd33c08c6ef7838b9d41317f6719ccfba74e`).
- No production service, domain models or source data was changed. No merge to main.

## Independent data ownership
- Reads Management, Projects and Training source tables using the authenticated user's canonical identity.
- Writes only `myrf_personal_schedule` in the isolated staging database.
- Date updates do not alter due dates, assignees, source completion or Training quizzes.
- Uses an additive patch to the existing staging image and a precisely scoped allowlist entry for `/myrf/schedule`.

## Evidence
- CodeBuild build `0de945ca-d98b-4790-98c2-89c672a03786`: 4 unit tests PASS.
- CodeBuild build `420eda1d-e56a-401a-b6a8-07c17ec372c4`: tests, stage-overlay and exact route allowlist checks PASS.
- ECS staged authenticated smoke `rfone-staging-myrf-schedule-smoke:2`, task `df29e257e1324d2ca48412670bfeb4c9`: Owner, Manager and Employee logged in and each received HTTP 200 for My Schedule; private MyRF table available.
- CodeBuild HTTP probe `843c7783-8b4b-4660-af9c-de9980a526ef`: `/health` 200; unauthenticated `/myrf/schedule` redirects 302 to login; unknown `/myrf/nonexistent` remains blocked 403.
- Read-only source-count smoke `cd059fac49d74f12885259f831400f8f`: 30 Project tasks, none open with a linked responsible; 0 Training assignments, 5 Management activities. No eligible open work on the three trial accounts or two other UAT managers. The empty schedule on these accounts reflects *real source state*, not synthetic or missing content.
- Live cross-user date save remains to be checked when a suitable staging test account actually has a source assignment. Backend persistence and account-isolation unit tests pass.

## Do not merge
- PR #89 (domain-modifying approach) was closed, unmerged due to Alembic collision.
- PR #107 contains this staging-only addon; do not merge to production without a separate release and review.

## User screenshot follow-up — stage r3 correction
- In the actual staging DB, `stage-view-owner` maps to canonical person 48; the five open Management assignments belong to other canonical people (134, 1132 and 1133). No open project tasks had a responsible ID; Training had zero assignments.
- Root cause of the empty screen is **absence of a personal assignment**, not a database permission error. The generic empty state was misleading for an Owner who legitimately needs to oversee team work.
- New schedule page explicitly identifies absence of *personal* work and, only when the canonical Management Control permission is present, presents an independent **Owner Team overview** with five Management assignments and 30 unassigned Project tasks. Manager and Employee see none of that supervisory data.
- Synthetic test verification, ECS task `cc7692cefe764476910c920121c9f613`: `MYRF_STAGE_R3_READY`; Owner team totals 5/30/0; Manager/Employee oversight hidden; all HTTP pages returned 200.
- Transaction-only end-to-end verification, ECS task `b5577e43d07f4433a856a36ad7341df8`: created one uncommitted assignment linked to staged Owner, found it in canonical MyRF query, assigned an execution date without changing its deadline, verified other user's isolation, then rolled back source and date. All 5 source Management activities and 0 schedule entries remained unchanged.
- Container build `rfone-staging-image-build:b263cbf3-c675-4721-9742-5f2dd19082e6`: SUCCEEDED.
- RF1W r3 image `rfone-staging-foundation-web:myrf-schedule-addon-20261226-r3`, digest `sha256:111a2ccca65199f67663b204e0e6b78ce7be0f66225b525aefff359310503fb2`.
- Staging update operation `d09d23025ede45b7a064bba1df2f7c1c`. Check App Runner status before considering it live.
