# RF Bank r14 — Production cutover record (December 26, 2026)

## Final state
**Released.** The shared production RF-One Web retains its existing production image layers and is overlaid only with the Bank SSO bridge and Bank URL retirement. Other applications are untouched.

| Component | Image / reference |
|---|---|
| Dedicated production Bank App Runner service | `rfone-bank` |
| Production Bank image | `418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-bank:bank-r14-production-20261226-r1` |
| Production RF-One Web image | `418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-web:bank-r14-production-bridge-20261226` |
| Previous production RF-One Web image | `418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-web:compensation-pr68-0ad48b5` |
| Official RF-One Bank entry | `https://rfone.romesflavours.com/bank` |
| Dedicated Bank App Runner host | `https://g42u5bw5i8.us-east-1.awsapprunner.com` |
| Image digest of frozen staging r14 source | `sha256:a3bff70f00cbc39f184a668b2429a038ff58f1eca4b0097fab6b4d18f2251866` |

## Data and rollback
- The **old** Bank in the shared production PostgreSQL database `rfone-dev` was snapshotted as RDS snapshot **`rfone-pre-bank-r14-20261226`**, status **available**.
- The new Bank is backed by its own encrypted, S3-versioned bucket `rfone-bank-production-418674484214-us-east-1`; its active SQLite state lives at `bank-production/private/state.sqlite3`.
- The full staging Bank state was copied byte-for-byte, preserving 3,299 transactions and related WHO/WHY/WHAT/history/enrichments. Comparison on December 26: source, active production, and initial archived copy all **25,415,680 bytes** and ETag `2633fc5cc27d094d840cbc3ebc07eccd`.
- Unmodified initial staging copy retained as `bank-production/private/staging-r14-initial-20261226.sqlite3`; S3 versioning enabled. Subsequent production writes are saved using conditional ETag matching plus history checkpoints.
- Old Bank *routes and writes* are retired on production RF-One Web. Old Bank Postgres tables are **not dropped**, as they may have cross-domain foreign-key dependencies; they are dormant/archival and provide rollback support. Dropping shared tables is out of scope and unsafe without separate schema impact analysis.
- To rollback the route cutover, update `rfone-web` App Runner to the exact previous image `rfone-web:compensation-pr68-0ad48b5`; do not delete or overwrite any Bank data. Production Bank state can be restored from S3 version history or the immutable initial copy. Rollback preserves the RDS snapshot and leaves all other production modules on their previous code.
- The new Bank uses **separate, AWS-generated production SSO and Flask signing keys**, dedicated App Runner instance IAM, dedicated private S3, one App Runner writer instance and one-minute-ish SSO ticket lifetime. No stage account or staging secret can authenticate.
- The production Bank home link remains under Administration and is routed through short-lived, single-use, signed HTTPS POST SSO after production RF-One's existing authenticated BANK domain permission check.

## Release verification
- New Bank production App Runner `rfone-bank`: **RUNNING**, `CREATE_SERVICE` **SUCCEEDED**; startup loaded 3,299 transactions.
- RF-One Web production App Runner `rfone-web`: **RUNNING**, `UPDATE_SERVICE` **SUCCEEDED**.
- Bank SSO security test: single-use issuance/consumption, replay rejection, stage username rejection PASS.
- Cloned Bank SSO integration: health 200, unauthenticated 303, signed POST SSO 303, authenticated Movimenti 200, replay 403 PASS.
- Cloned shared RF-One Web integration: old Bank GET redirects 303, protected SSO launch 200, verified token, all former Bank POST endpoints 410 PASS.
- Live HTTP smoke SUCCEEDED: Bank health 200, unauthenticated Bank GET 303, SSO GET 405, old Bank GET 303, SSO launch anonymous 302, production Login 200, legacy Bank POST 410, other production application paths not 5xx.
- Source is in GitHub; no merge of the obsolete experimental staging branches or migrations into the other production runtimes.

## Safety and scope
Bank is now a separately operated product. ADP, Clover, Compensation, Registry, Tips, Kitchen, Training, Purchasing and MyRF runtimes were not rebuilt or redeployed. The only change to the shared `rfone-web` production image is its Bank SSO routing code (plus the production SSO helper). An explicit deployment rollback path and both old/new data backups were retained.
