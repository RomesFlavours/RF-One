# MyRF Home UX — release record (2026-12-27)

## Requested change
Reorder and improve the visual structure of MyRF Home (Owner/Manager/Employee).
Eliminate the stacked pre-MyRF shortcuts without losing access.

## Implementation
- The new hero combines identity, role, date, My Schedule, Help and Logout.
- Navigation anchors separate daily work, Attention, connected sources,
  released application links and administrative tools.
- My Work appears before Operational Inbox, arranged in a responsive grid
  for desktop and a single column for mobile.
- Owner/Manager/Employee personal dashboards are preserved with their
  original template conditions, links, tasks, decisions and due dates.
- The distinct Connected Modules list is preserved and not confused with
  released RF-One apps navigation.
- Moves Performance Control, Owner-only Control Center and the separate
  Acquisti staging app shortcut to the bottom Tools & Administration area.
- Reuses all original Mobile/biometric/notification controls inside one
  collapsible details area, keeping their DOM IDs and scripts untouched.
- Preserves original Admin, Settings and Services cards.
- Uses a dedicated, home-only CSS asset, responsive layouts, keyboard
  focus-visible styles and reduced-motion support.

## Files
- `patch_home.py`
- `myrf-home-ux.css`
- `test_home.py`
- `Dockerfile`
- `README.md`

## Build and verification
- Initial build on a recent stage image caught a template assumption about
  two mutually-exclusive Personal Dashboard branches. Corrected safely.
- Final image `rfone-staging-foundation-web:myrf-home-ux-20261227-r2`
  built on pinned `kitchen-ai-20261227-r1` digest
  `sha256:ebd5b64d04cff2ddde02f83d5dda7b81ee7f322d0f47c050a3d5d15e61496078`.
- CodeBuild `rfone-staging-image-build:5fb4e50a-a5b0-4c96-80f9-58f463daa429`
  **SUCCEEDED**: 5 test methods PASS, unchanged source-module file hashes,
  valid Jinja templates and Python code.
- Authenticated real-stage UAT launched on Fargate task
  `rfone-staging-foundation-ecs/74db0d9339c34237816a20e879b793e9`
  with existing Owner, Manager and Employee test accounts.
- AWS connector encountered active-session limit before the final ECS
  result/logs could be retrieved. **Do not mark UAT PASS without seeing it.**
- No App Runner UpdateService to this candidate was performed.
- No production service, source module, database, or main merge was touched.

## Final deploy gate
1. Verify Fargate UAT task exit code 0 and expected pass markers.
2. Inspect latest `rfone-staging-world` image/digest and App Runner
   status RUNNING. If changed, rebuild the additive overlay from the
   latest digest, never overwrite newer staging features.
3. Deploy candidate only on stage with preserved App Runner source config.
4. Confirm App Runner operation SUCCEEDED / service RUNNING and HTTP smoke.
5. Manually verify desktop and mobile views and check all original links,
   particularly passkeys/mobile settings, Performance, Control Center and
   separate Acquisti remain accessible to authorized roles.

## Browser-specific display
If the entire website appears unusually small while browser chrome is
normal, check that browser zoom has not been reduced; Ctrl+0 normally
restores 100% zoom. The CSS itself is responsive but cannot override
user browser zoom.
