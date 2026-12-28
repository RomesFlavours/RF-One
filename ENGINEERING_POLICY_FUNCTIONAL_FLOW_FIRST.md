# RF-One Engineering Policy — Functional Flow First

**Version:** 1.0 · **Decision date:** 2026-12-24 · **Authority:** Product Owner  
**Scope:** All RF-One software, agent assignments, integrations, tests and releases.  
**Status:** Proposed documentation change until approved and merged. No implementation or release authorized by this policy alone.

## 1. Core rule

**First prove the ordinary business operation works end to end. Then add only the safeguards needed to keep it correct and safe.** A feature is not complete when a route exists, an interface renders, many unit tests pass, or an agent reports success. It is complete only when an authorized user can finish its agreed real-world workflow with the correct persisted result and the expected downstream effects.

Never use “process first” as an excuse to postpone mandatory access control, confidentiality, financial integrity, idempotency for money/external writes, auditability, or protection of production data.

## 2. Functional contract before implementation

For each increment, the Product Owner and ChatGPT agree on a short, explicit contract:

1. **Business goal and actor:** who does what and why.
2. **Trigger and source of truth:** where the operation starts; which system owns each datum.
3. **Happy path:** ordered user and system steps, including every relevant integration.
4. **Observable result:** what appears in the UI, what is persisted, and what the external system confirms.
5. **Required invariants:** identity, company/site scope, authorization, money, historical integrity and data isolation.
6. **Minimum failure path:** what the user sees, what safely retries, and what must remain pending for human resolution.
7. **Acceptance evidence:** specific executable end-to-end scenarios, including both Winter Park and Mount Dora where relevant.

Do not invent missing business decisions, statuses, approval gates or alternate paths. Escalate material uncertainty to the Product Owner.

## 3. Development order

**A — Main flow.** Implement the smallest coherent vertical slice from user action to persisted and integrated business outcome. Prove it on representative isolated staging data before widening scope. Avoid unrelated new tables, abstractions, background jobs or status machines.

**B — Real end-to-end validation.** Test with the actual HTTP/UI path, persisted records, cross-service transitions and provider sandbox or read-only reconciliation against real provider data as appropriate. Include retry, reload and cross-site checks. A unit test with a fake provider does not prove a live-provider integration.

**C — Proportionate protection.** Harden failures and exceptions only after the principal path is demonstrated, except for non-deferrable security, data-integrity and financial safeguards. Prefer one clear invariant at the owning boundary over several compensating scans, emails, banners or competing write paths.

## 4. Definition of done

A change is complete only when its report states:

- The exact approved business scenario and version/commit.
- End-to-end steps executed, environment, data provenance, actual outcome and independently observed evidence.
- Data before/after, where safe, and the destination system's confirmed result.
- Known exceptions and recovery behavior, including whether retries happen automatically or require a human.
- Verification in isolated AWS staging using the same intended code version, with production data and integrations protected.
- Independent review, plus explicit Product Owner authorization before merge or production deploy.

Mark items **NOT VERIFIED** rather than treating tests, reports, a successful deployment, or a running service as proof. No claim of operational completion without evidence of the complete process.

## 5. Complexity budget

Every new control, queue, scheduler, status, duplicate detector, warning, automatic job or abstraction must identify:

- The real failure/risk it prevents and its severity;
- Why an existing single source of truth or simpler mechanism cannot prevent it;
- Its operational owner, monitoring, safe retry/repair and removal criteria;
- Its impact on the normal user journey and dependencies;
- The acceptance test proving the new control does not block the main flow.

Prefer correcting the primary transaction or integration boundary to detecting its downstream errors afterward. Do not proliferate compensating controls for a broken happy path. Protect immutable history, valid authorization and external payment safety regardless of this budget.

## 6. Identity and external integrations

One canonical RF-One person identity; Clover employee identifiers must always be interpreted in their **merchant/site** scope. Registry is the authority for site roles; an accepted edit must have a clear eventual externally confirmed outcome or a visible exception. Avoid user-driven “save again” as the only recovery from a transient provider outage. If a side effect is asynchronous, require durable execution, bounded automatic retry and a truthful status, not only an in-process thread.

Never infer that a provider write succeeded from a local commit; never repeat an uncertain non-idempotent external creation or payment without reconciliation.

## 7. Agent responsibilities

- **Product Owner + ChatGPT:** define and approve the functional contract, architecture and acceptance criteria.
- **Claude (default):** independent **audit/review, diagnosis and limited analysis/documentation**; it does **not** autonomously implement new software, introduce controls or redesign workflows. Implementation by Claude requires a separate explicit task assignment.
- **Codex or designated engineer:** may implement an approved specification when assigned. An implementation must be independently reviewed by an agent/person who did not write the change.
- **Product Owner:** authorizes merge and production rollout. Approved staging-only technical development and tests follow the standing RF-One staging authorization, with strict isolation and reporting; do not repeatedly request approval for ordinary authorized technical steps. An audit-only request is never permission to modify code, data or deployments.

No single agent may self-certify a complex change merely because its tests passed. These assignments supersede older agent-role defaults in CLAUDE.md, AGENTS.md and README.md where they conflict.

## 8. Releases and environments

Develop locally without a persistent third operational database. Use production for real operation and AWS staging as a **separate parallel test world** with isolated DB, credentials, secrets and external operations. For paired production releases, deploy the same traceable code version to staging, validate each independently and report failures openly; never modify or refresh production data as a side effect of staging tests.

## 9. Existing code and technical debt

Do not rewrite whole modules on complexity measures alone. First inventory primary flows, real failures, data contracts, test coverage and deployed versions. Categorize each component **KEEP / SIMPLIFY / REWRITE / REMOVE**, with specific evidence and a migration/rollback path. Replace only bounded components behind stable interfaces. Use shadow comparisons and staged cutover, preserving IDs, assignments, permissions, history, tips, compensation and site separation.

**Decision principle:** reliable operational outcomes with minimal necessary complexity, not number of checks, classes, lines of code or green unit tests.
