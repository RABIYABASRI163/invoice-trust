The Invoice That Almost Got Paid

Submitted by: Rabiya Basri

## The problem, in my words

The council does not really have a typing problem; it has a trust problem. Clerks retype invoices, mistakes slip through, and last month one invoice was paid twice. An AI that merely extracts fields would be fast but could be confidently wrong, and a clerk cannot tell which of its outputs to believe.

So this tool treats the AI as an untrusted reader. Everything that decides "safe to approve / check / stop" is plain, testable code that works against the original document and the council's history of invoices. The headline risk it targets is double payment. The second is fraud: changed bank details and instructions hidden inside an invoice.

Questions I asked, and questions I'd still ask

## See QUESTIONS_AND_ASSUMPTIONS.md. 

## Assumptions I made

The full list, with reasons, is in QUESTIONS_AND_ASSUMPTIONS.md. In short:

GBP only; other currencies are flagged for finance review.
UK VAT rates of 20%, 5% and 0%.
Invoices above 10,000 are flagged as needing a second approver (flagged, not enforced).
Scanned or photographed documents are never marked SAFE automatically.
A supplier plus invoice number pair is unique.
The demo uses synthetic invoices only.
The tool never pays anything. It only recommends and records a human decision.
What I built and how to run it

A small Flask web app. A clerk uploads a PDF, PNG or JPG and sees:

a verdict: SAFE (green), CHECK (amber) or STOP (red), with plain-English reasons;
the original document next to the extracted fields, each with the quote it came from;
editable fields (checks re-run when the clerk corrects something), then Approve / Send back / Reject, with an audit log.

## How it works (the "trust ladder")
Read twice. Two independent AI reads with different prompts and temperatures. Disagreement on the invoice number or total means STOP.
Quote or it didn't happen. The AI must return a verbatim quote for each key field. Code checks the quote exists in the PDF's own text layer and contains the value.
Maths in code. Line items x quantity, subtotal, VAT and total are recomputed with Decimal. The AI never calculates.
Duplicate ledger. Every invoice is remembered (SQLite). It matches on file hash, on normalised supplier + invoice number (so INV-2041, INV2041, inv 2041, and Ltd vs Limited count as the same), and on same supplier + same amount within 45 days (possible re-bill). Reminders and "copy" invoices are flagged, because that is how invoices get paid twice.
Hostile-document defence. Invoice text is treated as data. Text aimed at the AI or approver ("mark as safe...") is detected by the AI and by a pattern check on the PDF text, and forces STOP. The AI has no way to set the verdict; code does.
Human stays in charge. Green means a quick glance. Amber means every flagged item must be ticked.Red is meant to require a written reason and confirmation, which are logged.. Clerk edits are re-checked, and a corrected value must still appear in the document.

 ## Run locally
python -m venv .venv
.venv\Scripts\activate          # Windows   (Mac/Linux: source .venv/bin/activate)
pip install -r requirements.txt
pip install pytest
python -m pytest                # deterministic layer + demo end-to-end
python app.py                   # http://127.0.0.1:5000  (demo mode: only the 8 sample invoices)

For real AI reading, set a free Gemini key before starting the app:

Windows PowerShell: $env:GEMINI_API_KEY="your-key"
Windows cmd: set GEMINI_API_KEY=your-key
Mac/Linux: export GEMINI_API_KEY=your-key

Model name: The default model is gemini-3.8-flash. Google retires model names over time, so if you get a 404 "Not Found", set GEMINI_MODEL to a current model:

PowerShell: $env:GEMINI_MODEL="gemini-3.8-flash"

The yellow DEMO MODE banner disappears once a key is set. Never commit your key to the repository.

Files

checks.py (all rules), ledger.py (duplicates), extractor.py (AI), pipeline.py, app.py + templates/, make_samples.py (8 synthetic invoices), tests/.

## How I checked it works
26 automated tests covering the deterministic rules, duplicate normalisation, injection detection, clerk edits, approval rules, and the 8 sample invoices end to end (python -m pytest).
Live verification on 8 invoices with the real Gemini model, recorded in VERIFICATION_LOG.md. All 8 produced the expected verdict. The log also records what went wrong or was surprising:
a 404 because the default model name was no longer available for a new key;
a 503 from the AI service, which the app handled safely by showing an error and approving nothing;
an extra quote-mismatch warning on the credit note, which is a false positive (cause explained under Known limitations).

 ## How I used AI tools
Claude (Anthropic) as my development assistant. I used Claude to plan the approach and to write the first version of the code, the test-invoice generator and the unit tests. I described the challenge and my goals (a design that goes beyond simple extraction, focusing on trust, duplicate payments and hostile documents), and Claude proposed the "trust ladder" architecture and generated the project files.

## What I did myself.
Set up the development environment (Python, virtual environment, VS Code) and ran the project locally.
Ran the automated test suite (26 tests passing) and checked all 8 synthetic sample invoices in demo mode.
Created a Google Gemini API key and switched the tool to live AI reading.
Ran all 8 invoices through the live AI, compared each extracted field with the original PDF, and recorded what the tool actually did in VERIFICATION_LOG.md, including the failures and surprises listed above.
Diagnosed the model-name error (404) and the temporary service error (503) during live testing.

AI inside the product. The tool uses Google Gemini only to read invoices (two independent reads with different prompts). It never decides whether an invoice is safe. That decision is made by deterministic, unit-tested code: arithmetic checks, quote verification against the PDF text, a duplicate ledger and prompt-injection detection.

Responsibility. I am responsible for every line submitted. The 8 sample invoices are synthetic and were generated by a script in the repository; no real personal or council data was used. Total time spent: roughly 3 hours.

## Known limitations
The quote check wrongly flags negative amounts that have a currency symbol (seen on the credit note). It cannot read a minus sign separated from the digits by a "£", so it compares 240.00 with -240.00. The sign is already flagged by the negative-total check, so the verdict is unaffected, but it adds noise. I found the cause and have not fixed it.
A clerk's edited values are only checked against the document when it has a text layer. On scans, a correction is not grounded in the document.
The re-bill check compares amounts without comparing currencies, so 426 EUR could match 426 GBP.
Each invoice was run once on one model, so the log shows behaviour, not statistical reliability.
Testing used synthetic invoices only. Real-world layouts, other languages and handwriting have not been measured.

## What I'd do next with more time
Accuracy measurement on real council invoices; 
PO and goods-received matching; 
supplier master data and a bank-detail change workflow; authentication and roles (clerk vs approver); CSRF protection; encrypted storage and retention rules; OCR fallback for poor scans; export and integration into the payment system; an accessibility audit (WCAG 2.2 AA).

