# Questions & Assumptions

## Questions I would ask the council (and what I assumed instead)

| # | Question | Why it matters | What I assumed |
|---|---|---|---|
| 1 | What exactly counts as a duplicate? Same supplier + invoice number? Same amount? Reminders? | Defines the main safety check | Same supplier + normalised invoice number = duplicate (STOP). Same supplier + amount within 45 days with a different number = possible re-bill (CHECK). Reminders/copies always flagged |
| 2 | Is it worse to wrongly block a good invoice or to miss a bad one? | Sets how aggressive the flags are | Missing a bad one is far worse; bias toward CHECK/STOP |
| 3 | Is there a supplier master list and bank-detail records? | Allows detecting unknown suppliers and changed bank details | Optional list supported; without it, "bank details changed" text is flagged for phone verification |
| 4 | Are invoices matched to purchase orders / goods received? | Biggest real-world control | Out of scope; PO number is extracted but not matched |
| 5 | Which currencies and VAT rates occur? | Affects maths checks | GBP only; UK VAT 20% / 5% / 0%; anything else is flagged |
| 6 | Approval limits and who must approve high values? | Decides when a second approver is needed | Over 10,000 needs a second approver (flagged; not enforced) |
| 7 | Where may invoice data be processed or stored? Is sending it to an AI provider allowed? Retention period? | Data protection (UK GDPR), procurement rules | Demo uses synthetic invoices only; no real data is sent. Real deployment would need an approved provider/region and a retention policy |
| 8 | What volume and what share are scans or photos? | Accuracy and cost | "Hundreds a week", a meaningful share are scans; scans are never auto-green |
| 9 | Which payment/finance system, and can we integrate or only export? | Shapes the next step | Standalone tool; clerk copies approved data across |
| 10 | Who are the users, and are there accessibility requirements? | Public body | Clerks on desktop browsers; aimed at WCAG 2.2 AA but not formally audited |
| 11 | Are there non-English or handwritten invoices? | Reading difficulty | English, printed; handwriting is flagged by the AI notes and treated as a scan |
| 12 | What do they currently do to catch duplicates, and how often does it fail? | Baseline to beat | Nothing systematic beyond the clerk's memory |

## Assumptions (consolidated)
1. A supplier + invoice number pair is unique per supplier. Supplier names vary (`Ltd`/`Limited`, punctuation), so they are normalised and fuzzy-matched at 88%.
2. Dates read as day/month (UK). If day and month are both 12 or less and different, the clerk must confirm.
3. Invoices older than 365 days or dated in the future need a look.
4. Tolerance of 0.02 for rounding in sums.
5. Rejected invoices do not count as "already seen"; every other invoice (pending, approved or queried) does.
6. The tool only advises. It never pays or posts anything.
7. The AI's own opinion of its confidence is not trusted; confidence comes from the checks.
8. Prototype storage is a local SQLite file; no authentication (single trusted user).
