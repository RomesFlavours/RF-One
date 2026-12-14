# POS_MD_PROTOTYPE_001 — POS prototype for Mount Dora

Status: specification given by the Product Owner in chat on 2026-12-03 (Italian), recorded here; prototype
implemented and published on AWS the same day under the Product Owner's explicit instruction.

## Outcome

Take a table's order on a portrait tablet (or a PC, Microsoft Edge), insert it for real in the Mount Dora
Clover merchant and have it printed on the kitchen printer with one tap.

## Scope

1. **Home and table assignment.** All real Mount Dora tables. The numbering comes from RF-One configuration
   (`physical_tables` of the Mount Dora location); it is never invented and the Clover order history is not
   treated as a complete list. The RF-One user's name is shown at the top. Choosing a free table asks for the
   number of guests; on confirmation the table is assigned to the waiter and the menu opens. Tables of other
   waiters show the holder's name and cannot be chosen. The assignment is enforced on the server, also when
   two tablets choose the same table at the same moment.
2. **Menu and entry.** Portrait tablet first, usable on a PC. Clover categories on the left, items of the
   chosen category on the right, from the real Mount Dora catalog with the correct category / item / modifier
   links. Tapping an item opens a window with the dish name, the Clover modifiers, a note field and pivot
   buttons 1..guests; mandatory choices and modifier limits are respected; each item belongs to one pivot.
   Confirming adds the line to the draft and returns to the same category and list position. "View order"
   (check and correct the draft by pivot) and "Send to Clover" are always available.
3. **Send to Clover and kitchen print.** Only "Send to Clover" creates the order on the Mount Dora merchant
   (real item and modifier IDs) and asks Clover to print it. RF-One keeps the Clover order reference. Double
   taps and retries after a connection loss never create a second order. When the order exists and the print
   fails, the order is kept and the print alone can be retried. Insertion and print outcomes are shown
   separately; "print requested" is shown while only the request is confirmed.
4. **Deploy.** Verify the merchant, order read/write permissions and, as far as possible remotely, the print
   destination (expected: Mount Dora kitchen). The first real order and print are started by the Product Owner.

Out of this version: floor plan, shared dishes, courses, table management after the first send, payments.

## Implementation notes (technical choices within the specification)

- Access: new RF-One Domain `POS`, opened account by account (first: the Product Owner's account).
- Tables: one open `pos_table_assignments` row per table, guaranteed by a partial unique index; opening also
  records the canonical Table Service (declared guest count, source MANUAL).
- Catalog: read live from Clover on the server (cached a few minutes) because RF-One's Clover download does
  not keep the item → modifier group links, `minRequired` / `maxAllowed`, hidden flags or ordering.
- Order: Clover atomic order. Title `Table <table> · <waiter> · <n> guests`; each line note starts with the
  pivot (`P1`, `P2`…) followed by the waiter's note; lines sorted by pivot. The waiter is set as the Clover
  order employee only when the RF-One account resolves to exactly one present Mount Dora Clover identity.
- Idempotency: one `pos_orders` row per assignment, locked and marked SUBMITTING before Clover is called; the
  order note carries a unique marker used to find the order on Clover after an uncertain answer.
- Print: `POST /v3/merchants/{mId}/print_event` (Clover routes it to the firing device's order printer); its
  status is read back; Clover discards a print event once printed, so "printed" is confirmed only when Clover
  marks every order line as printed.
- Credentials: the Mount Dora token stays in Secrets Manager and reaches only the web service, under a
  POS-specific variable (`RFONE_POS_CLOVER_TOKEN__WP3NHX517C0M1`).
