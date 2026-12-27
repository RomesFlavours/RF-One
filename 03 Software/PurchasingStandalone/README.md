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

## PO-first Receiving + Inventory V1 (2026-12-26)

**New authoritative physical flow: Finalized Purchase Order → signed Receiving → Inventory.**

- The existing Purchase Order tablet editor remains. Supplier, legal buyer, location, product lines, quantities and units are preserved in a FINALIZED PO; any later physical delivery reads this order.
- Under **Receiving**, operators enter delivered quantities NOW for every PO line. Values are deliberately blank (never copied from the PO), with separate damaged quantity, reason and photo. Shortages, overages and damage create a Purchasing Manager alert **inside this standalone Purchasing app**. This version does NOT email, text or notify the manager in MyRF; those routes are future integrations.
- Multiple partial deliveries are supported. Each receipt has a signed immutable ID. The same ID cannot post twice. If later goods fulfill the PO, open shortage alerts resolve. The Purchasing Manager may close remaining shortages with a documented decision **without inventing stock**.
- Accepted quantity = physically delivered minus damaged. PO Receiving and Inventory movement commit in **one DynamoDB transaction** across two staging tables. A failed or duplicated transaction cannot post only one side.
- New independent DynamoDB table **rfone-inventory-standalone-staging** (same physical schema pk/sk + by_kind GSI): canonical provisional commercial product identities PRODUCT#id; supplier exact identity locks SOURCEKEY#digest; immutable inbound movement batches LOCATION#location/STOCK#timestamp#receipt_id.
- Location balances are derived with strongly consistent reads from the immutable signed PO Receiving ledger. Numbers represent **recorded goods received**, NOT certified current on-hand stock. Initial stock counts, recipe consumption, wastage, transfers and adjustments are NOT yet implemented.
- Product identity is **Supplier + exact SKU + purchase unit**, or **Supplier + exact normalized description + purchase unit** without SKU; no fuzzy merging. Products are marked UNMAPPED_TO_KITCHEN. Do not assume cases, bags or bottles are equal across different suppliers; the future connector will confirm product specifications and conversions.
- A PO may be finalized without a destination; the physical Receiving requires selecting a site owned by its legal purchasing company. The first delivery locks that site for subsequent partial deliveries.
- Invoice documents are for **commercial checks** only. The former POST /invoices/<id>/receive returns HTTP 410. Old historical invoice-based receipt artifacts are left read-only and **never loaded into Inventory**; there is no invoice-to-stock API.
- All code and testing are staging-only; no Bank, Kitchen, MyRF or shared production DB writes. Automatic supplier dispatch and recipe/sales-driven shortage forecasts remain later versions.

### Deployment requirements
Define `PURCHASING_INVENTORY_TABLE=rfone-inventory-standalone-staging` in the standalone App Runner service. Grant its instance role GetItem/Query/TransactWriteItems on that table and its by_kind GSI. The existing Purchasing table is unchanged. The separate Inventory table must exist BEFORE deploying this image. Run the full GitHub Actions and real staging HTTP test before releasing.

## Kitchen Items → Purchase Orders (staging connector, 2026-12-26)

- **Kitchen remains authoritative:** the canonical RF-One Kitchen PostgreSQL database owns `kitchen_configuration_items` (section `COMPONENT`) and `kitchen_recipes` (kind `dish`). The read-only SQL exporter uses a transaction explicitly marked `SET TRANSACTION READ ONLY`, and a dedicated ECS task role may only write the single private staging S3 snapshot.
- The private artifact `s3://rfone-staging-purchasing-v1-418674484214/kitchen-reference/private/catalog-v1.json` is generated by `rfone-kitchen-items-readonly-stage:2`. EventBridge Scheduler `rfone-kitchen-items-to-purchasing-stage-6h` refreshes every six hours. It contains IDs/names, no recipes/quantities/costs or personal information.
- The **tablet PO picker** shows two explicit groups: *Kitchen Components* and *Kitchen Dishes*. Search by the internal name. The PO line retains an unmodified Kitchen source identity `kitchen_kind`, `kitchen_id` and `kitchen_name`. Manual PO lines are still supported.
- Supplier item code, vendor product description, package, price, purchase quantity and unit **are not inferred**. The familiar Kitchen name is a label for ordering; picking a dish **does not** order its recipe ingredients or certify Inventory conversion.
- The server validates every submitted Kitchen ID and canonical name against the private read-only snapshot. Tampered or stale unknown IDs are rejected. The PO never writes to Kitchen or Bank. No supplier communication is sent.
- The synchronization uses only Kitchen production *read* queries, writes solely to the isolated Purchasing staging S3 bucket, and never modifies Kitchen or its database. Kitchen staging's reference tables were empty at the time of auditing, so the exporter uses the actual canonical Kitchen source, not fabricated staging records.
- **Do not merge or deploy to production** until visual tablet acceptance. The future supplier-product mapping, recipe consumption forecasting, shortage warnings, and supplier channel dispatch are separate projects.



## Purchase Planning V1 — tablet-before-PO (2026-12-26)

**Flow:** Kitchen names -> rapid physical count and buying selection -> certified demand, when available -> operator override -> supplier packages -> atomic DRAFT PO. No stock posting and no supplier communication.

- GET /purchase-planning lists the complete read-only Kitchen catalog. Components filter by default, optional Dishes/All/Selected, A-Z jump and instant search. Touching an item reveals its controls in-place.
- Operator chooses supplier, legal company, delivery location and 1–30 days to cover, counts physically available units and enters/overrides desired purchase units. Explicit units include ea, kg, g, lb, L and ml; no conversion is inferred.
- Registered packaging is learned by supplier and exact Kitchen Item ID: units per supplier package, package type and optional supplier SKU. On subsequent sessions it loads automatically. Whole-pack rounding uses Decimal arithmetic. Counted stock, requested units, rounded units and selected item IDs are preserved in the generated DRAFT PO.
- One supplier per Purchase Planning form and PO draft. Supplier communication, multi-supplier grouping and recipe-driven shortage warnings are future versions.
- An idempotency claim is committed in the same DynamoDB transaction as the PO, event, and packaging memory, so replay cannot generate duplicate orders.
- Statistical proposal is max(0, certified average daily consumption multiplied by requested days, minus physically counted available). Only fresh verified actual Clover sales and validated Kitchen recipe evidence in matching units is accepted. The optional S3 feed path is kitchen-reference/private/consumption-v1.json, with schema rfone.kitchen.certified-consumption.v1.
- On 2026-12-26, canonical Kitchen had 164 dishes with validation_status=pending; thus the stage feed is explicitly certified=false and contains no numerical proposals. The operator sees Unavailable and enters quantities manually. No heuristic or fabricated forecast.
- Planning counts are observational, not Inventory postings. Only PO-first signed Receiving changes physical stock; invoices remain commercial/financial checks.

### Tests and stage release
- 49 Python unit/domain/HTTP tests plus Jinja parsing and JavaScript checks passed on GitHub.
- Staging App Runner image: rfone-purchasing-standalone-stage:planning-tablet-20261226-r1; URL path /purchase-planning.
- Real authenticated AWS stage smoke with real Kitchen name Arugula, synthetic supplier SKU: 18 units on hand, 32 units requested, 10 per case -> four cases in DRAFT PO. Supplier pack memory persisted, duplicate submission returned same PO, Inventory movement count unchanged.
- CodeBuild audit: rfone-staging-image-build:13ed7314-3308-4f03-af89-41ba4627a747 SUCCEEDED.
- Staging only, no production deploy or merge, no supplier message, no Kitchen DB modifications.


## Purchase Planning V2 — compact shelf checklist (2026-12-26)

- One fast-scrolling alphabetical list of actual Kitchen Components and Dishes; A-Z flex-wrap automatically breaks letters into rows at tablet/mobile widths.
- Each line only has Save, Info, familiar Kitchen name, supplier units-per-package where recorded, last documented FINALIZED PO price where recorded, and a vertically scrollable shared 1–100 package-quantity selector. No checkbox, supplier/company/site choice or PO generation in this screen.
- Save persists a signed, versioned, globally unassigned Kitchen-item demand record under PLANNING#KIND:ID. Quantity is packages, not measured stock units. Each successful update produces an audit event. Optimistic concurrency prevents silent overrides.
- Info expands that row, loading recorded supplier details lazily: SKU, package contents, latest finalized PO unit price/date, supplier delivery days/hours if configured, and alternative suppliers. Unrecorded prices, schedules and associations are shown as missing, not fabricated.
- Supplier delivery days/hours are optional fields editable from the existing Supplier page; no external suppliers are contacted.
- The previous POST /purchase-planning/generate route is retired (HTTP 410). Supplier consolidation and automatic dispatch are later projects; Save does not create a PO.
- Certified sales-derived quantity suggestions remain unavailable while Kitchen recipes are pending validation. Inventory never changes from Planning saves.

### V2 staging audit

- 49 automated Python tests passed, plus Jinja/JS checks.
- App Runner isolated staging image planning-quick-v2-20261226-r1.
- Authenticated live AWS CodeBuild smoke rfone-staging-image-build:144fc2f8-23ed-4033-9d95-42d20278ace9 passed compact list/A-Z wrapping/1–100 selector/Info/Save. One QA test item saved 6 then updated to 8 packages; stale version rejected; no PO generated. Its saved record and two test events were deleted transactionally afterward.
- Production, Bank, Kitchen and Inventory data unchanged.


## Kitchen category correction — 2026-12-26

Purchase Planning and the Kitchen Item selector in Purchase Orders now distinguish
**Kitchen COMPONENT (ingredient/material)** from **Kitchen DISH (finished menu
dish/recipe)**. Only COMPONENT entries can appear in the purchasing item list,
be selected in the PO Kitchen picker, or be saved as a Kitchen-linked PO item.
Forged POST/Info requests referring to DISH are rejected on the server, not
merely hidden in the browser.

Do not remove the canonical DISH records from the Kitchen reference snapshot:
they remain needed for subsequent sales × recipes consumption calculations.
Likewise, a component such as "Cannoli Shell 5in" must remain available even
though the separate final-menu dish named "Cannoli" is excluded. The system
distinguishes by immutable Kitchen kind and ID, never by text substring.

The source Kitchen catalog snapshot contains 203 COMPONENT and 164 DISH items.
The corrected purchasable Kitchen choices are the 203 COMPONENT records; 
their supplier matching, package conversions and pricing remain separate facts
and must not be invented.

The correction also removes a duplicate hidden Kitchen ID field in the
pre-rendered existing-PO form row. 51 independent Python/HTTP tests passed.
Staging image: planning-components-only-20261226-r1. No production changes.


## Verified Invoice Supplier Products -> Kitchen COMPONENT -> Planner (2026-12-26)

**The Planner's entire list remains Kitchen COMPONENT, including ingredients never purchased.**
Invoices are only commercial enrichment, not a product-list source and not a source of Inventory stock movement.

- Original PDF/photos stay in private S3. OpenAI source reading remains separate.
- Operator visually checks every invoice field/line and can correct vendor item code and packaging text explicitly before signing. Only a complete, arithmetically sound VERIFIED invoice contributes commercial facts. PARTIAL, EXCEPTION and ACQUIRED invoices cannot update Supplier Products.
- Upon VERIFIED signing, each PRODUCT line is projected idempotently into a supplier-specific product key: Supplier ID + exact vendor SKU, or Supplier ID + exact normalized description + unit if SKU absent. No fuzzy name matching. Audit history preserves the original invoice ID, date, number, line index, code, description, unit, pack, quantity, price and amount.
- The latest non-empty verified price, packaging, and commercial unit are separately tracked according to the invoice date and exact source. Later older invoices do not overwrite newer facts. Each updated SKU retains its complete immutable invoice history.
- New Supplier Products screen lists unmatched verified commercial products. A human explicitly confirms matching each commercial item to an existing **Kitchen COMPONENT ID** (never a DISH). Mapping correction requires a reason. Future invoices with the same supplier SKU inherit this approved mapping.
- Purchase Planning lists ALL Kitchen COMPONENTS, even with zero purchases. It reads matching supplier details only from the linked VERIFIED invoice profiles. It no longer queries old supplier packaging saved with POs or quoted prices from FINALIZED POs. New/unmapped components display blank prices and packaging.
- The Info panel shows the most recently invoiced linked vendor product and verified invoice price/date, recorded pack and unit, known alternative vendors and supplier delivery hours/days. No Bank, PO Receiving or Inventory changes.
- Projection is retry-safe and auditable. If a signed invoice projection fails, the signed commercial invoice remains valid; the Supplier Products screen exposes an explicit button to reconcile prior VERIFIED invoices, without double indexing.

Staging only; no merge or production deploy. Visual acceptance is required before advancing the connector to automatic supplier ordering.
