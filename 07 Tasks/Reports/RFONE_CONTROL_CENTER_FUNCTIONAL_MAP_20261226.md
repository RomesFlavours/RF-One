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
- Build a thin overlay from the exact **current staging image digest**, without copying production code, data or environments.
- Replace only the catalog, logic validator, Control Center template and a new isolated test file.
- Execute all `test_control_center*.py` tests plus Python/Jinja syntax checks and runtime unauthenticated smoke.
- Do not merge to `main` or deploy to production.
