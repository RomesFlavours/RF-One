# RF Bank r14 — Frozen source snapshot and production promotion gate

**Frozen image:** `418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:a3bff70f00cbc39f184a668b2429a038ff58f1eca4b0097fab6b4d18f2251866`

**Status:** verified Bank feature release in isolated AWS staging. **Not deployed to production.** The source files here were extracted from this exact tested image on December 26, 2026, rather than reconstructed from successive patch branches. The repository subtree is archival/inert: it does not import into production `app.py`, replace production files, alter CI, or run AWS infrastructure actions.

## Functional contents
- Movimenti: flexible WHO / WHY assignment, creation of WHO with WHY in one action, detailed review drawer, keyword and Bedrock AI-assisted WHY lookup.
- Complete-bank consolidation with immutable versions and reopened/revised records; no per-transaction confirmation.
- Standalone Zelle/ADP +7-day payout purpose rule, using a dynamic WHY catalog; Tip and Tips are not converted to Payroll.
- Consolidation-aware export proof and historic purpose evidence.
- Included code is the **11 changed Bank-specific source artifacts**, not an independently buildable application or full dependency snapshot. The running container is the tested distributable.

## Why a blind production deploy would be unsafe
1. Production RF-One is the shared App Runner service `rfone-web`, currently running image `rfone-web:compensation-pr68-0ad48b5`, serving Registry, Compensation and other live functions. Replacing it with Bank r14 would remove/break those applications.
2. The Bank r14 runtime launches through `staging_bank_server.py`, a dedicated S3-backed SQLite wrapper which explicitly requires a `stage-` identity and `RF1 WORLD · STAGING` context. It cannot authenticate production users without a distinct production integration.
3. Live `rfone-web` uses `RFONE_DATABASE_URL` pointing to production PostgreSQL, while Bank standalone staging uses an isolated S3 SQLite file. Schema compatibility, migration, permission boundaries and data ownership must be tested separately. **Never copy the 3,299 staging movements over production records by default.**
4. Historical Bank production data must be backed up and preserved. New Bank needs a deliberate single source of truth and connection to the production navigation/authentication.
5. Bank must remain standalone, with a Bank-owned WHO catalog. Purchasing supplier data must stay optional.

## Required zero-collateral production gates
- Prepare a dedicated **production Bank** service and production-specific login/SSO from RF-One Owner, retaining strict role and tenant isolation; no staging secrets or `stage-` identity.
- Identify actual production Bank database, take encrypted snapshot, map WHO/WHY/WHAT and reconciled history, test integrity and idempotent migration on an isolated clone. Preserve old historical records and do not assume staging data may overwrite them.
- Run tests for import, enrichment, Zelle, PayPal, ADP, manual learning, WHO creation, accounting export, consolidated revision and rollback on cloned production data.
- Deploy the dedicated service without changing the `rfone-web`, Registry, Clover, Compensation, Tips, Kitchen or MyRF runtime images.
- Switch navigation only after authentication and data checks; verify service and rollback readiness.
- Merge integration source under main only after compatibility tests, then record exact production image digest and release verification.

## Existing staging evidence
- Staging service `rfone-staging-bank` healthy on frozen r14 image.
- Zelle +7 verified on 145 Pay movements; 324 tips unchanged, 629 manually protected decisions.
- Whole-bank consolidation backed by versioned snapshots and verified export checks.
- AI WHY lookup ranks only active reasons; private residential move → Owner Personal — Home; restaurant equipment move → Moving & Hauling Services.

This subtree is intentionally **not** wired into production startup. Merging it preserves the verified source without silently deploying Bank or affecting other RF-One modules.
