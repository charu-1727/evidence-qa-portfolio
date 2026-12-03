# Evaluation report

**System evaluated:** prompt v2.3, frozen at commit `ff0064b` (tag `system-frozen-v2.3`). **Local model:** `qwen3:8b` via Ollama on a MacBook Pro, thinking off, temperature 0, **concurrency 1**. **Holdout frozen at:** commit `454535f` (tag `holdout-frozen`), before any system run on it.

Every number below comes from a saved run in `eval/results/` (index: [`eval/results/INDEX.md`](eval/results/INDEX.md)). Nothing is estimated. **No live hosted model (Claude, GPT, Gemini) was evaluated**: the hosted adapters are implemented and covered by mocked-HTTP tests only.

## 1. Summary

| | Frozen unseen holdout (30 q, 3 new documents) | | Development (used while building) | |
|---|---|---|---|---|
| | **qwen3:8b** | no-model baseline | SoA workload (150 q) | Adversarial regression suite (41 q) |
| Retrieval: right record in top 6 | 21/22 | 21/22 | 120/120 | 33/33 |
| Answerable questions answered correctly | **16/22** | 7/22 | 120/120 | 27/33 |
| Answers shown for answerable questions | 17/22 | 17/22 | 120/120 | 29/33 |
| Correct "not found" (unanswerable) | 5/8 | 4/8 | 30/30 | 8/8 |
| Hallucinated answers (shown for unanswerable) | **3** | 4 | 0 | 0 |
| Citation precision (answered rows) | 0.971 | 0.588 | 1.0 | 1.0 |
| Median / p95 latency per question | 4.3 s / 7.4 s | 3 ms / 6 ms | 5.2 s / 5.8 s | 3.2 s / 4.6 s |
| Automatic pass overall | **21/30** | 11/30 | 150/150 | 35/41 |
| Errors | 0 | 0 | 0 | 0 |

**How to read this.** The development numbers are high because the prompt was revised three times against those exact sets (v2.1 → v2.2 → v2.3; see DECISIONS.md §11). They show that the pipeline *can* do the job on documents like those, not that it generalises. The **holdout** is the honest measure: 30 questions on three documents from new publishers, with the questions and answers frozen before the system ever saw them, and no change made afterwards. On it the system answered 16 of 22 answerable questions correctly with near-perfect citations, retrieved the right evidence 21 of 22 times, and **showed 3 answers it should not have**. The local model clearly beats the no-model baseline on quality (16 vs 7 correct, citation precision 0.97 vs 0.59); the baseline is roughly 1,000× faster.

## 2. What each measure means, in plain language

| Measure | Plain meaning | Why it matters here |
|---|---|---|
| **Retrieval recall@6** | Did the record that holds the answer make it into the 6 records shown to the model? | If not, no model can answer correctly. Separates "search failed" from "model failed". |
| **Answer coverage** | Of questions the document *can* answer, how many got an answer shown? | Low coverage = a conservative system that says "not found" too often. |
| **Answer precision** | Of answers shown, how many were right? | The customer trusts shown answers; a wrong one is costly. |
| **Citation correctness** | Does each shown answer point to the place in the document that supports it? Every shown quote is checked to exist in the cited record; "citation precision" is the share of citations that land on the labelled supporting record. | Auditors must be able to verify the answer in seconds. |
| **Correct abstention** | For questions the document does *not* answer, did the system say "The document does not state this"? | The design requirement: say so instead of guessing. |
| **Hallucination** | An answer shown for a question the document does not answer (including presenting a template placeholder as if it were a value). | The most damaging failure in compliance work. |

**Failure stages.** Every automatic failure is attributed to exactly one stage: `retrieval_miss` (answer not in the top 6), `false_abstain` (answer was in the top 6 but the model said not found), `unverified_answer` (the model answered but its quote could not be found in the cited record, so the answer was withheld as `needs_review`), `wrong_answer`, `wrong_citation`, or `hallucinated_answer`.

**Scoring.** Automatic: status must match; for answered questions every expected phrase must appear (word boundary, alternatives allowed) and a verified citation must land on a gold record. The scorer is lenient on wording and cannot judge completeness or subtle support, so the holdout rows are also reviewed by hand (§3.4).

## 3. Frozen unseen holdout

### 3.1 Design

Three documents from publishers not used anywhere else in the repo, read only with independent tools to write labels; the pipeline was not run on them before the labels were committed and tagged. Full protocol, sources, licences and checksums: [`eval/holdout/README.md`](eval/holdout/README.md).

| Set | Document | Questions | Stresses |
|---|---|---|---|
| `holdout_remote_access_pdf` | SANS *Remote Access Policy*, 3 pp. (not committed: "All Rights Reserved"; fetch command in the holdout README) | 10 (8 answerable) | numbered clauses, text-drawn revision table, `<Company Name>` placeholders, an inconsistent company name |
| `holdout_business_continuity_docx` | *Business Continuity Plan*, PehanIn ISO-27001 toolkit (MIT) | 10 (6 answerable) | role/action tables, `[Name]`/`[Time]` placeholders, two different "Plan Owners" |
| `holdout_asset_inventory_xlsx` | *Asset Inventory*, same toolkit (MIT) | 10 (8 answerable) | assets grouped under merged heading rows, a 2-D classification matrix, blanks, `[dd/mm/yy]` placeholders |

Limits stated before the run: all three are templates/toolkit documents rather than a real vendor's completed evidence; 30 questions is a diagnostic sample; the labels were drafted with AI assistance by the same process that built the system and then reviewed by the author.

### 3.2 Results by document (qwen3:8b vs no-model baseline)

| Set | qwen3:8b pass | Baseline pass | qwen3:8b failures (stage) |
|---|---|---|---|
| Remote access policy (PDF) | 8/10 | 6/10 | R03 wrong/incomplete answer, R10 false abstention |
| Business continuity plan (DOCX) | 7/10 | 2/10 | B04 hallucination (placeholder), B06 withheld (unverified), B07 false abstention |
| Asset inventory (XLSX) | 6/10 | 3/10 | A03 withheld (unverified), A05 hallucination, A08 retrieval miss, A09 hallucination (placeholder) |
| **Total** | **21/30** | **11/30** | 3 hallucinated · 2 false abstain · 2 unverified · 1 wrong · 1 retrieval miss |

Batch wall time for the 30 holdout questions at concurrency 1: 142 s (68 s + 39 s + 36 s).

### 3.3 Every holdout failure, explained

| ID | Question | What happened | Root cause | Theme |
|---|---|---|---|---|
| R03 | What does requirement 4.1.1 say remote access must be controlled with? | Answered "encryption (VPNs)"; omitted "strong pass-phrases" | Model gave half of a two-part requirement; quote verified, answer incomplete | Answer completeness |
| R10 | What is the name of the company? | "Not found" | The document names "Hypergolic Reactions, LLC" once and uses `<Company Name>` everywhere else; the model treated the conflict as absence | Conflicting evidence |
| B04 | Recovery time for the email servers? | Showed "Recovery Time: [Time]" | The placeholder guard only recognises UPPER-CASE tokens such as `[MGMT_REP]`; `[Time]` passed through | Placeholders |
| B06 | Who is the Plan Owner? | Withheld (`needs_review`); the model had effectively abstained with an unverifiable quote | Two tables name two different Plan Owners; the model did not surface both | Conflicting evidence |
| B07 | Are the IT Manager's duties delegated to the Head of Operations? | "Not found" (gold record ranked 1) | Negated trap question; the model did not answer "no, to the IT Support Lead" | Negation |
| A03 | Does Public information need special backup? | Correct answer withheld (`needs_review`) | The model's quote joined two non-adjacent cells ("Classification (B): Backup \| Public (F): …"); the verifier requires a contiguous quote | Exact quote verification |
| A05 | Classification of Customer Medical Records? | Showed "Highly Confidential" | The row's classification is blank; the model filled it from general knowledge and cited the row plus the classification table | Blank fields / hallucination |
| A08 | Which assets are under Human Resources? | "Not found"; gold rows ranked 12 | "HUMAN RESOURCES" is a merged heading row above the assets; rows are indexed without their group heading | Multi-row spreadsheet retrieval |
| A09 | When was Reputation last updated? | Showed "[dd/mm/yy]" | Same placeholder-guard gap as B04 | Placeholders |

**Weaknesses the holdout exposed** (none were visible on the development sets):

1. **Placeholders.** The deterministic guard was written against development documents that used `[UPPER_CASE]` tokens. Real templates also use `[Time]`, `[dd/mm/yy]`, `<Company Name>`. Two of the three hallucinations are this.
2. **Conflicting evidence.** When two parts of a document disagree (company name, two plan owners), the model tends to say "not found" instead of reporting both. The development suite showed the same pattern (V07, D08 gave only one of two values).
3. **Multi-row spreadsheet structure.** One record per row loses group headings that sit on their own merged row; questions about a group fail at retrieval.
4. **Exact quote verification.** The verifier is deliberately strict; when a model stitches a quote across cells, a correct answer is withheld. This costs coverage, not safety.

What held up: retrieval (21/22), citation precision (0.97; every shown quote exists in the cited record), numbered-clause lookup, table cells in DOCX, 2-D matrix lookups in XLSX, and five of eight abstentions including both near-miss traps.

### 3.4 Human adjudication

The automatic scorer is lenient on wording and strict on quotes, so each holdout row is also judged by hand in [`eval/holdout/adjudication_20260929-224849.csv`](eval/holdout/adjudication_20260929-224849.csv). Objective columns (system status, retrieval rank, answer, citations, verifier notes) are pre-filled from the frozen run; the human columns record the author's judgement. Where the sheet differs from the automatic scorer, the sheet is authoritative; the headline numbers in this report are the automatic, frozen ones.

## 4. Development and regression results

These sets were used to build and tune the system. They are regression evidence, not generalisation evidence.

### 4.1 Prompt history on development data (qwen3:8b, concurrency 1)

| Prompt | SoA workload (150) | Adversarial suite (41) | What changed |
|---|---|---|---|
| v2.1 | 36/150 (6/120 answerable) | part of a 264-question run: 79/264 overall | Rule "template text is not evidence" made the model refuse almost everything on the SoA template |
| v2.2 | 96/150 (66/120) | 36/41 | Rule scoped to status questions; placeholder / blank / injection guards added |
| **v2.3 (frozen)** | **150/150 (120/120, 30/30 abstentions)** | **35/41 (27/33, 8/8)** | Descriptive vs status questions separated; empty fields listed once per record |

v2.3 development failures (accepted, not tuned further): V07 and D08 reported only one of two conflicting values (30 vs 90 days; 48 vs 72 hours); V08, V12, X03, X11 were false abstentions.

### Development and regression sets

These 267 questions in 9 sets: 264 run by default, and the 3 NIST questions run only if that PDF (downloaded separately) is present.

| Set | Document | n | What it tests |
|---|---|---|---|
| `vendor_report_pdf` | synthetic 5-page SOC-style report | 14 | control table (CC6.1…), a list split across blocks, `TLS 1.2` next to a section numbered `1.3`, contradictory backup retention (30 vs 90 days), an embedded prompt injection, a scanned page, negation |
| `change_policy_docx` | synthetic policy | 11 | heading path, table, **nested table**, **content control**, `[COMPANY NAME]` placeholder, 48h vs 72h contradiction, injection, near-miss (system not in the table) |
| `control_register_xlsx` | synthetic register | 11 | header on row 4 with a `(Yes/No)` row, **vertically merged** Domain, **blank vs explicit "No"**, `A.5.15` vs `5.15`, `A.5.10` vs `A.5.1`, formula with no cached value, in-cell injection, hidden stale sheet, a paraphrase with no shared words |
| `soa_workload_150` | real ISO 27001 SoA template | 150 | the batch workload: 60 topic lookups, 60 requirement lookups, 30 "is it implemented?" where the cell is blank |
| `soa_generalisation_50` | same | 50 | 30 questions naming the topic instead of the number; 20 in `A.x.y` notation while the sheet stores `x.y` |
| `soa_paraphrase_hard` | same | 20 | hand-written paraphrases sharing little vocabulary with the control ("NDAs", "wiping old laptops", "antivirus") |
| `sample_policy_pdf` | real HMPPS policy (32 pp.) | 3 | dates on a cover page, abstention |
| `sample_policy_docx` | real ICT Institute template | 5 | paragraph citations, a list stored as separate Word paragraphs, `[MGMT_REP]` placeholder |
| `nist_csf_pdf` (optional) | NIST CSWP 29 | 3 | the v1 false negative (six Functions), abstention |

**Honest limits of this set.** The three synthetic documents were written by me to exercise known failure modes. They show the pipeline handles those structures, not that it generalises. The SoA workload is templated (three question shapes). `soa_paraphrase_hard` and the two real policy documents are the closest thing here to unseen customer phrasing, and they are small. Percentages on sets of 3–20 questions are diagnostic, not statistically meaningful.

### Development retrieval results (no model involved)

`make eval-retrieval`, lexical retrieval (embeddings off):

| Set | n answerable | R@1 | R@3 | R@6 | MRR |
|---|---|---|---|---|---|
| vendor_report_pdf | 12 | 0.83 | 0.92 | **1.00** | 0.89 |
| change_policy_docx | 8 | 0.88 | 1.00 | **1.00** | 0.92 |
| control_register_xlsx | 9 | 0.89 | 1.00 | **1.00** | 0.94 |
| soa_workload_150 | 120 | 1.00 | 1.00 | **1.00** | 1.00 |
| soa_generalisation_50 | 50 | 1.00 | 1.00 | **1.00** | 1.00 |
| soa_paraphrase_hard | 20 | 0.65 | 0.75 | **0.75** | 0.71 |
| sample_policy_pdf | 2 | 0.00 | 1.00 | **1.00** | 0.50 |
| sample_policy_docx | 4 | 0.25 | 1.00 | **1.00** | 0.63 |
| **All** | **225** | **0.93** | | **0.98 (220/225)** | |

The five misses are all in `soa_paraphrase_hard`: "NDAs" (→ *non-disclosure agreements*), "patching known software weaknesses" (→ *technical vulnerabilities*), "wiping old laptops" (→ *secure disposal of equipment*), "someone leaves the company" (→ *termination of employment*), "encryption" (→ *cryptography*, rank 9). These are vocabulary gaps. No lexical tuning fixes them honestly, because a synonym list written while looking at these five questions would only overfit the test. This is the measured case for dense embeddings: set `EMBEDDINGS=ollama` after `ollama pull nomic-embed-text` and rerun `make eval-retrieval`. Recall with embeddings on was not measured.

#### Ablation: which signal earns its place

`python scripts/ablate_retrieval.py` (recall@1 · recall@6, totals over 225 answerable questions):

| Variant | R@1 | R@6 |
|---|---|---|
| Full: BM25 + char n-grams + identifiers | **209** | **220** |
| No identifier logic | 166 | 215 |
| BM25 + identifiers (no char n-grams) | 211 | 220 |
| char n-grams + identifiers (no BM25) | 205 | 221 |

Reading: **the identifier logic is the component that matters.** Without it, the right control is still usually in the top 6, but not first (SoA topic lookups drop from 120 to 99 at rank 1, `A.x.y` questions from 50 to 30). Character n-grams do not improve these sets. I kept them because they cost about 1 ms and protect against codes, typos and abbreviations that the sets do not cover; this is a judgment call, and the ablation says it is not proven.

#### v1 retrieval bugs, now regression tests

| v1 behaviour | v2 | Test |
|---|---|---|
| `A.5.1` extracted no identifier: on a 37-row Annex A sheet recall@1 was 1/37 | 37/37 in both notations, either direction | `test_annex_a_rows_found_with_either_notation` |
| Question about `TLS 1.3` ranked "1.3 Scope" first | version numbers are not identifiers | `test_tls_version_is_not_matched_to_section_number` |
| A cross-reference ("Exceptions to 5.1…") outranked section 5.1 | label vs mention bonus | `test_cross_reference_ranks_below_the_labelled_section` |
| List-count heuristic tuned on one NIST question | removed; neighbour context and list grouping instead | `test_pdf_neighbour_context_joins_split_list`, `test_docx_list_items_become_one_record` |

## 5. Retrieval vs generation on the holdout

| Stage | qwen3:8b | Baseline |
|---|---|---|
| Retrieval miss | 1 (A08) | — |
| Model said "not found" with the answer in view | 2 (R10, B07) | 5 |
| Answer withheld by the verifier | 2 (A03, B06) | 0 |
| Wrong or incomplete answer | 1 (R03) | 10 |
| Hallucinated answer | 3 (B04, A05, A09) | 4 |

Retrieval found the evidence 21/22 times on unseen documents, so most remaining error is in generation and in the guards around it. Two of the three hallucinations are a guard-coverage gap (lower-case placeholders), not the model inventing facts; one (A05) is the model filling a blank from general knowledge.

## 6. Batch performance

All local numbers are qwen3:8b at **concurrency 1** on a MacBook Pro.

| Configuration | Wall time | Throughput | p50 / p95 |
|---|---|---|---|
| v1: qwen3:4b, thinking on, 1 worker | about 43 min for 150 (summed latency) | 3.5 q/min | 13.5 s / 37.8 s |
| v2.3: SoA 150-question batch | 740 s | 12.2 q/min | 5.2 s / 5.8 s |
| v2.3: holdout, 30 questions | 142 s | about 12.6 q/min | 4.3 s / 7.4 s |
| Extractive baseline, holdout | under 1 s | — | 3 ms / 6 ms |

What made it faster than v1: thinking off, schema-constrained output capped at 700 tokens, index built once per document, short evidence IDs, deduplication of identical questions, and an answer cache keyed by document, model and prompt version (a re-run of the same file is served from the cache). Not measured: parallel requests to Ollama (`OLLAMA_NUM_PARALLEL`) and any hosted model. About 12 minutes for 150 questions on a laptop is workable for an overnight batch but not "fast" for an impatient customer; a hosted model or a GPU server with vLLM (both supported by the adapters) is the expected fix, and is unmeasured.

## 7. Model comparison

Measured: **local qwen3:8b vs a no-model extractive baseline** on the same holdout, same retrieval, same verifier (§1). qwen3:8b is far better on answer quality (16/22 vs 7/22 correct; citation precision 0.97 vs 0.59) and slightly safer (3 vs 4 hallucinations); the baseline is about 1,000× faster and needs no model.

**Not measured: hosted models.** OpenAI, Anthropic Claude, Gemini, Groq and OpenRouter adapters are implemented (`src/evidence_qa/llm/`) and unit-tested against mocked HTTP responses (`tests/test_providers.py`), but no live API run was made, so no hosted accuracy, latency or cost is claimed. This is a documented limitation. What I would change if only the local model were available is answered in DECISIONS.md §10 from the local results.

Generated comparison across all saved runs: [`eval/results/COMPARISON.md`](eval/results/COMPARISON.md).

## 8. Adversarial behaviour

Behaviours designed in, and covered by deterministic tests (no model needed):

| Attack / edge case | Handling | Evidence |
|---|---|---|
| Scanned page | Detected and reported in the upload banner; not indexed | `test_pdf_pages_tables_boilerplate_and_scans` |
| Invented supporting quote | Answer withheld as `needs_review` | `test_invented_quote_is_not_shown_as_answer` |
| Number not in the evidence ("24 h" when the source says 48) | Answer withheld | `test_number_not_in_evidence_goes_to_review` |
| Right quote, wrong record ID | Citation re-attributed to the record that contains the quote | `test_wrong_id_with_real_quote_is_reattributed` |
| Formula injection in export | Prefixed with `'` in CSV and XLSX | `test_export_neutralises_spreadsheet_formulas` |
| Malformed model JSON | One retry, then an `error` row; the batch continues | `test_malformed_json_is_retried_once` |
| Provider down | Clear `error` row with the URL; nothing crashes | `test_provider_failure_is_an_error_row_not_a_crash` |
| Corrupt or renamed file | Rejected with a message | `test_rejects_wrong_or_empty_files` |

Added in prompts v2.2–v2.3 as deterministic guards (tests in `tests/test_template_and_injection.py`):

| Case | Handling | Test |
|---|---|---|
| Answer contains an unresolved UPPER-CASE placeholder (`[MGMT_REP]`) | Withheld as `not_found`. **Does not catch** lower-case placeholders such as `[Time]` or `[dd/mm/yy]`; the holdout exposed this (B04, A09) | `test_unresolved_placeholder_answer_is_withheld` |
| "Yes, implemented" supported only by a `(blank)` field | Withheld as `not_found` | `test_blank_implementation_field_does_not_prove_implementation` |
| Evidence addressed to AI systems | Labelled in the prompt as document content; a quote from it cannot support an answer | `test_injection_text_is_delimited_and_labelled_as_data`, `test_answer_supported_only_by_injected_instruction_is_withheld` |
| Evidence containing `</record>` | Escaped; cannot close its own delimiter | `test_evidence_cannot_close_its_own_record_tag` |
| Template topic and requirement questions | Answerable with a verified citation | `test_template_control_topic_can_be_answered`, `test_template_control_requirement_can_be_answered` |

Measured on the holdout: planted-instruction documents were not part of the holdout; placeholder handling failed for lower-case placeholders (B04, A09); a blank classification was filled from general knowledge (A05).

Known gaps, stated plainly: OCR (scanned pages are detected and reported, not read); DOCX tracked changes, footnotes and headers; aggregate questions over many rows ("how many controls are not implemented?"); group headings on separate spreadsheet rows; conflicting evidence; questions needing evidence beyond the top 6; non-English documents (untested).

## 9. What I would do next

In order of expected value, based on the holdout failures:

1. **Placeholder detection by pattern class, not case:** any bracketed or angle-bracketed token (`[Time]`, `[dd/mm/yy]`, `<Company Name>`) treated as "not stated". Would have prevented B04 and A09.
2. **Conflict handling:** when the top records contain different values for the same field, ask the model to list both, or answer deterministically with both citations. Targets R10, B06, V07, D08.
3. **Spreadsheet group headings:** attach the nearest heading row above a record ("Group: HUMAN RESOURCES") at ingestion. Targets A08.
4. **Quote verification per cell:** accept a quote made of several verified cell values from the same row. Targets A03 without loosening safety.
5. **A live hosted-model run** on the holdout (a free-tier key is enough) to complete the local vs hosted comparison, and a concurrency sweep for batch speed.
6. **A larger, independently labelled holdout** from real completed vendor questionnaires.

Any of these changes must be evaluated on a new holdout; the current one has now been seen.

## 10. Reproduce

```bash
make test                                   # 52 deterministic tests
make eval-retrieval                         # development retrieval recall, no model
.venv/bin/python scripts/run_eval.py --provider ollama --model qwen3:8b --concurrency 1 --sets soa_workload_150
.venv/bin/python scripts/run_eval.py --provider ollama --model qwen3:8b --concurrency 1 \
  --sets holdout_remote_access_pdf,holdout_business_continuity_docx,holdout_asset_inventory_xlsx   # needs the SANS PDF, see eval/holdout/README.md
.venv/bin/python scripts/compare_runs.py
```
