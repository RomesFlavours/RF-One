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


## Stage r1 release and r2 source-to-Management follow-up

- Source-collector r1 built and deployed to RF1W via AWS operation
  `644c3019ec644a92b279e2a5c986e573` (the operation succeeded).
  Subsequent unrelated `performance-efd57677-f02f807` and
  `performance2-efd57677-958aa36` images began replacing the staging
  image. Never roll back those releases by publishing the old r1 image.
- r1 stage UAT ECS task `91a112979a124341afdd1b601553e73f`
  passed Owner/Manager/Employee login and read-only inbox tests, as well as
  synthetic routed/unrouted Attention in an uncommitted transaction followed
  by rollback.
- Follow-up r2 ECR image `myrf-workflow-20261227-r2` was built
  successfully by CodeBuild
  `1b712ecf-f272-4270-af09-821dbabc97a3` on pinned
  `performance2` digest
  `sha256:f76a30fc84b439b453aed754781e2fcee6ae1e68316f2775dfdcb4e486f7a6d1`.
  The Docker build ran unit tests and source-hash checks before push.
- r2 adds a **manual, Owner-only, explicit** "Assign source review in
  Management" action. It checks that the source case is genuinely still
  open, that the assignee is a confirmed Management participant **and**
  authorized for the source Domain, locks the source row and rechecks
  a unique source reference to avoid duplicate tasks.
- r2 does not mark Bank/Compensation/Selection/Purchasing/Tips issues
  resolved and does not create new tasks through passive reads.
- r2 stage transactional ECS test task was launched:
  `fbd24a05efe04e629f4a4f11c39c084e`. The AWS connection then reached
  its per-user active-session limit before the test log/exit could be
  verified. **Do not claim r2 stage/UAT succeeded** on this basis.
- r2 deployment to App Runner **not performed** as this review was paused
  by concurrent staging releases and the UAT result could not be retrieved.
- No main merge or production deployment occurred for collector/follow-up.

## What still prevents "complete" cross-module collection

The local RF1W staging DB contains 0 rows in its historical
Bank/Compensation/Selection/Purchasing/Tips/Attention tables even when
the standalone apps have their own business data. Therefore these
source counts are correctly presented as **partial source visibility**.
Real authenticated cross-service producer contracts remain required.

The missing work is source-specific, not MyRF UI:
1. Bank standalone: authoritative unresolved WHO/WHY, exceptions and review
   decisions pushed (or securely read) with a stable transaction reference.
2. Purchasing standalone: PO/Receiving anomalies and Invoice–Bank review
   events. Inventory physical movements remain strictly under Inventory.
3. Selection and Compensation standalone workflows: authorized review,
   approval, follow-up and completion events with real owner identity.
4. Kitchen Board/Call and POS: time-sensitive Help, ticket blocked/ready,
   and synchronization exceptions from their operational services.
5. Registry/Organization: full scope/cross-site authorization, missing
   assignee resolution, and Attention routing for each new producer.
6. Every producer must pass end-to-end tests against its own authoritative
   staging data, then populate MyRF and Daily Brief without fake tasks.
