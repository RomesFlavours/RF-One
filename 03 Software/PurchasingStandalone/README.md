# Purchasing V1 — Standalone (Functional Flow First)

This is a standalone application. **It does not import MyRF, Bank, Registry, Purchased or any shared RF-One database.** It has its own access control, its own DynamoDB data store, and private S3 original-file storage. It can be deployed and used without installing any other RF-One module.

## Standard user workflow

1. Create a canonical Supplier; add verified aliases. Create legal buyers and delivery locations independently, then associate each Supplier with the companies it serves.
2. Acquire one invoice from an original PDF, scanner, email attachment file (.eml), or ordered tablet photographs. All original bytes are preserved. The input-byte hash prevents duplicate acquisitions.
3. The asynchronous OpenAI invoice reader produces structured header and line data, complete/partial flags, per-field/line source page boxes and private image crops. This runtime never accesses Purchasing's database.
4. An authenticated operator sees the extracted value beside a **zoomable original crop**, can open the complete page, and checks every header field and every line (including zero-quantity rows). The confidence score is an explainable heuristic, **not a model probability**. Values are corrected before signing. A partial document or one with arithmetic differences is stored as PARTIAL/EXCEPTION, not VERIFIED.
5. The verified invoice is available in the archive. A second scan of the same commercial invoice cannot create a second VERIFIED invoice (conditional uniqueness).
6. Separately, Physical Receiving requires **observed**, not prefilled, quantities on every physical item. Shortages/overages require explanations, damage requires photographs, and receiving is operator-signed. Nonphysical invoice rows are excluded.

## Storage and isolation

- One isolated DynamoDB table with pk/sk and a 'by_kind' GSI; conditional writes for identity uniqueness and signed transitions.
- One private, encrypted staging S3 bucket for original PDFs/photos, AI results and image crops.
- One dedicated Lambda function for OpenAI extraction, called only by new invoice manifests; OpenAI credentials are read from Secrets Manager.
- One dedicated App Runner web service with standalone staging credentials; no registration in MyRF and no Bank integration in V1.
- No direct emails are polled without the mailbox's authorized credentials. Saved .eml attachments work now; automatic inbox pickup is a separate opt-in configuration.
- Domain and HTTP tests live under tests/. Use a disposable moto AWS simulator for the HTTP suite.

## Purchase Orders V1 (tablet-first, locally finalized)

Purchase Orders are a separate feature inside the standalone Purchasing application. Create a **DRAFT** for a verified Supplier, legal buyer and optional delivery location; add, reorder, remove or edit products, quantities, units, prices, item codes and notes. Supplier-company associations and buyer-site consistency are checked using the same independent Purchasing catalog. Save drafts multiple times with optimistic revision checks. On explicit **Finalize**, the PO becomes immutable/read-only, remains printable and records the operator and timestamp in its audit trail.

Prices are optional at the draft and finalized stages. Missing prices are marked **Pending** and do not silently contribute zero-cost line items. Totals are estimates on priced products only, with exact decimal money calculations on the server; printed POs show the outstanding prices. Finalization requires at least one positive-quantity product. **No outbound supplier communication, stock inference or Bank posting occurs in V1.**

The tablet interface uses touch-sized quantity buttons, add/remove/move product cards, a sticky estimated-total and save/finalize footer, and a browser-print-ready Purchase Order layout. The printable supplier version never contains internal notes.

Future release (not implemented here): pre-finalization shortages/warnings using item-sales and recipes plus certified/average consumption; then supplier-specific preferred communication channels and automatic PO dispatch with opt-in authorization and delivery status.

## Important controls

No Bank WHO/WHY reads, writes or automatic accounting decisions. Bill To is independent from Ship To. Human invoice verification never means physical receipt confirmation. Review and Receiving history is signed and immutable in V1, and additional modifications must be introduced as new signed revisions, not silent overwrites.

## Stage setup

Set PURCHASING_TABLE, PURCHASING_BUCKET, PURCHASING_LOGIN_CREDENTIALS (JSON secret with username/password) and PURCHASING_SESSION_SECRET. Deploy this image to its **own** App Runner service. Wire a **dedicated** Lambda image to the private S3 manifest prefix in the independent bucket. Use IAM least-privilege permissions and S3 public-access block. Never point the standalone app at a Bank/MyRF database or reuse their deployed service.

Check /health separately from a signed-in app flow. Run the full HTTP test suite before any production consideration.
