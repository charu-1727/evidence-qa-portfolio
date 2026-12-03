# Evidence QA

Ask questions about a compliance document (SOC 2 report, security policy, control register) and get answers that carry a **verified** citation back to the source: page for PDF, section and paragraph for DOCX, sheet and cell range for XLSX. If the document does not answer the question, the app says so instead of guessing. Works fully offline with a local model (Ollama). Hosted-model adapters (OpenAI, Claude, Gemini, Groq, OpenRouter) are implemented and covered by mocked-HTTP tests, but have **not** been measured against the live APIs.

```
./run.sh            # or: make run      ->  http://127.0.0.1:8000
```

## Quick start (clean machine, macOS or Linux)

Requirements: Python 3.10+, [Ollama](https://ollama.com) running locally.

```bash
ollama pull qwen3:8b        # the evaluated local model (default)
# ollama pull qwen3:4b      # optional lighter model for low-memory machines; not evaluated
./run.sh                    # creates .venv, installs, copies .env.example -> .env, starts the app
```

Open http://127.0.0.1:8000, upload a PDF / DOCX / XLSX, ask a question, or upload a CSV/XLSX with a `question` column and run a batch. Sample documents are in `sample_data/` and adversarial test documents in `eval/fixtures/`. `eval/questions/soa_workload_150.csv` is a ready-made 150-question batch for the ISO 27001 workbook.

No Ollama? Pick **Extractive baseline (no LLM)** in the backend menu to try the whole flow, or add a hosted API key to `.env`.

| Command | What it does |
|---|---|
| `make run` | set up and start the app |
| `make test` | 52 unit + integration tests, no model needed (about 10 s) |
| `make eval-retrieval` | retrieval recall@k on every golden set, no model (seconds) |
| `make eval PROVIDER=ollama` | end-to-end evaluation through the real batch path |
| `make eval-all` | local model + extractive floor + any configured hosted model, then `eval/results/COMPARISON.md` (the committed results use qwen3:8b at concurrency 1) |

## Results at a glance

Full report: [EVALUATION.md](EVALUATION.md). Development results and the frozen unseen holdout are reported separately, because the development sets were used to tune the system.

| | Frozen unseen holdout (30 questions, 3 new documents) | Development: SoA workload (150) |
|---|---|---|
| Retrieval: right record in top 6 | 21/22 | 120/120 |
| Answerable questions answered correctly | **16/22** (qwen3:8b) vs 7/22 (no-model baseline) | 120/120 |
| Correct "not found" on unanswerable questions | 5/8 | 30/30 |
| Answers shown for unanswerable questions (hallucinations) | **3** | 0 |
| Citation precision on answered rows | 0.97 | 1.0 |

The holdout is the honest measure of generalisation. It exposed four weaknesses: template placeholders written in lower case (`[Time]`, `[dd/mm/yy]`), conflicting evidence, assets grouped under a separate spreadsheet heading row, and quotes that skip cells. All four are described in EVALUATION.md §5. **No live hosted model (Claude, GPT, Gemini) was evaluated.** The hosted adapters are implemented and tested against mocked HTTP only.

## Switching models

Every backend is a preset; the UI dropdown lists them all, grouped **Local / air-gapped** and **Hosted**. Unconfigured hosted presets are shown greyed out with the key they need.

| Preset | Protocol | Configure in `.env` |
|---|---|---|
| `ollama` (default) | Ollama API | `OLLAMA_MODEL=qwen3:8b` (evaluated). `qwen3:4b` can be selected as a lighter option but is not evaluated. |
| `lmstudio`, `vllm`, `llamacpp` | OpenAI-compatible, local | `<NAME>_MODEL`, `<NAME>_BASE_URL` |
| `extractive` | no model | nothing |
| `openai` | OpenAI | `OPENAI_API_KEY`, `OPENAI_MODEL` |
| `anthropic` | Claude Messages API | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` |
| `gemini`, `groq`, `openrouter` | OpenAI-compatible, hosted | `<NAME>_API_KEY`, `<NAME>_MODEL` |

Only `ollama` with qwen3:8b and `extractive` have measured results. The hosted and other local presets are implemented and unit-tested against mocked HTTP responses; they have not been run against live endpoints. Set `PROVIDER=` to choose the default. Any other OpenAI-compatible server is one entry in `src/evidence_qa/llm/registry.py`.

## Architecture

```mermaid
flowchart LR
  U[Upload PDF / DOCX / XLSX] --> P[Format-specific parser<br/>+ coverage report]
  P --> R[Evidence records<br/>exact location + neighbour context]
  R --> I[Hybrid index<br/>BM25 + char n-grams + identifiers<br/>+ optional embeddings, RRF]
  Q[Question or batch file] --> I
  I -->|top 6 records| M[Model provider<br/>Ollama / OpenAI-compatible / Claude]
  M -->|answer + quotes| G[Grounding check<br/>quote must be in the cited record<br/>numbers must be in the evidence]
  G -->|verified| A[answered + citation]
  G -->|model abstained| N[not_found]
  G -->|unverifiable| V[needs_review]
  A & N & V --> S[(SQLite: jobs, rows,<br/>answer cache)]
  S --> E[Export CSV / XLSX]
```

| Stage | Module | What matters |
|---|---|---|
| Ingestion | `ingestion/pdf.py`, `docx.py`, `xlsx.py` | Each format parsed on its own terms (below). A coverage report surfaces what could not be read: scanned pages, formula cells without values, hidden sheets. |
| Retrieval | `retrieval/index.py`, `identifiers.py` | BM25 and character n-grams fused by reciprocal rank; control IDs (`5.1`, `A.5.1`, `CC6.1`, `AC-01`) extracted and normalised so `5.1` never loses to `5.10`. Optional dense embeddings (`EMBEDDINGS=ollama`). |
| Generation | `prompt.py`, `llm/` | Evidence sent as delimited, untrusted `<record>` blocks with short IDs (E1..E6); JSON schema enforced by the provider; thinking disabled for qwen3. |
| Grounding | `grounding.py`, `qa.py` | Every citation must include a quote that is found in the cited record (exact or ≥0.85 fuzzy). Numbers in the answer must appear in the cited evidence. Otherwise the answer is withheld as `needs_review`. Answers that contain an unresolved template placeholder (`[MGMT_REP]`), or whose only support is a `(blank)` field or an instruction embedded in the document, are returned as `not_found`. |
| Batch | `service.py`, `store.py` | Background job, bounded concurrency per provider, identical questions answered once, answers cached per document+model+prompt version, every row saved as it finishes, resumable after refresh/restart. |
| API/UI | `api.py`, `web/index.html` | FastAPI + one plain HTML page. PDF citations open the page with the supporting line highlighted. |

### Each format on its own terms

- **PDF**: text blocks keep page number, printed page label ("Page 31 (printed page 27)") and bounding box. Tables are detected and emitted one row per record with the header repeated (`Control: CC7.2 | Test result: Exception: 2 of 25...`). Repeated headers/footers are removed. Image-only pages are reported as scanned instead of silently producing no answer.
- **DOCX**: paragraphs carry their heading path and are cited as `Section '2.1 Standard changes', paragraph 2`, which a person can find in Word. List items are grouped into one record (a list is one answer). Tables become header-keyed rows, including nested tables and content controls (`w:sdt`).
- **XLSX**: one record per row, every value labelled with its header and column: `Nr. (A): 5.1 | Topic (C): ... | Implemented in our organisation (Yes/No) (H): (blank)`. The header row is detected (it is rarely row 1), a `(Yes/No)` hint row is folded into it, vertically merged cells are filled down, blanks are written as `(blank)` because a blank "Implemented" cell is evidence of *not stated*, and formulas with no cached value are flagged.

Design reasoning and rejected alternatives: [DECISIONS.md](DECISIONS.md).

## Batch performance

What makes the batch path fast:

1. The document is parsed and indexed once; every question reuses the in-memory index (retrieval takes 1–3 ms per question on the sample documents).
2. Questions can run concurrently, with the limit set per provider (`OLLAMA_CONCURRENCY`, default 1; hosted default 8). **The measured evaluation used concurrency 1.** Higher local concurrency needs Ollama to serve parallel requests (`OLLAMA_NUM_PARALLEL`) and has not been measured.
3. Identical questions (after normalising case and punctuation) are answered once.
4. Answers are cached per document hash + model + prompt version, so a re-run or a resumed job costs nothing.
5. qwen3 thinking is off (`"think": false`) and output is capped at 700 tokens: the task is extraction, not reasoning.
6. Short evidence IDs and at most 6 records keep the prompt small.
7. Results stream into the UI as they finish (progress, throughput, p50/p95, ETA), so nobody waits on a blank screen.

**Measured numbers** (qwen3:8b via Ollama on a MacBook Pro, concurrency 1, prompt v2.3):

| Workload | Wall time | Throughput | Median / p95 per question |
|---|---|---|---|
| 150-question SoA batch (development set) | 740 s (about 12 min) | 12.2 questions/min | 5.2 s / 5.8 s |
| 30-question frozen holdout (3 documents) | 142 s | about 12.6 questions/min | 4.3 s / 7.4 s |
| Extractive baseline (no model), same holdout | under 1 s | — | 3 ms / 6 ms |
| v1 baseline (qwen3:4b, thinking on, 1 worker) | about 43 min (summed latency) | 3.5 questions/min | 13.5 s / 37.8 s |

Twelve minutes for 150 questions on a laptop model is usable but not fast for an impatient customer. The levers that remain untested are parallel requests to the local server and a hosted model; see EVALUATION.md §6.

## What was cut, and why

| Cut | Why |
|---|---|
| OCR for scanned PDFs | Scanned pages are detected and reported, not read. OCR (Tesseract via PyMuPDF) is a contained addition but adds a system dependency. |
| Multi-document questions | One document per question keeps citations unambiguous. The store already keys everything by document. |
| Auth, multi-tenancy, deployment | Out of scope for v2. The API binds to 127.0.0.1. |
| A reranker model, embeddings | Retrieval was not the main failure: recall@6 was 21/22 on the holdout and 220/225 on development. The development misses are vocabulary gaps that embeddings would target; the holdout miss is a spreadsheet grouping problem. |
| Live hosted-model evaluation | No paid API key was available. Adapters exist and are mock-tested; accuracy, latency and cost against hosted models are unmeasured. |
| DOCX tracked changes, footnotes, headers/footers | Rare in the evidence we target. Listed as known gaps. |

## Repository map

```
src/evidence_qa/
  ingestion/        pdf.py docx.py xlsx.py   format-specific extraction + coverage report
  retrieval/        index.py                 BM25 + char n-grams + embeddings, RRF, identifier logic
  identifiers.py                             control/clause ID extraction and normalisation
  llm/              providers.py registry.py Ollama, OpenAI-compatible, Claude, extractive baseline
  prompt.py  grounding.py  qa.py             prompt/schema, quote verification, single-question pipeline
  service.py  store.py  batch_io.py          documents, jobs, cache, exports (SQLite)
  api.py  viewer.py  web/index.html          HTTP API, highlighted PDF pages, UI
eval/
  fixtures/          adversarial PDF / DOCX / XLSX (generated by scripts/make_fixtures.py)
  questions/         development/regression golden sets (gold evidence + expected answers)
  holdout/           frozen unseen holdout: 3 documents, 30 questions, protocol, human adjudication sheet
  manifest.json      which question set runs against which document (role: development or holdout)
  results/           every saved run (JSON + per-row JSONL), INDEX.md, COMPARISON.md
scripts/             run_eval.py, compare_runs.py, ablate_retrieval.py, make_fixtures.py, make_soa_workload.py
tests/               52 tests: ingestion, identifiers, retrieval, grounding, template/placeholder/injection guards, pipeline, providers, batch, API
sample_data/         public sample documents (see sample_data/README.md for sources and licences)
docs/                DEMO_SCRIPT.md (5-minute recording)
```

## Security notes

- Document text is treated as untrusted data: delimited in the prompt, the model is told never to follow instructions inside it, and injection cases are part of the golden sets.
- Exports neutralise spreadsheet formula injection (`=`, `+`, `-`, `@` prefixed with `'`), because answers quote vendor documents that a customer will open in Excel.
- `.env` is git-ignored; keys are read from the environment only and never logged. The server listens on localhost.
- Uploads are limited to 50 MB, validated by file signature, and password-protected PDFs are rejected with a clear message.
