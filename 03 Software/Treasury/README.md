# RF-Treasury — Architecture and staging delivery contract (V1)

Status: **development branch / NOT deployed**. No real or sandbox payment is triggered by this code.

## Product decision
RF-Treasury is a cross-domain payment authorization and execution service.
Tips, Payroll/Compensation, Purchasing, and manual Treasury operators **request**
payments; no requester module may authorize or execute a transfer.
Treasury alone owns authorization, dispatch, provider status and audit history.
RF-Bank independently observes and reconciles the **actual bank transaction**;
a request or a 'sent' API response is not a posted bank statement entry.

## Interface V1
Tabs:
1. Overview — actual Mercury balances (only after read-only credential setup).
2. Requests — company, requester, source, amount, beneficiary, reason, date.
3. To authorize — approver queue, reject-with-reason, execution hold.
4. In progress — provider reference, status, exceptions.
5. History — immutable audit chronology, source request, evidence.
6. Accounts/Permissions — explicit paying company and Mercury source account mapping.
7. Manual transfers — same approval and audit flow as module-generated requests.

## Required persisted entities (staging database)
- treasury_payment_request: uuid PK, payer_company_id, requester_identity,
  source_module, source_reference, source_idempotency_key unique per company/module/source,
  recipient_ref, purpose, amount numeric(18,2), currency, status, version,
  created/updated timestamps; no raw bank routing data.
- treasury_approval_event: uuid PK, request FK, actor, decision, rationale,
  snapshot hash, timestamp; append-only.
- treasury_execution_attempt: uuid PK, request FK, provider, source_account_ref,
  immutable idempotency_key, attempt number, provider_transaction_id unique nullable,
  transport_result, timestamp. Unique request+attempt.
- treasury_status_event: uuid PK, request FK, old/new states, actor/provider,
  provider_status, timestamp; append-only.
- treasury_account_mapping: payer_company_id to explicit Mercury account id, enabled,
  authorization policy/version.
- bank reconciliation link: provider transaction id -> canonical FinancialTransaction
  only upon verified bank movement, never by date/amount alone.

## Minimum protected APIs
- POST /treasury/requests — trusted service identity, unique source id, Decimal amount;
  idempotently return the *same* existing request on re-submit; conflict for changed payload.
- GET /treasury/requests — authenticated scoped list.
- POST /treasury/requests/{id}/approve — Treasury permission, no self-approval,
  compare-and-swap version; approval only, **no money movement**.
- POST /treasury/requests/{id}/reject — reason required.
- POST /treasury/requests/{id}/execute — separately authorized Treasury execution;
  committed execution record and outbox before calling Mercury.
- GET /treasury/requests/{id}/events — immutable audit stream.
- POST /treasury/provider-observations — service-only, signed/verified provenance.

## Execution safeguards (mandatory before enabling Mercury live)
1. No token outside Secrets Manager. Separate staging and production credentials.
2. No automatic account selection; explicit company/source Mercury account.
3. Separate permission scopes: Treasury view / request / approve / execute / administer.
4. Approver cannot be requester; manual and module-generated payments obey same rule.
5. Owner-authorized risk/amount thresholds; immutable approval policy version.
6. Numeric Decimal serialized according to Mercury's current production API spec.
7. Durable idempotency + transaction-safe row locking + outbox, never blind resubmit
   after timeout; recover using provider lookup and persistent evidence.
8. Never treat 'sent' as reconciled; verify terminal state, reversals and bank postings.
9. Audit all actions, denied attempts and changing recipient/account instructions.
10. Block execution when live connector is disabled. Sandbox/staging has a mock
    provider with deterministic fake results; no real ACH.
11. Bank data and employee banking details remain permission-separated.
12. Independent security review before any payment token gains write permission.

## Implementation phases
- V0 (this branch): provider-neutral domain state machine and its unit tests.
- V1 staging: SQL migrations, secure server endpoints, role grants, request UI, fixtures,
  mock Mercury, two-company testing WP and MD, integration tests.
- V2: replace direct payout calls in Tips with Treasury request creation, then Payroll
  and Acquisti; preserve compatibility and avoid parallel payment paths.
- V3: Mercury read-only account visibility in staging. Later, after explicit authorization,
  live payments via Treasury execution gate only.
- V4: bidirectional Chase/Mercury transfers subject to each provider's capabilities.

## Current boundaries
Neither the presence of the payment connector on GitHub nor the running
`rfone-tips` AWS App Runner service proves money movement is enabled.
This branch does not include SQL migrations, authentication integration,
a live API/UI, AWS deploy, or Stripe/Mercury write configuration.
Do not merge this branch or expose it as an operational Treasury service
until these are completed and independently tested.
