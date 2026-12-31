# MyRF — Dashboard and navigation UX consolidation

## User intent
Eliminate the accumulated short links *above* the MyRF Owner personal
dashboard, without removing any capability. Provide a calm, unified
responsive home that prioritizes scheduled work and Attention over
administrative destinations.

## Presentation
1. **Compact hero**: RF-One environment, MyRF role/identity, date,
   My Schedule, help and logout; jump links to real page sections.
2. **Today → Attention**: the existing My Work and Operational Inbox
   in an adaptive desktop two-column / mobile single-column layout.
3. **Personal dashboard**: preserve Daily Brief, tasks, decisions,
   Management Control and team summary according to current grants.
4. **Connected to MyRF**: the already-verified dynamic connected source
   module cards; no Bank/Purchasing false claims.
5. **RF-One modules**: preserve the full existing authorized app/module
   navigation, which is distinct from source integration.
6. **Tools & administration** at the bottom: Performance Control, Owner
   Control Center, Owner's separate Acquisti staging link, collapsible
   mobile biometric/device/push setup, original Administration/Settings/
   Services cards. No top-of-page duplicate shortcuts.

## Invariants and safeguards
- No edits to Registry, Organization, Project Management, Training,
  MyRF task queries, Operational Collector, Performance Control,
  Control Center, POS, Bank, Purchasing or other domain services/models.
- No schema changes, no task/assignment changes, no production deploy.
- Existing domain grants, source links, Help modal and CSRF logout
  preserved. Purchasing staging shortcut is limited to Owner since
  the current standalone staging service is restricted to that role.
- Mobile setup continues to use exactly the existing `mobile_home.html`
  with the same IDs and controls; it is simply moved into a collapsible
  "Mobile, accesso e notifiche" area.
- Base image digest is pinned; reject deployment when another source
  image became active during the process.

## Tests
- Build-time template invariants and CSS responsive/focus checks.
- Staging authenticated Owner/Manager/Employee page render and
  authorized-link visibility. Verify modules and all controls remain.
- AWS App Runner status RUNNING / operation SUCCEEDED + HTTP smoke
  after deployment.
- No merging into main or production until Owner accepts staging.
