# RF Communications Desk — Staging UAT v1 (2027-01-01)

## Approved scope
Rome's Flavours Communications Desk collects web communications (Google Reviews, Yelp, email, Messenger, Instagram, WhatsApp, Website, OpenTable, other), across Winter Park and Mount Dora, into one inbox. Views: Inbox, Customers, History & Analytics, Settings. All activity requires the existing RF-One login. **AI Response is a visible nonfunctional placeholder** until the Product Owner approves the separate response policy.

## What this first UAT build actually supports
- RF-One owner/admin gated navigation inside the stage-world web shell; no new login.
- Unified conversation list with location, provider, status, search, selected detail in the same screen.
- Manual creation of **synthetic test communications only** and idempotent WP + MD samples.
- Save internal reply draft, processing status, assignment and internal follow-up note; audit events stored as separate immutable records.
- Separate customer view with explicit contact references only; never merge identities by name.
- History and per-site metrics calculated from real staging-table data, always labeled test-only.
- Settings list of supported provider categories, each explicitly **not connected**.
- Staging-specific DynamoDB storage and IAM permissions. No reads/writes to production databases, no migrations, no customer contact.

## Explicitly not active (do not claim otherwise)
- No Google, Yelp, Meta, email, WhatsApp, OpenTable or website API login/synchronization.
- No sending, publishing, automatic reply, AI suggested reply, sentiment analysis.
- No automatic MyRF task creation, Registry assignee picker, multi-company contact matching, or production use.
- Manual draft is NOT a reply; 'Completed' is operator-recorded handling only.
- UAT permissions use owner/admin of the RF-One account. Production granular Registry authorization must be specified before release.

## Storage and deployment
- Dedicated AWS DynamoDB table: `rfone-staging-communications-uat`; primary key `id`, secondary index `parent-index` for activity events; no secret values in Git.
- Staging image extends the exact existing `rfone-staging-world` ECR image with an overlay, preserving all concurrent features.
- App routes are registered only with `RFONE_STAGING_WORLD_MODE=1`.
- No merge to `main` or production deploy.
- Environment: `RFONE_COMMUNICATIONS_STAGE_TABLE=rfone-staging-communications-uat`.

## UAT checkpoints
1. Owner logs into stage-world and opens `/communications` via the Home card.
2. Settings > Load WP + MD test conversations. Repeated click does not duplicate.
3. Inbox: filter WP (Google), MD (Yelp and Email), source, status and search.
4. Open item; save draft, note, assignment and status. All changes persist, no outbound sends.
5. History shows changes and both sites; Customers shows independent unknown identities.
6. AI Response is a placeholder; Settings providers remain not connected.
7. Unauthorized/anonymous requests and non-staging environment refuse access.
8. No production service/image/table changes.

## Future separate decisions
Connector-specific permissions and provider agreements (especially Yelp), real data retention and privacy policies, granular Registry authorization, MyRF action mapping, duplicate provider-ID rules and the AI Response design must be approved before activating live data.

## Independently hosted, direct-link synthetic preview (2027-01-01)
- Active staging service: `rfone-staging-communications-preview` at `https://skxewmzb3p.us-east-1.awsapprunner.com/communications`.
- Release image: `rfone-staging-foundation-web:communications-direct-uat-20270101-r2`. This runs a minimal isolated Flask entry point, **not** RF-One's general web app or shared staging-world service.
- Public direct-link preview is intentionally **synthetic-only**. Do not input real customer names, private messages, financial data or credentials. This service has no RF-One production database, no Registry, no active connectors and no outbound sending. Its AWS task role is limited to the dedicated `rfone-staging-communications-preview` DynamoDB table.
- No login required. Non-staging production features must **never** inherit this bypass. The normal authenticated staging application remains separate for data-bearing collaudo.
- Verified with a live browser: Inbox, Customers, Analytics, Settings, WP/MD filters, Google review detail, AI placeholder and saving an internal-only test draft; no login prompt or external sending.
- This service is a temporary UI/flow UAT instance: stop/delete the service after the Product Owner's trial to avoid continued running cost.

## Manual intake: paste or screenshot (v1.1 UAT)
- **Inbox > Add communication manually** is a first-class intake alongside future automatic connector imports. Choose WP/MD and a source channel. Provide pasted text, a JPG/PNG/WebP screenshot (including Ctrl+V from the clipboard), or both. Add fictional sender, title, optional rating and reference.
- Image-only submissions are supported and preserve the original screenshot, but **OCR/text extraction is not active in this UAT**. Image text is not silently invented and requires a separately approved transcription capability.
- Images are validated and re-encoded by Pillow to sanitized JPEG without metadata (4 MB input cap, 12 MP pixel cap, max 1800 px dimension). Private S3 with public access blocked, server-side AES256, and 14-day image expiration. The staging-specific App Runner task role only accesses the /manual/* prefix in the dedicated bucket. Images are served through the preview application, not through public S3 URLs.
- Source and intake method are stored separately so manually entered communications can coexist with future automatic ingestion without pretending to be provider-authenticated.
- **Synthetic-only/no-login preview:** do not enter real guest names, private conversations or confidential images. Real data intake must use the authenticated RF-One environment with authorization policies; this preview is for testing the interface only. No AI generation or external publication has been activated.

## Screenshot-first AI review capture (Rev. 1.2 UAT)
- The main Inbox now begins with one paste/drop/click screenshot area. Pasting a PNG/JPEG/WebP automatically starts a real AWS Bedrock Amazon Nova Lite vision extraction (bounded to 5 analyses per browser session and 30 total per UTC day in the exposed synthetic preview). There is no form to fill before pasting.
- Extracts review date only when complete and visible (ISO), 1–5 stars only if visible, the full verbatim guest review text, any people mentioned by name, a BOH/FOH/BOTH/NONE/UNKNOWN topic classification with evidence, and source/location if identifiable. Missing or uncertain fields remain empty; the operator verifies or corrects the result before one Confirm & Save action.
- BOH/FOH reflects the content of the complaint, not any individual employee's culpability. The processing includes a conservative dual-issue safeguard for explicitly reported cold/undercooked food plus long waits/poor service, and never assigns blame based solely on an employee name.
- In this public no-password **synthetic-only UAT preview**, the Registry check uses fictional sample records (Giulia Rossi / Marco Bianchi / Sofia Conti) and is clearly marked DEMO. These are not real employees. Linking real RF-One Registry data requires the authenticated internal staging service with permitted access and cannot safely be exposed through this public preview.
- The screenshot is sent to Bedrock for extraction only after paste/selection, and remains private in the isolated staging image bucket when the user confirms. No reply generation or publication is enabled; the AI Response placeholder remains unchanged.
- Extraction model permission is scoped to `bedrock:InvokeModel` for `arn:aws:bedrock:us-east-1::foundation-model/amazon.nova-lite-v1:0`, attached only to the dedicated preview role. Provider connections remain disabled.
- User acceptance: paste screenshot → automatic AI extraction → optional corrections → Confirm & Save → unified Inbox, retaining screenshot, analysis, and demo Registry matches. Live synthetic OCR test and backend tests are tracked separately from deployment status.

### Live AI verification (2027-01-01)
- **Build:** `rfone-staging-image-build:6955284e-61d7-48a8-971a-536753ab30cc` — SUCCEEDED.
- **Staging service:** `rfone-staging-communications-preview` RUNNING, image `communications-direct-uat-20270101-r5`.
- Real Bedrock Nova Lite inference on a fully synthetic screenshot correctly extracted `2026-12-30`, `2 stars`, all guest review sentences, source Google, Mount Dora and mentioned name Giulia. Synthetic Registry matching found fictional `Giulia Rossi` (DEMO); dual-issue safeguard correctly yielded BOTH for cold carbonara and slow table service.
- Confirm & Save persisted the reviewed fields in the synthetic staging Inbox and retained the private screenshot; outbound status remained Not sent.
- **Not yet connected:** real Registry data, provider imports, production customer records, AI reply generation or outbound replies. The no-login URL must remain synthetic-only.

## Rev 1.3 — Deep review understanding and editable analysis guidance

Product Owner requirement: analysis must interpret the underlying operational meaning
of reviews, not just transcribe date/stars/text or classify overall sentiment.

- Two AI stages: (1) faithful image transcription/metadata; (2) text-based
  granular dish mentions, positive and negative aspects, guest expectations,
  specific evidence, BOH Kitchen standard checks, FOH educational hypotheses,
  managerial verification questions and **educational talking points only**
  for a future human-approved response.
- Treat positive star ratings and specific criticism independently.
  A 5-star review can still include an important portion/expectation concern.
- Explicitly label quotes as evidence and assumptions as hypotheses; no
  discipline or fault determination based on employee names.
- A pasta portion complaint is not proof of a too-small plate nor proof the server
  failed to explain the four-course Italian dining model. Verify actual approved
  Kitchen standard; consider FOH education separately.
- Dish recognition is NOT falsely represented as connected to the real Kitchen.
  Public no-login preview matches names only to a clearly marked DEMO training
  menu illustration. A private, authorized read-only Kitchen catalog/Registry
  connection is needed before claiming confirmed Kitchen matches or employee identity.
- Review Analysis Instructions page: `/communications/review/instructions`,
  linked from Settings and the import modal, with four editable topics
  (Italian meal model, Kitchen standards, FOH explanations, educational points).
  Each revision is persisted to a dedicated staging database and affects only
  future analysis; historic records retain their original saved findings.
  This **public synthetic-only preview** does not contain real staff or guest data.
  Production requires authenticated manager authorization and a proper version
  transaction/audit trail, not the public preview's simplified workflow.
- Existing AI Response remains ONLY a placeholder: the analysis identifies
  relevant educational facts, but NEVER writes/publishes an actual reply.
- Test evidence: successful real AWS Bedrock analysis of a clearly fictional
  5-star review with named dishes, warm service, and a wish for a larger pasta
  portion. The findings included Kitchen portion verification and FOH explanation
  hypothesis, and saved the structured analysis to the staging record.
  UI and safety checks plus alias/deduplication regression tests pass.
- The independent preview uses immutable ECR image
  `communications-direct-uat-20270101-r9`. Never merge to main or deploy production.
