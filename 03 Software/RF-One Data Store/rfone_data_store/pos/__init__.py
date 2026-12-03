"""RF-One POS prototype for Mount Dora (POS_MD_PROTOTYPE_001, Product Owner 2026-12-03).

Take an order at a table, create it on the Mount Dora Clover merchant and ask Clover to print it in the
kitchen. Out of this version: floor plan, shared dishes, courses, table management after the first send,
payments.

  * models.py     - table assignment (one open assignment per table, enforced by the database) and the
                    record of the order sent to Clover (one per assignment).
  * clover_pos.py - the Clover calls the POS needs (catalog read, atomic order, employee, print event),
                    with a simulated stand-in for tests. Credentials stay on the server.
  * service.py    - the business steps: tables, assignment, catalog validation, submit, print.
"""
