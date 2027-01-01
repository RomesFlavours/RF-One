-- RF-Treasury staging-only schema; apply explicitly to ISOLATED STAGING DB.
-- Do not apply in production. No mercury tokens, no provider write execution.
CREATE TABLE IF NOT EXISTS treasury_payment_requests (
    id UUID PRIMARY KEY,
    payer_company_id VARCHAR(64) NOT NULL,
    source_module VARCHAR(40) NOT NULL,
    source_reference VARCHAR(200) NOT NULL,
    beneficiary_reference VARCHAR(200) NOT NULL,
    purpose VARCHAR(200) NOT NULL,
    amount NUMERIC(18,2) NOT NULL CHECK (amount > 0),
    currency CHAR(3) NOT NULL DEFAULT 'USD' CHECK (currency = 'USD'),
    status VARCHAR(32) NOT NULL DEFAULT 'PENDING_APPROVAL'
        CHECK (status IN ('PENDING_APPROVAL','APPROVED','REJECTED','CANCELLED',
            'EXECUTING','SUBMITTED','COMPLETED','FAILED','REVIEW_REQUIRED','REVERSED')),
    requested_by_id INTEGER NOT NULL,
    approved_by_id INTEGER,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(payer_company_id, source_module, source_reference)
);
CREATE INDEX IF NOT EXISTS treasury_payments_status_created_idx
    ON treasury_payment_requests(status, created_at DESC);

CREATE TABLE IF NOT EXISTS treasury_payment_events (
    id UUID PRIMARY KEY,
    request_id UUID NOT NULL REFERENCES treasury_payment_requests(id) ON DELETE RESTRICT,
    event_type VARCHAR(32) NOT NULL,
    actor_account_id INTEGER NOT NULL,
    from_status VARCHAR(32),
    to_status VARCHAR(32) NOT NULL,
    notes VARCHAR(500) NOT NULL DEFAULT '',
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS treasury_payment_events_request_idx
    ON treasury_payment_events(request_id, occurred_at, id);

-- Execution + provider observations intentionally NOT enabled until a verified
-- Mercury connector and durable outbox/idempotency boundary are implemented.
-- Actor ids are validated through RF-One server-side session on every request.
