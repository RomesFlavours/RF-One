# Compensation / Bank payroll release

Production DB is already at mg3_20261227. The three previously released RF Management migrations are included byte-for-byte from the management release branch to preserve the existing migration chain; no management schema is re-applied on that database.

The additive Compensation migration follows mg3. Build the Web overlay on the current production Web image; use the exact-context Bank source patch against the current separate Bank image. The deployment files in RF-One Web/deploy/compensation_bank are the build inputs; prepare a source archive with web, store, migrations and bank directories from the changed files and the two Dockerfiles, migration task and incentive test.

The one-time task operates only inside AWS. It reads only ADP evidence from the private Bank snapshot on ephemeral task disk, validates original digest and totals, inserts originals into Compensation, then publishes an aggregate projection. No Bank records are modified or exported. Separate environment-specific S3 configuration grants Compensation write and Bank read only.

Before merge and deploy, validate source reports, single migration head, production image compatibility, test on an isolated staging DB, reconcile migrated totals, verify authenticated WP/MD payroll and Bank read-only flow. Keep staging and production data separate.
