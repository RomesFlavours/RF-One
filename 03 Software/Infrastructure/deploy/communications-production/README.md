# Communications Desk Rev. 1.3 — production release scope

## Safety-critical release procedure
1. Preserve existing `rfone-web` production image and service environment. Build an additive immutable image from the exact active production image; do not deploy from stale Git `main` or an out-of-date staging image.
2. Copy only the authenticated RF-One modules: `communications_routes.py`, `communications_production_adapters.py`, `review_intake.py`, `review_insights.py`, `review_guidelines.py`, and the two Jinja templates. Patch the current production `app.py`/Home using `overlay_prod.py`. **Never copy `preview_app.py` to production**.
3. Keep production behind the existing RF-One session and owner/admin gate; no public no-password review URL. Distinct DynamoDB `rfone-communications-production` and private encrypted S3 `rfone-communications-production-images-418674484214-us-east-1`, separate from synthetic staging.
4. The controlled adapter reads Kitchen dish names and Employee identity names from the canonical RF-One database for review matching only; never sends the employee directory to Bedrock. Names are tentative matches, not culpability. Real connector APIs (Google/Yelp/Meta/etc.) and outbound replies remain disabled; AI Response is still a placeholder.
5. Build with `build_production.sh`; require `production_smoke.py` to prove the real production app imports and anonymous /communications and review instructions redirect to RF-One login. Check production image digest, switch only `rfone-web` App Runner to the tested image with an additive runtime flag, confirm healthy status and authenticated UI without publishing a guest response. Roll back to the previous exact image if unhealthy.
6. Only then merge the reviewed PR to `main`. The source tree includes synthetic UAT implementation and diagnostics under `Infrastructure/deploy/communications-staging`, which are not part of production image.

## Functional scope
Inbox with review import modal, screenshot AI transcription + detailed semantic reading, date/stars/full text, positive and negative comments, individual dish references, BOH/FOH insights, educational opportunities, versioned Review Analysis Instructions, source screenshot, all separated by WP and MD. All interpretations are reviewable before saving. 
