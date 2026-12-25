# RF Bank — Audit Zelle WHY: data-to-decision gap
**Audit:** 2026-12-25, read-only; **environment:** `rfone-staging-bank`, App Runner image `bank-competenza-20261225-r2`.
**DB snapshot:** S3 state with ETag `7ceeb985e8361c94518ab1f58acef6c7`, last modified 2026-12-25 20:55:15 UTC.
**Scope:** 679 outbound rows whose original descriptions begin `Zelle payment to`. Counts are from that specific snapshot only.
**No change** to staging or production data; no deployment.

## Verified data
| Measure | Count |
|---|---:|
| Outbound Zelle bank movements | 679 |
| With an associated Zelle enrichment link | 675 |
| Without link | 4 |
| With WHY | 627 |
| Without WHY | 52 |
| Linked yet without WHY | 50 |
| Unlinked yet without WHY | 2 |
| Empty `financial_transactions.source_memo` | 679 |
| Duplicate enrichment links | 0 |

### Enrichment data
- `Pagamenti zelle dal 1 gen al 20 Nov.pdf`: 628 bank rows linked, parsed JSON contains 798 payment records.
- `Pagamenti zelle RFG dal 1 gen al 20 Nov.pdf`: 47 bank rows linked, parsed JSON contains 100 payment records.
- `Payment Activity - Aelle RFG.com.pdf`: parsed JSON has 0 payment records, tagged for manual checking; does not provide payment-level evidence to the classifier.

### Why missing after enrichment
| Memo category | Total | WHY missing |
|---|---:|---:|
| Tips | 324 | 0 |
| Pay | 145 | 29 |
| Cleaning | 81 | 0 |
| Hood Cleaning | 2 | 0 |
| Other memo | 116 | 16 |
| Empty memo | 7 | 5 |
| Unlinked | 4 | 2 |

In total, 29 of 52 missing WHY relate to memos interpreted as `Pay`.

## Reproducible case: Ignas Tamosauskas
- WHO `IGNAS TAMOSAUSKAS`, ID **106**, exists and is ACTIVE.
- All **15** outgoing Zelle transactions are associated automatically (`method='AUTO'`) with the RFG Zelle PDF. All 15 remain without WHY.
- Every linked memo ends in `Pay`; many also contain the payment period.
- Every current explanation is `RULE`, with note `AI Rule #1 v1 applied to existing movements`, `NEEDS_HUMAN_REVIEW`; no human-protected explanation.
- Zero active WHO–WHY associations. `category_capability='UNKNOWN'`, no capability evidence/default WHY.
- The separate historical workbook **2026 - WP Control 1.0 - Bank through Aug 2026.xlsx** contains entries for Ignas marked `Pay1099-Cook`. That precise purpose is not present in the Zelle PDF's `Pay` memo; the current Zelle engine does not consume the workbook as structured purpose evidence.
- Canonical current WHY `BOH_CONTRACT_LABOR` is active but is not one of the candidate payroll roles checked by the Zelle recognizer.

## Code trace of the currently deployed image
1. `RF-One Web/bank_enrichment_routes.py` `save` (around lines 76–98) stores the PDF, parsed JSON and links, then calls `recognition.reconcile_zelle(db)`. There is another caller in `rfone_data_store/bank_reconciliation/service.py` around line 1756.
2. `rfone_data_store/bank_reconciliation/recognition.py:547–647` `reconcile_zelle`: loads parsed payment records, matches by recipient/date/amount, links the original payment to the bank row, then determines WHY.
3. For a `Pay` memo, around lines 631–635, WHY is assigned only if the WHO already has a **single** `BankOccurrenceReasonAssociation` among a short legacy payroll-name list, or if the same WHO appears in a `Tips` memo. For Ignas both conditions fail, so `why=None`.
4. That list contains `Payroll`, `Kitchen / BOH Regular Payroll`, `Serving / FOH Regular Payroll`, `Management Payroll`. It does not contain active `Kitchen / BOH Contract / 1099 Labor` (`BOH_CONTRACT_LABOR`).
5. If an explanation already exists and `why` is absent, the function skips the row (`if e and not why: continue`), leaving a valid WHO and missing WHY.
6. The Zelle enrichment's memo is stored in `bank_enrichment_links.detail`, while **all** bank rows have empty `source_memo`. `recognition._bank_context` reads the link text for certain rules; other paths cannot use the standard transaction memo field.
7. `RF-One Web/bank_movements.py` writes manual table edits via `recognition._create_decision_row(..., decision_source='HUMAN', decision_status='NEEDS_HUMAN_REVIEW')` and later `recognition.learn_confirmed(db)`, but **does not call** `why_catalog.associate`. The latter is the persistent WHO–WHY association consumed by `reconcile_zelle`. Other human decision paths do call `why_catalog.associate`, so learning is fragmented across UIs.
8. Every Ignas decision is sourced `RULE`, not HUMAN; the protected-human-decision guard is **not** the reason these 15 WHY are missing.

## Root cause
The enrichment arrived and is linked. The **evidence-to-WHY integration is incomplete**, notably for generic payment memos such as `Pay` and contractor classifications. The engine lacks a unified, persistent enrichment evidence model and does not consult previously supplied historical purpose evidence or Registry job/contractor context. Disconnected manual-edit paths make the learning state inconsistent.

This is primarily a **functional-flow/design gap**, not evidence that security guards prevented Zelle import.

## Minimal functional fix proposed (not executed)
1. Normalize and expose existing Zelle memo, source and payment ID as versioned, read-only structured evidence available to every classifier. Preserve original bank text.
2. Use the **active** WHO–WHY catalog and a verified contractor/role mapping (Registry/historical ledger) to propose `BOH_CONTRACT_LABOR` for eligible Ignas payments. Never treat generic `Pay` as universally `PAYROLL`; explicit 1099 evidence is required.
3. Make the Movimenti manual WHY save update the same verified WHO–WHY association/learning pathway used elsewhere. Preserve protections and past decisions.
4. Re-run reconciliation on an isolated staging copy, retain the prior decision history, record per-transaction provenance and explain why a WHY was or was not proposed. Verify all 15 Ignas movements and all 52 unresolved outbound Zelle cases before rollout.

## Scope note
An earlier test reported 681 Zelle, 522 classified and 153 outstanding. Those are **not** the current population/status figures; this report uses the direct 679-row query against the DB snapshot above.
