# Training: PDF → editable lessons, staging only (2027-01-02)

- Scope: Training course editor and a PDF import endpoint. No RF Talent Profiling or Knowledge Studio integration.
- Import is trainer-authenticated + CSRF-protected, accepts max 25 MiB searchable PDF, max 80 pages.
- For the Mount Dora Server Reference Guide the PDF is extracted into 15 individually editable text lessons, with the original PDF attached as source evidence. Draft state only. Allergens/recipes remain unapproved.
- For other PDFs the parser creates editable page lessons; no OCR is attempted and low-text PDFs are rejected.
- Existing immutable published revisions and assignment pins are unchanged.
- Staging validation: run parser unit test; POST to /training/manage/content/import-pdf as trainer; verify 15 lessons plus original file and no active revision; edit + save draft; preview; verify no employee assignment and no production writes.
- This branch must not be merged or deployed to the production Training service until authorized.
