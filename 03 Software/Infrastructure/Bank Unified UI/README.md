# RF Bank r14 — RF-One unified shell and same-origin /bank paths

## Goal
Replace the temporary AWS-host user-facing Bank experience with RF-One's standard visual chrome and same-origin URLs. Bank remains an independent App Runner service with its own DB, WHO, WHY, reconciliation logic and SSO cookie. All other RF-One modules remain unchanged.

## Four independently deployable overlays

| App Runner service | Previous image | New image |
|---|---|---|
| Production Bank `rfone-bank` | `rfone-bank:bank-r14-production-20261226-r1` | `rfone-bank:bank-r14-rfone-shell-20261226-r2` |
| Production Web `rfone-web` | `rfone-web:bank-r14-production-bridge-20261226` | `rfone-web:bank-r14-same-origin-20261226-r2` |
| Staging Bank `rfone-staging-bank` | `rfone-staging-foundation-web:bank-why-ai-search-20261226-r14` | `rfone-staging-foundation-web:bank-unified-rfone-shell-20261226-r15` |
| RF1W `rfone-staging-world` | `rfone-staging-foundation-web:home-acquisti-shortcut-20261226-r2` | `rfone-staging-foundation-web:bank-world-same-origin-20261226-r3` |

**User URLs**: production `https://rfone.romesflavours.com/bank/movimenti` and `/bank/instructions`; staging `https://ztfr9wqfvq.us-east-1.awsapprunner.com/bank/movimenti` and `/bank/instructions`.

## Visual changes (A)
- Bring the RF-One site header/logo/breadcrumb/module navigation back to the Bank Movimenti page by default; match the Compensation header styling.
- RF-One brand and breadcrumb return to the actual RF-One parent home (production or RF1W).
- Publish `How works`, an updated real workflow: import → enrich → classify → edit → consolidate → revise → export. No obsolete per-row confirmation guidance.
- Bank ledger remains full-width and independently scrollable. Existing WHO+WHY, Zelle+ADP, dynamic WHY AI search and consolidation are unchanged.

## Same-origin routing (B)
- `rfone-web` and RF1W authenticate every request using their **existing** BANK permission (staging retains the stage-owner restriction).
- One-time signed 90-second SSO ticket is redeemed **server-to-server** over HTTPS, yielding only a separate Bank session cookie scoped to `Path=/bank`.
- The browser remains on the RF-One parent host for every Bank route and Bank static asset.
- No RF-One session cookie is forwarded to Bank, no Bank cookie is shared with other RF-One modules, and the Bank AWS origin receives no direct user-controlled hostname or external URL.
- Asset requests are allowlisted; forms and AJAX use existing Bank endpoints under `/bank/`, including WHO creation, WHY AI proposals, editing, import and consolidate.
- Bank's dedicated App Runner, data and rollback versions remain independent.

## RF1W staging egress
RF1W's old VPC connector had no internet default route and restricted egress to PostgreSQL only. Its existing route tables, DB security group and subnets must not be changed. The dedicated `rf1w-bank-proxy-https-egress-20261226` CloudFormation stack creates new subnets, one NAT Gateway and an additional 443-only egress security group, and a new App Runner VPC connector which retains the original DB security group. Only `rfone-staging-world` uses this new connector. This has additional hourly AWS networking charges.

## Validation gates
1. Static patch guards and Python/JS syntax, exact prior image digest, no other module route changes.
2. Bank cloned data test: SSO, Movimenti, How works, RF-One backlink and expanded header.
3. Same-origin proxy test: SSO cookie scoping, CSS/assets, GET, POST, source RF-One cookie not sent, invalid paths rejected.
4. Live staging: both RF1W and standalone Bank RUNNING, /bank/... works without AWS Bank host navigation, full Bank UI + How works visible.
5. Live production: both production Bank and RF-One Web RUNNING, URL remains `rfone.romesflavours.com/bank/...`, Bank auth and save, other RF-One modules no 5xx.
6. Verify Bank production and staging S3 stores unchanged by UI-only release; never copy one DB over the other during this deploy.

## Rollback
- Production Web: revert to `rfone-web:bank-r14-production-bridge-20261226`.
- Production Bank: revert to `rfone-bank:bank-r14-production-20261226-r1`.
- Staging Bank: revert to `rfone-staging-foundation-web:bank-why-ai-search-20261226-r14`.
- RF1W: restore old image and original `rfone-staging-management` VPC connector. Only after verification, consider deleting the dedicated staging NAT stack.
- Do not drop the old shared Bank PostgreSQL tables, remove production SSO secrets or copy staging data during this UI/routing release.

All files in this subtree are source/build instructions. Merging them does not itself deploy other RF-One software.
