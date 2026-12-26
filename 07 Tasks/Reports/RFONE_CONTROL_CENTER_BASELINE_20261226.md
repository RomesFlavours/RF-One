# RF-One — Project-wide Control Center baseline and audit (2026-12-26)

## Scope and evidence
A read-only general inventory of **36 components**, including planned, designed, implemented, staging-only and production-footprint work. This is a baseline reconnaissance, **not** a line-by-line code audit or a functional E2E certification of all components.

Sources inspected:
- GitHub `RomesFlavours/RF-One`: `main` repository tree (2,886 entries at examined commit `3b19b2b32d72f25b0f22c9e2bc65e2c8d758acb1`), `AGENTS.md`, `CLAUDE.md`, `README.md`, `PROJECT_STATE.md`, RF-One Web Home/authorization/Domain registry, `Development Journal` documentation and current open/merged PR metadata.
- AWS account: read-only App Runner, ECS cluster, RDS, DynamoDB table, Lambda, ECR and S3 inventory in `us-east-1`; no staging or production data mutated.
- Product Owner decisions from project chats, explicitly distinguished from runtime evidence.

## Direct runtime observations
- `rfone-bank`: App Runner RUNNING, image `rfone-bank:bank-r14-production-20261226-r1`; production r14 release/SSO described in merged PR #93.
- `rfone-web`: RUNNING with Bank production SSO bridge image `rfone-web:bank-r14-production-bridge-20261226`.
- `rfone-staging-bank`: RUNNING, image tag `bank-why-ai-search-20261226-r14`. This does **not** mean all staging Bank experiments were merged into production.
- `rfone-purchasing-standalone-staging`: RUNNING, image `po-v1-20261226-r1`; PR #88 open draft, acceptance and production promotion outstanding.
- `rfone-staging-talent-preview`: RUNNING, image `rftp24-preview-068ae3339334`; production status unverified.
- `rfone-staging-management`: PAUSED during read; a working management flow was **not** established by this observation.
- `rfone-staging-world`: **initially** OPERATION_IN_PROGRESS, then **RUNNING** on the follow-up read; latest UPDATE_SERVICE operation **SUCCEEDED** (2026-12-26 15:20:24 UTC). Browser workflows and MyRF role data remain unverified by this service check.
- `rfone-tips`, `rfone-selection`, `rfone-training`, `rfone-kitchen-board`, `rfone-kitchen-call` and other listed RF-One services: App Runner RUNNING; this proves service presence, **not** end-to-end functional acceptance.
- Three RDS PostgreSQL instances were reported AVAILABLE. This was only a resource-status check, not a SQL content audit.
- `PROJECT_STATE.md` is explicitly a dated state index. Its Bank/Training claims cannot override current AWS and merged release evidence.
- `03 Software/Releases/RF-Bank-r14/README.md` still describes a staging-only freeze, while merged PR #93 and direct AWS observation show that a separate production cutover occurred later. Both facts should remain in their proper chronology.

## Correlation and architecture rules
1. **Bank is independent**; its WHO and WHY catalogs are Bank-owned. Supplier records in Purchasing are optional evidence, never a prerequisite for Bank reconciliations.
2. **Talent Profiling standalone quiz** must work independently of full Selection/Training integration; those links are optional.
3. **Registry is the authority for people and roles**; Clover is an external connector, with merchant-scoped employee mappings and no fabricated cross-merchant identity equivalence.
4. **MyRF released-only frames** need real data and deployed sources. Project tasks and Organization may power specific frames; unreleased Management/Spending Review/Purchasing feeds must not render fictitious results.
5. **Purchasing** owns supplier, invoice, PO and receiving workflows; a future Bank reference is bidirectional/optional. Supplier sending and certified-consumption shortage warnings remain planned, not silently released.
6. **Compensation**, Tips, ADP and Mercury have distinct responsibilities; successful sandbox payment tests are not evidence of real payouts.
7. **Core/Domain/Product/Runtime** remain separate; the Control Center is a diagnostic system capability and does not redefine their meaning.

## Priority review items
| Priority | Finding | Next verification |
|---|---|---|
| P2 | Staging-world deployment operation completed successfully, but role-based flow remains unverified | Smoke-test Owner/Manager/Employee using real staging data |
| P1 | Management staging service was PAUSED | Check intended endpoint, test source of MyRF responsibility/task feed, avoid treating as production |
| P1 | Registry ↔ Clover multi-site identity may have open draft integration branches | Check deployed image, exact commit, 2-merchant identity, retries, and data-level invariants |
| P1 | Published Bank differs from frozen staging snapshot narrative | Record canonical release manifest and show production r14 alongside unmerged newer staging changes |
| P2 | Purchasing V1 staging verified by PR evidence but not operator-accepted | Confirm real PDF item source crops, user corrections, PO, receiving and boundary with Bank |
| P2 | MyRF scheduled execution dates remain not deployed per PR #89 | Isolated migrations, browser tests and role security |
| P2 | Talent Profiling prototype/staging exists; independent live assessment remains to verify | Test standalone quiz/profile without waiting for all RF-One runtime data |
| P2 | Development Journal is manual and not linked automatically to GitHub/AWS | Introduce evidence crosswalk with human-reviewed acceptance, never automatic promotion |
| P3 | Recruitment, voice booking, spending/Pareto feed, predictive PO warning remain planned | Assign actual implementation milestone only after functional specification |

## First software slice in feature branch
- `control_center_catalog.json`: unique component inventory, dependencies, optional integrations, evidence links and next verification.
- `control_center_logic.py`: cycle validation; explicit Owner-initiated read-only AWS and GitHub probes; drift and evidence reconciliation; no status autopromotion.
- `control_center_routes.py`: admin-only GET and CSRF-protected POST refresh. No database or infrastructure writes.
- `templates/control_center.html`: searchable components, status dimensions, upstream/downstream links, observations and anomalies.
- A Home link only for administrators, plus isolated logic tests.

**Update semantics:** an AWS RUNNING service is only a footprint observation. A merged PR is only a Git state. A failed probe yields UNKNOWN, not an inferred PASS/FAIL. Business acceptance remains an explicit, separately evidenced decision.

## Explicit limitations / next acceptance gates
- Only GitHub PR presence and AWS App Runner service status are automatically probed in this version. The prototype does **not** execute all module E2E suites, reconcile SQL datasets, compare every Docker digest or infer product-owner approval.
- The collector needs read-only `apprunner:ListServices` permissions and outbound access to GitHub for full coverage. Missing access becomes an explicit uncertainty; credentials and financial data are never included in external probes.
- Baseline is versioned with the feature branch; probe results are displayed but **not persisted** to a new competing system. A later phase can integrate Dev Journal evidence and durable historical audit runs after acceptance.
- Runtime tests are provided in the branch but **have not been executed in this session**. No staging or production deployment, PR merge or AWS mutation is claimed.
- Independent review and staging acceptance are required before any production merge or deployment.
