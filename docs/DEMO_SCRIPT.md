# Five-minute screen recording

Every answer in this script passed in a measured, frozen run (qwen3:8b, prompt v2.3, concurrency 1). The source run is named in the last column. Nothing here relies on a question that failed.

## Before you record (5 minutes)

```bash
cd evidence-qa-portfolio          # or wherever you cloned the repo
ollama pull qwen3:8b            # already done if you ran the eval
make clean                       # empty data/ so no cached answers are shown
make run                         # http://127.0.0.1:8000
```

Ask each question once off-camera to warm the model (the first call loads it into memory), then `make clean` and restart so the recording starts from an empty state. Have these files ready:

- PDF: `eval/fixtures/vendor_report.pdf`
- DOCX: `eval/holdout/docs/holdout_business_continuity_plan.docx`
- XLSX: `sample_data/Statement of applicability ISO27001-2022.xlsx`
- Batch: `docs/demo_batch_bcp.csv` (6 questions, all passed in the holdout run)

## Script

| Time | Do | Say | Measured basis |
|---|---|---|---|
| 0:00 | Terminal: `make run`. Browser: the page. | "One command starts it. Everything runs locally: FastAPI, a plain page, and qwen3:8b through Ollama." | — |
| 0:20 | Backend dropdown: open it, point at Local and Hosted groups, keep Ollama. | "The model layer is swappable: Ollama, vLLM, LM Studio, OpenAI, Claude, Gemini. The hosted adapters are implemented and mock-tested; I did not have a paid key, so I have not measured them." | `tests/test_providers.py` |
| 0:45 | Upload `vendor_report.pdf`. Point at the warning banner. | "Each format is parsed on its own terms. This PDF has a scanned page; the app says it could not read it, instead of silently ignoring it." | deterministic test |
| 1:05 | Ask: *What was the test result for CC7.2?* Click **view page**. | "The answer carries a quote. The system checks that the quote really exists in the cited record, then highlights that exact line on page 2." | V03, dev run 113629 |
| 1:40 | Ask: *How often are penetration tests performed?* | "That sentence only exists on the scanned page, so the correct answer is: the document does not state this." | V09, dev run 113629 |
| 2:00 | Upload `holdout_business_continuity_plan.docx`. Ask: *Who is responsible for activating the interim arrangement if the Finance Lead is unavailable?* | "This is one of my unseen holdout documents. The answer, CFO, comes from a table row, and the citation names the section, table and row." | B03, holdout run 224849 |
| 2:30 | Ask: *What is the recovery point objective (RPO) for customer data?* | "The plan never states an RPO, so it says so rather than guessing." | B08, holdout run 224849 |
| 2:45 | Upload the ISO SoA workbook. Ask: *What is the topic of ISO 27001 control 5.23?* | "Spreadsheets are one record per row, every value labelled with its column, and the citation is the sheet and cell range." | T023, dev run 112329 |
| 3:10 | Batch: upload `docs/demo_batch_bcp.csv` against the business continuity plan (switch documents with the "previous uploads" menu). Run. | "Batch jobs run in the background and every row is saved as it finishes. If I refresh the page..." — refresh — "...the progress is still there." | B01, B02, B03, B05, B08, B10, holdout run |
| 4:00 | When done: **Export XLSX**, open it. | "Original columns kept; each row has the answer, the verified quote, the citation, and latency. The run summary sheet has wall time and throughput." | — |
| 4:25 | `EVALUATION.md` §1 and §3.3 on screen. | "The part I'm proudest of is the evaluation. On the development sets I reached 150/150, but I froze the system and tested it on three unseen documents: 21/30, 3 hallucinations, and every failure explained. The report shows exactly where it breaks: lower-case placeholders, conflicting evidence, spreadsheet group headings." | holdout run |
| 4:55 | Stop. | | |

## Do not show

- Any hosted provider answering (not measured).
- The 150-question SoA batch live (about 12 minutes).
- Holdout questions R03, R10, B04, B06, B07, A03, A05, A08, A09 (they failed), or V07, V08, V12, D08, X03, X11 from the development suite.
