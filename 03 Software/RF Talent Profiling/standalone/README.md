# RF Talent Profiling — Rev. 2.6 staging
Standalone management training pilot, preserving the exact Rev. 2.5 company-source question bank and native adaptive engine. Each participant has a durable identity, all attempts (including incomplete), replay-verified reports, append-only discussion history and comparisons within the same release. Owner sees all; reviewer sees only explicitly granted accounts. Individual credentials; forced first change; no shared access code. Disable/reset revokes sessions. All confirmed updates are written before acknowledgment.

## Staging archive
Private versioned encrypted S3 object holding a sealed SQLite snapshot; scoped App Runner runtime role, exact object, conditional writes by current ETag. No missing-archive fallback. Every protected request reads the latest archive; failed/conflicting save is not confirmed. Capacity 64 MiB (pilot only); versioning retains prior copies. LocalBackend is an explicit test fixture. Existing ephemeral Rev. 2.5 attempts cannot be reconstructed. No RF1 DB, Registry, or production access. A real RF1 database integration, backup/restore drills, retention and governance are future work.

## Run tests
Set PYTHONPATH to standalone and RF-One Data Store, install requirements and run `python tests/acceptance.py`. A one-time offline seed uses durable.seed(path, scrypt_hash, make_release()). Never commit the archive, credentials or live participant reports. The deployment uses RFTP26_BUCKET and RFTP26_ACCOUNT with the scoped task role, not static AWS credentials.

This tool measures observable response conditions, not personality or overall competence and is not validated for employment decisions.
