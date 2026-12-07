# Stage B Primary Documents (Local Only — Ignored by Git)

Place primary PDFs for shortlisted stocks here:
- `inputs/docs/<SYMBOL>/AR_FY26.pdf` (Annual Report — Auditor's Report, RPT, MD&A)
- `inputs/docs/<SYMBOL>/CONCALL_Q1FY27.pdf` (at least 4 recent quarterly concall transcripts)

PDFs in this folder are excluded via `.gitignore` so copyrighted/heavy filings stay on your machine.
The extractor (`src/value_system/llm/pdf_extract.py`) checks for >= 500 chars/page and flags scanned PDFs as `UNREADABLE`.
