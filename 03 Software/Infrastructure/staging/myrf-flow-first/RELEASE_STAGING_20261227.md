# MyRF Functional Flow First — RF1W staging release

**Environment:** AWS App Runner `rfone-staging-world`, US East 1, stage DB `rfone_staging_management`.

**Image:** `418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web:myrf-flow-first-canonical-20261227-r1`

**Digest:** `sha256:eff85a486123442a20877d9deb7d91dbe250b18b27cd7c3221be0ca7ebcc3adc`

**Previous stage image:** `myrf-management-canonical-20261227-r3`, pinned digest `sha256:3717d8ee238e41a446611447313e0269a4e09b02b8985c210510869df90ea2e2`.

**Deployment operation:** `6960ef8f8aa145bc8322ca16adf4b9ac` — SUCCEEDED, service RUNNING.

**Staging links:**
- `https://ztfr9wqfvq.us-east-1.awsapprunner.com/myrf/staging` — original MyRF home with authorized module navigation and unified personal work.
- `https://ztfr9wqfvq.us-east-1.awsapprunner.com/myrf/schedule` — source-owned execution dates.
- `/management/personal/brief` — daily brief including planned execution, date/deadline differences and the existing attention, decisions, follow-up and verification information.

## What was shipped

1. Canonical personal work feed for Management, Project Management and Training; no duplicate task records.
2. Explicit PROJECTS grant required even for an assigned project task. Project tasks are filtered in MyRF Home, Management personal and the Daily Brief; the progress POST has an explicit domain permission check.
3. One work summary for MyRF Home and Daily Brief: scheduled today, scheduled execution date missed, due today or overdue, unscheduled work, plus deduplicated priorities.
4. The current r3 native scheduling architecture remains: updating execution date changes only `scheduled_date` on the exact source ORM record, after the route's assignment and authorization check.
5. Existing Registry, Organization, Management service, Project service, Training service, all database models, Control Center and released module navigation unchanged.
6. Bank, Purchasing, Inventory, Compensation, Selection, Kitchen, POS, Tips and other domains remain links or separate existing attention producers; they are **not falsely claimed to publish complete MyRF task flows**.

## Checks and evidence

- CodeBuild `b1856bf9-e077-4c2c-a2c1-7c2c8c3f36c1`: 5 code/contract tests PASS; source services and model checksums unchanged.
- ECS UAT task `e8065e739a0e4c25b0dfeff334cf4599`:
  - Owner: Management 2, Projects 0, Training 0.
  - Manager: Management 6, unauthorized Projects 0, Training 0.
  - Employee: Management 1, Projects 0, Training 2.
  - Native Management scheduled date changed within a transaction, deadline/completion unchanged, ROLLBACK PASS.
- ECS transactional checks `025f71815c1f49b3a12432262971161c`: Project and Training scheduled dates changed without modifying the other original fields; rollback PASS.
- CodeBuild unauthenticated HTTP probe `6d575f8d-9984-4f1c-b5e2-15caa7e54562`: `/health` 200, MyRF Home/My Schedule/Daily Brief redirect 302 to login, forbidden unknown path 403.
- App Runner deployment `6960ef8f8aa145bc8322ca16adf4b9ac`: SUCCEEDED, RUNNING.
- A browser-authenticated POST/IDOR scenario was *not* independently completed in this release; the source grant checks and row-level assignment checks were reviewed and staged, but do not label the HTTP POST regression as complete.

## Outstanding for the full goal

- Confirm PROJECTS grants for managers who are assigned projects but cannot open the module. Do not silently grant or show unauthorized records.
- Producers for Bank, Purchasing, Inventory, Compensation, Selection, Kitchen, POS and other domains must expose actual, authorized source events. Integrate through the central Attention/Management workflow and maintain their source record and verification evidence.
- Test each new producer end-to-end: source event → routed owner → MyRF → scheduled execution → source completion → independent verification → next briefing.
- No production deploy and no merge to `main`.
