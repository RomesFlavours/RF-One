# RF-One Purchasing V1 — ACQ-004 / ACQ-005

**Status:** isolated implementation branch. No merge, no AWS deployment, no production writes.

## Approved workflow

Supplier delivery -> mobile photo(s) of invoice -> OpenAI document reading ->
explicit line-by-line receipt by identified employee -> quantity/damage exceptions ->
Purchasing commercial controls -> Bank consults Purchasing for WHO and candidate WHY,
and publishes confirmed payment status back to Purchasing.

Purchased owns the commercial source facts. Bank alone confirms financial matches
and final WHY. Invoice photo and receiving confirmation are **different evidence**.

## OpenAI invoice reading (ACQ-004)

- The new provider uses OpenAI Responses API with a structured JSON schema.
- Staging opt-in flag: RFONE_INVOICE_ENGINE=OPENAI. Production stays unchanged.
- Read OPENAI_API_KEY from secret/environment; optional RFONE_OPENAI_INVOICE_MODEL
  selects a vision-capable model. No Anthropic; no silent AWS Textract fallback.
- Incomplete, unreadable or inconsistent documents are routed for human review.
- Existing InvoiceIntake acquisition and Purchased persistence are reused.
- Phone images, scanned PDFs and PDF text are all supplied as actual source files;
  unverified extraction must NOT decide legal buyer, location or Bank WHY.
- Multiple mobile photos belonging to one document must be combined in order
  before interpretation. This remains a pending integration step.

## Receipt validation (ACQ-005)

- receiving_confirmation.py contains a deterministic validator for actual
  received quantity, damages, missing/excess items, and employee notes.
- A fee is never received physically. A zero-quantity invoice item remains in
  the document but is not prefilled as delivered.
- The validator deliberately does not write ReceivingRecord/ReceivingLine or
  Bank; a genuine authenticated user and company/location context are required
  before enabling any write endpoint.

## Blocking defects discovered in current code

1. Existing Supplier ORM is restaurant-scoped. ACQ-001 requires an RF-One-wide
   identity and many-to-many company associations.
2. The purchased_bridge default creates a fake Restaurant on ambiguous source.
   ACQ-002 forbids guessed buyer/site assignments.
3. Existing ReceivingLine SQL constraint treats any line without Purchase Order
   as unexpected, even if it is an actual invoiced item; this must be amended
   with a migration before we persist invoice-first physical receipts.
4. Existing InvoiceIntake reviewer role is self-declared. Receiving requires
   Registry/MyRF identity and real authorization.
5. Original photos and acquisition tracking currently live in local files/
   SQLite. They need durable staging storage and traceability across instances.

## Before staging release

- Replay the seven customer-provided PDFs (six scanned, BBC Wine digital PDF),
  comparing line and total accuracy against manually verified source truth.
- Test real tablet photos in WP and MD; ensure repeated photos plus emailed
  copies do not duplicate purchase documents.
- Require explicit employee confirmation of every actually delivered product,
  preserve exceptions and photographic damage evidence.
- Keep Buyer Company, ship-to Location and Supplier independently resolved.
- Validate isolation of staging DB, storage, credentials and security.
- Do not deploy to production without an explicit later release decision.

## Functional Flow First

Do not build catalog forecasting, separate purchasing ledgers, or parallel
accounting engines before the photo -> read -> confirm -> exception flow works.


## ACQ-001 / Bank standalone correction (Product Owner, 2026-12-25)

**Bank is an independently sellable bookkeeping product.** It owns ALL
WHO identities, overwhelmingly not commercial suppliers; none of its normal
features may require a Suppliers table, Invoice Intake, or Purchasing license.

**Purchasing** is an optional independently grantable product module and owns
the global Supplier catalog, aliases, per-LegalEntity commercial agreements,
existing restaurant-specific supplier links, invoices and receiving evidence.
It does NOT create, store or maintain Bank WHO/WHY records.

Bank can consult Purchasing **only if**:
1. the client has licensed/connected Purchasing;
2. Bank's native WHO resolver could not resolve the movement;
3. the optional service-to-service connector is configured and authorized.

Purchasing then returns supplier candidates and their evidence; even an exact
supplier match is NOT an accounting WHO, and Bank alone decides whether to
reuse or create its own WHO. No Purchasing response ever carries a definitive
WHY or changes a financial transaction. If Purchasing is missing, offline,
unlicensed or returns no match, Bank's native workflow proceeds unchanged.

Code locations: Purchasing's independent catalog is
RF-One Web/purchasing_master.py; the **provider-neutral** optional Bank port
is rfone_data_store/bank_reconciliation/optional_supplier_evidence.py. The
Bank-to-Purchasing service connector is not yet deployed or activated, and
must be implemented without requiring Purchasing to run Bank.

Staging release gate: only Purchasing data on the quarantined staging
database and the explicit PURCHASING domain grant. Do not alter production
nor the separate staged Bank service or its SQLite transaction state.
