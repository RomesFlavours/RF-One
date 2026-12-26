# RF-One Control Center — Functional summaries (staging only, 2026-12-26)

## Scope
Add concise, human-readable **Purpose / Does / Interacts** fields for all 36 recorded RF-One components, and display them directly in the Control Center component cards. The existing catalog remains the single source of component identifiers, stage status and dependency references.

## Design
- Each catalog entry receives a `functional_summary` object with `purpose`, `does` and `interacts`.
- Summaries are in Italian for the Product Owner. The data schema and implementation remain English.
- Existing `required`, `optional` and reverse `consumed_by` links stay connected to stable component IDs; search indexes all three new fields.
- The catalog explicitly distinguishes architectural/functional relations from PERT planning predecessor links. A future PERT requires owner-approved work packages, milestones, duration estimates and scheduling precedences; runtime dependencies alone cannot determine the critical path.
- The Bank/Purchasing independence and autonomous Talent Profiling boundaries are retained.
- No invented production readiness or upgrades to release status.

## Release scope and evidence gates
- RF1W staging App Runner `rfone-staging-world` only.
- Build from the exact **current staging image digest**, without copying production code, data or environments. The existing RF1W image has 126 layers: Docker cannot pull it into CodeBuild because of host layer-depth limits. The verified staging-only build instead replaces the existing FINAL ECR filesystem layer, preserving the previous 125 layers and the entire container launch configuration; this does not mutate the original image or production.
- Replace only the catalog, logic validator, Control Center template and a new isolated test file.
- Execute all `test_control_center*.py` tests plus Python/Jinja syntax checks and runtime unauthenticated smoke.
- Do not merge to `main` or deploy to production.

## Executed evidence
- Source branch: `feature/control-center-component-map-20261226`.
- All 36 entries have `functional_summary.purpose`, `.does`, and `.interacts`.
- 11/11 independent tests PASS (CodeBuild `rfone-staging-image-build:2f2dd724-7a01-495f-9dc8-99f4e73360d2`), Jinja parsing PASS, Python compile PASS.
- Published ECR staging image: `rfone-staging-foundation-web:control-center-map-20261226-r1`, digest `sha256:4c6defb00d81cf995e104ad523cec4138bd31e9f4bbaf5c28d95c2b6f9e474d7`, 126 layers unchanged.
- App Runner staging `rfone-staging-world` operation `2ae8ca5644f94fde90ff2fa62877523b`. Record final success after service verification.
- Temporary staging-CodeBuild IAM role policy `RFOneControlCenterLayerPatchTemporary` must be removed after deployment.

## Final staging release verification
- App Runner `rfone-staging-world` update `2ae8ca5644f94fde90ff2fa62877523b`: **SUCCEEDED**, service **RUNNING** on `control-center-map-20261226-r1`.
- Build `rfone-staging-image-build:2f2dd724-7a01-495f-9dc8-99f4e73360d2`: **SUCCEEDED**, all 11 mapping and catalog tests PASS; Jinja template parsed successfully.
- Actual Jinja render test `rfone-staging-image-build:49edfdad-a95b-4471-95f2-7421f000208b`: **SUCCEEDED**, confirms 36 component cards each show all 3 functional fields and the PERT boundary note.
- HTTP smoke `rfone-staging-image-build:968502f6-2c90-46e4-a273-906a2a2ba173`: **SUCCEEDED**. `/login` 200; `/`, `/admin/control-center`, `/projects`, `/bank`, `/training` 302 to login when anonymous; no 5xx.
- IAM privilege `RFOneControlCenterLayerPatchTemporary` removed from the staging CodeBuild role after verification.
- Production App Runner `rfone-web` remains **RUNNING** on unchanged image `control-center-owner-production-20261226-r1`.
- Authenticated Owner browser verification was not performed; existing session/role safeguards are unchanged by this release.
- No `main` merge and no production deploy performed.
