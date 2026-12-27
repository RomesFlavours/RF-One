# RF-One MyRF — Functional Flow First Integration Contract

## Core principle
MyRF is the personalized operational gateway, not a second record-keeping
system for other modules. Registry maps one signed-in account to a confirmed
person; Organization defines positions, ownership and permitted scope.
Source modules keep their original task, state, due date, completion and
business evidence. MyRF presents what the user is authorized to act on.

## Three distinct integration levels
- **Navigation:** show a module only when installed, released for this
  environment, and allowed for the account. No implication that it is
  producing personal work.
- **Read adapter:** a tested source reports actual assignments with immutable
  reference `(source, id)`, title, status, due date, permitted deep link,
  current assignee identity and location/company scope when appropriate.
- **Action workflow:** an accepted operational event generates or relates to
  a verified assignment/Attention Item at the owning module, is acted upon
  there, and provides completion evidence and a verifiable result. A link
  alone is not an action workflow.

## MyRF V1 tested producers
- Management (activities and routines) — requires the domain's personal item
  permission and a confirmed Registry person.
- Project Management (incomplete tasks) — requires PROJECTS domain access
  **as well as** confirmed assignee identity.
- Training (assigned courses) — requires TRAINING domain access and the
  existing RF-One→Training identity link; completed courses are not shown.
- Shared Attention and Management Decision Log — presented by the existing
  Management/Organization views; they are not silently copied as Tasks.

## No invented producers
Bank, Purchasing, Inventory, Compensation, Selection, Kitchen, POS, Tips,
Wines and other domains remain separate navigation destinations until a
real, tested event or assignment adapter is available. They must never be
claimed operational in MyRF's agenda solely because their URL exists.

## Producer event fields to adopt by each module
- Stable `source_domain`, `source_type`, `source_reference`.
- Confirmed `assignee_person_id` or unresolved-ownership exception.
- Actual company/location/role scope when necessary.
- Human-readable title and expected result.
- Priority with reason, deadline, status and original module URL.
- Evidence of closure, verification authority, and time of completion.
- Idempotent update semantics; one event must not spawn duplicate tasks.
- Source remains the authority; a problem needing someone else's action
  routes through Organization/Attention then Management, not a hidden
  MyRF-created duty.

## Scheduling — current staging r3
Scheduled execution is distinct from the deadline and actual completion.
The currently deployed RF1W staging r3 made `scheduled_date` a native field
in Management, Project and Training assignments. MyRF presents the date
directly from that single source record and, after checking confirmed
ownership and module authorization, updates **only that typed model field**.
No parallel MyRF schedule catalog is created and no dynamic SQL updates
are allowed by this adapter. The existing module still owns task completion,
verification, history and deadlines. A dedicated domain service update
contract remains a future hardening step, not a prerequisite to this
functional stage flow.

A source that cannot report a valid, authorized assignment **must not**
appear as a personal task; navigation links remain independent.

## Daily Brief
Uses the identical authorized personal task feed as My Schedule and the
existing Management sources for blocked items, follow-ups, independent
reviews, decisions and resolved actions.
- Scheduled today: execution appointment, regardless of task deadline.
- Scheduled but missed: planned execution date passed.
- Due today or overdue: source deadline state.
- Unscheduled: open personal work without a chosen execution date.
A task appears once even if more than one alert applies; the source module
remains responsible for marking it complete and retaining evidence.

## Rollout / fail-safe
- Stage only until signed acceptance.
- No copying old base app, Registry, Organization, Bank or other domain files.
- Rebuild only atop exact running RF1W image digest, verify drift before deploy.
- Run automated tests and UAT Owner/Manager/Employee.
- Preserve Control Center and released module navigation.
- No production deployment, no main merge.
