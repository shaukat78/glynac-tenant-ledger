# AI usage disclosure
- ChatGPT (coding agent) assisted with design, implementation, test generation and documentation.
- Key user task: prepare the Glynac Back-End Engineer intake and Tenant Ledger take-home, following the supplied assignment requirements.
- AI implementation brief: build a FastAPI/SQLite append-only, tenant-isolated ledger with exact cents, idempotent partial bulk ingestion, dated reversals, as-of balance, monthly summary and audit history. Add tests for boundary cases and concurrent retries.
- AI review correction: changed the bulk payload from a list of objects to a list of arbitrary JSON values, so individual malformed non-object rows are rejected without blocking valid rows. Rejected floating-point arithmetic, hard deletion and tenant identity supplied by request bodies.
- Verified by running seven unittest-compatible behavioral tests locally; pytest is declared as a dependency but was unavailable in this execution environment.
- Candidate review pending: Shaukat must inspect the code, run the documented tests, and add any personal corrections/rejections to this file before submission. No claim of unaided authorship or candidate verification is made.
