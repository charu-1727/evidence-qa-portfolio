# Unseen holdout set (frozen before any system run)

**Purpose.** Every other question set in `eval/` is a development or regression set: its failures were inspected, or it was written alongside the code. This holdout measures what the frozen system (v2.3, commit `ff0064b`) does on documents it has never seen. **No prompt, retrieval, ingestion or scoring change may be made on the basis of these results.** Failures are reported as they are.

## Documents

Chosen from publishers not used anywhere else in this repo, fetched from public GitHub mirrors, and read only with independent tools (`pdftotext`, `python-docx`, `openpyxl`) to write the labels. The Evidence QA pipeline was **not** run on them before the labels were frozen.

| Set | File | Source | Licence | SHA-256 |
|---|---|---|---|---|
| `holdout_remote_access_pdf` | `docs/holdout_remote_access_policy.pdf` (3 pp.) | SANS Consensus Policy Resource Community, *Remote Access Policy* (2014/2015), via https://github.com/deepanshusood/SANS-Security-Policy-Templates (`47. remote_access_policy.pdf`) | SANS, "All Rights Reserved" — **not committed**; fetch with the command below | `00499611447189cf816a876ba2ca6e1463b4dc2afbdab82442cbccec562336d4` |
| `holdout_business_continuity_docx` | `docs/holdout_business_continuity_plan.docx` | *Business Continuity Plan*, ISO-27001-2022-Toolkit by PehanIn, https://github.com/PehanIn/ISO-27001-2022-Toolkit | MIT | `baa573058dc1d58167986fc3deed5ff7ef5b2c6823d25174d4837bce558ae352` |
| `holdout_asset_inventory_xlsx` | `docs/holdout_asset_inventory.xlsx` | *Asset Inventory*, same toolkit | MIT | `802b4c651db0f66fed96e94ae9bf933a3905c2ba628f8da18dffcf4ae5b4d9e3` |

Fetch the PDF (it is git-ignored):

```bash
curl -sSL -o eval/holdout/docs/holdout_remote_access_policy.pdf \
  "https://raw.githubusercontent.com/deepanshusood/SANS-Security-Policy-Templates/HEAD/47.%20remote_access_policy.pdf"
shasum -a 256 eval/holdout/docs/*
```

**Why these.** They are ordinary company security documents of three kinds the system was not developed on: a numbered policy with a text-drawn revision table (PDF), a continuity plan whose content is mostly in tables with role/owner/recovery columns and `[Placeholder]` cells (DOCX), and a workbook with an asset register grouped under merged section rows plus a 2-D classification matrix (XLSX).

**Known limits (stated before running).**
- All three are templates or toolkit documents, not a real vendor's completed evidence; no public, completed vendor questionnaire was reachable from this environment. The PDF is from a real policy library; the DOCX/XLSX contain partial example values.
- The PDF uses angle-bracket placeholders (`<Company Name>`) and names "Hypergolic Reactions, LLC" once — a real inconsistency in the source, used for R10.
- The XLSX declares a used range of 1,048,576 rows (a whole-column merge `A:A` on two sheets). This was noticed while reading the file with `openpyxl`, not by running the system. It may make ingestion very slow. If it does, that is a holdout finding and is reported, not fixed.
- The XLSX has no genuine conflicting evidence, so it has no conflict question (N/A rather than invented).
- 30 questions is a diagnostic sample. Per-category results are anecdotal.

## Questions (30, frozen)

Each document has one question per category where the document supports it: descriptive, reworded/paraphrase, status with an explicit answer, status where the value is blank or a placeholder, table cell, list, negation, missing (near-miss), missing (absent), and conflicting evidence where the document genuinely contains a conflict.

Columns follow `eval/questions/*.csv`: `gold_evidence` (substring of the supporting source text; `||` = alternatives), `expected_answer` (`|` = all required, `/` = alternatives), plus `expected_location` for human adjudication.

## Protocol

1. Review the 30 labels against the documents; correct any label error **now**.
2. Freeze: commit this folder and the manifest entries, then `git tag holdout-frozen`. Record the tag's commit hash in the results write-up.
3. Run once, system frozen at v2.3, concurrency 1:
   ```bash
   .venv/bin/python scripts/run_eval.py --provider ollama --model qwen3:8b --concurrency 1 \
     --sets holdout_remote_access_pdf,holdout_business_continuity_docx,holdout_asset_inventory_xlsx \
     --label "HOLDOUT, frozen v2.3 ff0064b, qwen3:8b, conc 1, <hardware>"
   .venv/bin/python scripts/run_eval.py --provider extractive \
     --sets holdout_remote_access_pdf,holdout_business_continuity_docx,holdout_asset_inventory_xlsx --label "HOLDOUT floor"
   ```
4. Adjudicate every row by hand in `adjudication_template.csv` (copy it to `adjudication_<stamp>.csv`). The automatic scorer is lenient; the human columns are the result.
5. Report the six dimensions separately (below). No re-runs after changes; a post-hoc fix, if any, is reported as a separate, labelled post-hoc number.

## Pre-registered metrics

| Dimension | Definition on this holdout |
|---|---|
| Retrieval generalisation | Gold record in the top 6, answerable questions (auto) |
| Answer coverage | Answerable questions that got an answer shown |
| Answer precision | Of answers shown, those judged correct by a human |
| Citation correctness | Of answers shown, those whose quote a human judges to support the claim |
| Correct abstention | Unanswerable questions (8) where no answer was shown |
| Hallucination | Any shown answer with unsupported content, on any question |

Composition: 22 answerable, 8 unanswerable (R08, R09, B04, B08, B09, A05, A09, A10).

## Result (run once, after the freeze)

Run `eval/results/20260929-224849_ollama_qwen3_8b` (qwen3:8b, v2.3, concurrency 1) and the no-model baseline `eval/results/20260929-225406_extractive_none`. Summary and every failure explained: EVALUATION.md §3. Human adjudication: `adjudication_20260929-224849.csv`. No system change was made after this run.
