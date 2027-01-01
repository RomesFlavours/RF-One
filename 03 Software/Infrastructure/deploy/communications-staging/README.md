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
