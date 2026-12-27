# MyRF schedule — independent RF1W staging addon

## Intent
MyRF only reads canonical Management, Project and Training assignments.
Execution dates live in one private MyRF table, keyed by authenticated RF-One account,
source module, and source record. Creating, changing or removing a date never
changes the task, its due date, its completion state or Training progress.

## Scope
- Adds `/myrf/schedule` GET/POST and a link in the existing RF1W Home.
- Reads existing source tables and linked identities with server-side checks.
- Saves dates only to `myrf_personal_schedule` (one table created on staging startup).
- No changes to source modules, source models, Alembic revisions, production
  services, production databases, or current RF1W features.
- Blank execution dates remove the MyRF overlay row.
- Shows only existing assigned work and unfinished Training courses; there is
  no fake work or independently copied task catalog.

## Release invariants
1. Pin the exact current RF1W staging image digest. Re-check immediately
   before updating App Runner; rebuild if it has changed.
2. Build this two-layer Dockerfile as a child of that image.
3. Tests must pass inside the built image; test against staging-only accounts.
4. App Runner environment must include `RFONE_STAGING_WORLD_MODE=1`,
   `RFONE_STAGING_MODE=management`, and the pinned
   `RFONE_STAGING_DB_HOST`. Startup refuses any other database.
5. The add-on creates only its own `myrf_personal_schedule` table
   on the isolated staging database. It is not part of the cross-domain
   Alembic revision graph, so it cannot collide with Registry migrations.
6. Preserve the complete App Runner source configuration, IAM and VPC settings.
   Update only the image identifier. Keep the previous digest for rollback.

## Verification
- `python -m unittest -v test_myrf_schedule_panel`
- `GET /health` healthy after staging deployment
- Login as an Owner/Manager/Employee with real linked assigned work;
  verify source, due date and progress agree with original modules.
- Date-only save and clear across reload and sign-out/re-entry.
- Verify cross-user IDOR returns 404 and CSRF is enforced.
- Check no edits to Registry, Training, Projects, Management and Control Center.
- Do not merge in `main` or deploy in production before separate release review.

## Superseded proposal
The older PR #89 changed the domain models and used a clashing Alembic ID
`m1e120261222`. Do not deploy that PR. This isolated overlay is the
correct MyRF presentation/service boundary.
