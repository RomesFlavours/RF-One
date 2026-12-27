# Compensation / Bank payroll release candidate

Draft, not approved for deployment. This candidate ports Compensation terms, payroll navigation, and ADP archive ownership from staging. The Bank projection consumer is included, but the separate production Bank image integration remains to be verified.

Before merging or deploying:
- Confirm live migration head and apply the additive migration on an isolated test database first.
- Configure separate RFONE_ADP_PROJECTION_BUCKET and RFONE_ADP_PROJECTION_KEY for production and staging, with narrowly scoped permissions (Compensation write, Bank read only).
- Migrate only historical original ADP payroll reports within the AWS environment; do not copy or overwrite the Bank or Compensation database. Verify counts, digest and amounts.
- Verify the production Bank route and disable its ADP import/management only after verifying the migrated history and read-only projection. Preserve unrelated bank behavior and transactions.
- Test authorized user flows for WP/MD and production image compatibility. Independent staging and production data must remain isolated.
- Deploy only after the complete source and data migration have passed verification.
