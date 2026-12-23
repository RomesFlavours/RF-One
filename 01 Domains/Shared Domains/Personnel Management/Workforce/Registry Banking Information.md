# Registry Banking Information

**Status:** Approved by the Product Owner with ChatGPT, 2026-12-16.
**Updated 2026-12-23.** Bank and Zelle details are for active Registry cards only. Zelle registration is an optional email or US mobile number entered separately. Dismissal removes the complete encrypted record in the same transaction, even without the encryption key. No banking details are copied to the dismissal history. Record the last role names by company at dismissal, retaining concurrent roles and using named Clover observations only as a fallback. Historical display never grants access. Missing contact email may be displayed from an unambiguous linked Clover snapshot. Never use a contact email to infer Zelle registration.

**Scope:** Employee Registry only; preparation for future ACH integration.

The previous blanket prohibition on RF-One retaining employee routing/account numbers is explicitly superseded. Registry is the authoritative person identity and may maintain optional banking information for an existing employee, independent of role, Training and location. A person with multiple company assignments has one record, not one per company.

- Routing Number: exactly nine ASCII digits when supplied.
- Account Number: text, retaining leading zeros.
- Account Type: Checking or Savings.
- Empty records are not required; fields may be supplied or replaced later. Blank inputs on the edit form leave existing values unchanged. Clearing the whole record is explicit.
- Only existing global Registry administrators/owners with active access may manage this information. The values are never populated into general person data, browser state, or normal profile forms. Only the last four digits are displayed; no full-value read endpoint.
- Values are authenticated-encrypted at rest under a separately provisioned secret; missing, invalid or incorrect keys must fail closed. Do not log values or key material. Audit the actor and changed field names, never banking values, in the existing employee event history. Commit the change and audit together.
- No changes to role, assignment, hiring, training, payments, bank reconciliation, or Clover. EmployeeExternalPaymentAccount remains an opaque provider recipient reference; Mercury is the payment executor and does not receive anything from this feature.
- The new table is additive; no existing history is rewritten. Identity consolidation keeps the existing conflict/rollback behavior; two configured bank records cannot be silently combined.

## Runtime configuration

`RFONE_EMPLOYEE_BANKING_KEY` must contain a Fernet key generated independently of the Flask session secret, injected by the operator through the existing deployment secret mechanism. Never commit a key. The feature is unavailable until the key is configured and the schema migration has been approved and applied. Retain the key securely with backups; replacing it without a controlled data re-encryption makes existing values unreadable. No migration or payment is authorized by this specification.
