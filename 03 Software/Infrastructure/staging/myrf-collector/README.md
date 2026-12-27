# MyRF — Operational Collector (RF1W stage only)

## Scope
A read-only, auditable source collection layer for the **existing** MyRF
role-based Home and Management Daily Brief.

1. Personal Attention: returns only Attention Items routed to this
   account's confirmed ActingIdentity. A routed item from a Domain without
   access has its sensitive reason hidden and asks the manager to resolve
   access. No fake tasks or new Attention items.
2. Owner review indicators: source-state counts for the records already
   available in RF1W PostgreSQL, strictly limited to Owner with Management
   Control authority and the corresponding domain grant.
3. Shows standalone modules that are *not yet publishing* to RF1W in the
   same view, explicitly marking their counts as **incomplete**, not zero.
4. Original MyRF module links, Registry and Organization ownership, Projects,
   Training, source-owned Scheduled Date and Decision Log remain unchanged.
5. No production integrations, no transfers, no payroll operations, no
   Inventory movement or fake task to make the screen look populated.

## Source signals
- Bank: `FinancialTransaction.review_status=REQUIRES_REVIEW`,
  `BankInvoiceMatch.status=PROPOSED`,
  `BankMonthlySourcePeriod.status=INCOMPLETE`.
- Compensation: `CompensationPreparationRun.status=CALCULATED`,
  unresolved `PayrollImportIssue`, unresolved payroll differences.
- Selection: unresolved reminders past due and confirmed interviews
  during the next seven days. Upcoming interviews are **informational**
  review indicators, not automatically assigned tasks.
- Purchasing: `PurchasingAlert.status=OPEN/ACKNOWLEDGED`; its separate
  staging application must still be connected explicitly.
- Registry: unresolved `RestaurantProfileReconciliationIssue`.
- Tips: `TipPaymentInstruction.status=NEEDS_ATTENTION` (some of these are
  already represented as Attention; counts may overlap).
- Kitchen/Board/Call, POS, Inventory, Wines and Development are listed as
  sources **still awaiting** an authoritative event producer where relevant.

## Workflow requirement for a true full integration
Each missing producer must emit an idempotent, structured
`source_domain/source_process_name/source_reference`, a real status,
site/company and expected action, and route it using
`AttentionService` and `Organization`. The user must complete the work
in the source module; Management verifies when appropriate, and MyRF
recomputes its daily brief. A link or a local-table count does not establish
this end-to-end workflow.

## Release
Use the exact running `rfone-staging-world` ECR image **digest** as the
Docker `BASE_IMAGE`. Build with CodeBuild, test with UAT Owner/Manager/
Employee and verify no confidential data are exposed outside granted
domains. Do not merge into production or overwrite a concurrent release.

## Verification criteria
- No changes to existing source business classes and state machines.
- No Owner finance/selection review exposed to Manager/Employee.
- Staging `/myrf/operations`: authenticated Owner sees actionable source
  counts and explicit incomplete-connector labels; other roles see only
  routed Attention.
- Test actual open Attention in a stage RDS transaction with rollback;
  verify Owner unresolved count and user-specific routed item, then
  leave the database unchanged.
- Preserve all module navigation and Control Center owner restriction.
