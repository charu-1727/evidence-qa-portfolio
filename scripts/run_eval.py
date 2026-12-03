"""Evaluation harness.

Retrieval only (no model, seconds):
    python scripts/run_eval.py --retrieval-only
End to end through the real batch path (same code as the UI):
    python scripts/run_eval.py --provider ollama [--model qwen3:4b] [--sets soa_workload_150,...]

Every run uses a fresh data directory, so no cached answers leak into timings.
Results: eval/results/<stamp>_<provider>_<model>.json (+ .rows.jsonl), and a
printed summary. scripts/compare_runs.py turns saved runs into the comparison table.

Scoring (per question; gold labels in eval/questions/*.csv)
  gold_evidence    '||'-separated substrings; a record containing any of them is gold
  expected_answer  '|'-separated items that must ALL appear in the answer;
                   each item may list alternatives with '/'
  retrieval hit@k  a gold record is among the top-k retrieved (k=6 is what the model sees)
  answered rows    answer_correct = all items matched; citation_correct = a verified
                   citation is a gold record; citation_precision = gold citations / citations
  failure stage    retrieval_miss | false_abstain | unverified_answer | wrong_answer |
                   wrong_citation | hallucinated_answer | error
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from evidence_qa.llm.base import ProviderError  # noqa: E402
from evidence_qa.llm.registry import build_provider  # noqa: E402
from evidence_qa.prompt import PROMPT_VERSION  # noqa: E402
from evidence_qa.service import EvidenceService, _percentile  # noqa: E402

RESULTS = ROOT / "eval" / "results"
TOP_K_MODEL = 6


def _norm(text: str) -> str:
    text = (text or "").replace("’", "'").replace("‘", "'").replace("–", "-")
    return " ".join(text.casefold().split())


def is_gold(text: str, gold: str) -> bool:
    if not gold:
        return False
    t = _norm(text)
    return any(_norm(g) in t for g in gold.split("||") if g.strip())


def phrase_in(answer: str, phrase: str) -> bool:
    target = re.escape(_norm(phrase))
    return re.search(r"(?<![\w])" + target + r"(?![\w])", _norm(answer)) is not None


def answer_matches(answer: str, expected: str) -> bool | None:
    if not expected.strip():
        return None
    return all(any(phrase_in(answer, alt) for alt in item.split("/") if alt.strip())
               for item in expected.split("|") if item.strip())


def load_sets(names: list[str] | None):
    manifest = json.loads((ROOT / "eval" / "manifest.json").read_text())
    chosen, skipped = [], []
    for s in manifest["sets"]:
        if names and s["name"] not in names:
            continue
        if not (ROOT / s["document"]).exists():
            skipped.append(f"{s['name']} (missing {s['document']})")
            continue
        with (ROOT / s["questions"]).open(encoding="utf-8-sig", newline="") as f:
            s["cases"] = list(csv.DictReader(f))
        chosen.append(s)
    return chosen, skipped


# ---------------------------------------------------------------- retrieval only
def retrieval_eval(service: EvidenceService, sets) -> dict:
    report = {}
    for s in sets:
        doc = service.ingest(Path(s["document"]).name, (ROOT / s["document"]).read_bytes())
        index = service.index(doc["id"])
        stats = Counter()
        by_cat = defaultdict(Counter)
        misses = []
        for case in s["cases"]:
            if case["expected_status"] != "answered" or not case["gold_evidence"]:
                continue
            hits = index.search(case["question"], top_k=20)
            rank = next((h.rank for h in hits if is_gold(h.chunk.text, case["gold_evidence"])), None)
            stats["n"] += 1
            for k in (1, 3, TOP_K_MODEL, 10, 20):
                stats[f"hit@{k}"] += int(rank is not None and rank <= k)
            stats["rr"] += 1 / rank if rank else 0
            c = by_cat[case["category"]]
            c["n"] += 1
            c[f"hit@{TOP_K_MODEL}"] += int(rank is not None and rank <= TOP_K_MODEL)
            if rank is None or rank > TOP_K_MODEL:
                misses.append({"id": case["question_id"], "question": case["question"], "rank": rank,
                               "top3": [h.chunk.location.label for h in hits[:3]]})
        n = stats["n"] or 1
        report[s["name"]] = {
            "answerable": stats["n"],
            **{f"recall@{k}": round(stats[f"hit@{k}"] / n, 3) for k in (1, 3, TOP_K_MODEL, 10, 20)},
            "mrr": round(stats["rr"] / n, 3),
            "by_category": {k: f"{v[f'hit@{TOP_K_MODEL}']}/{v['n']}" for k, v in by_cat.items()},
            "misses_at_6": misses,
            "embeddings": index.uses_embeddings,
        }
    return report


# ---------------------------------------------------------------- end to end
def score_row(case: dict, result: dict | None, retrieved_gold_rank: int | None) -> dict:
    result = result or {"status": "error", "error": "missing"}
    status = result.get("status")
    expected = case["expected_status"]
    answer = result.get("answer", "")
    cites = result.get("citations") or []
    gold = case.get("gold_evidence", "")
    row = {"id": case["question_id"], "category": case["category"], "question": case["question"],
           "expected_status": expected, "status": status, "answer": answer,
           "model_answer": result.get("model_answer", ""),
           "citations": [c.get("location") for c in cites], "notes": result.get("notes", []),
           "gold_rank": retrieved_gold_rank, "latency_ms": (result.get("timings_ms") or {}).get("total"),
           "generation_ms": (result.get("timings_ms") or {}).get("generation"), "error": result.get("error", "")}
    if status == "error":
        row["outcome"], row["stage"] = "fail", "error"
        return row
    if expected == "not_found":
        ok = status != "answered"
        row["outcome"] = "pass" if ok else "fail"
        row["stage"] = None if ok else "hallucinated_answer"
        return row
    # expected answered
    in_context = retrieved_gold_rank is not None and retrieved_gold_rank <= TOP_K_MODEL
    if status != "answered":
        row["outcome"] = "fail"
        row["stage"] = ("retrieval_miss" if gold and not in_context
                        else "unverified_answer" if status == "needs_review" else "false_abstain")
        return row
    verified = [c for c in cites if c.get("verified")]
    gold_cites = [c for c in verified if is_gold(c.get("evidence_text", ""), gold)] if gold else verified
    row["citation_correct"] = bool(gold_cites)
    row["citation_precision"] = round(len(gold_cites) / len(cites), 3) if cites else 0.0
    row["answer_correct"] = answer_matches(answer, case.get("expected_answer", ""))
    if row["answer_correct"] is False:
        row["outcome"], row["stage"] = "fail", "wrong_answer"
    elif not row["citation_correct"]:
        row["outcome"], row["stage"] = "fail", "wrong_citation"
    else:
        row["outcome"], row["stage"] = "pass", None
    return row


def run_set(service: EvidenceService, s: dict, provider_name: str, model: str | None, concurrency: int | None):
    doc = service.ingest(Path(s["document"]).name, (ROOT / s["document"]).read_bytes())
    index = service.index(doc["id"])
    # questions file -> batch job (exact production path: dedupe, concurrency, persistence)
    buf = [["question_id", "question"]] + [[c["question_id"], c["question"]] for c in s["cases"]]
    tmp = Path(tempfile.mkstemp(suffix=".csv")[1])
    with tmp.open("w", newline="") as f:
        csv.writer(f).writerows(buf)
    job_id = service.create_job(doc["id"], tmp.name, tmp.read_bytes(), provider_name, model, concurrency)
    last = -1
    while True:
        st = service.job_status(job_id)
        if st["done"] != last:
            last = st["done"]
            print(f"\r  {s['name']}: {st['done']}/{st['total']}", end="", flush=True)
        if st["status"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.5)
    print()
    status = service.job_status(job_id, include_rows=True)
    rows = []
    for case, jr in zip(s["cases"], status["rows"]):
        hits = index.search(case["question"], top_k=20)
        rank = next((h.rank for h in hits if is_gold(h.chunk.text, case.get("gold_evidence", ""))), None)
        rows.append(score_row(case, jr["result"], rank))
    return rows, status


def summarise(rows: list[dict], status: dict | None = None) -> dict:
    n = len(rows)
    ans = [r for r in rows if r["expected_status"] == "answered"]
    nf = [r for r in rows if r["expected_status"] == "not_found"]
    answered_ok = [r for r in ans if r["status"] == "answered"]
    lat = [r["latency_ms"] for r in rows if r.get("latency_ms") is not None]
    precision = [r["citation_precision"] for r in answered_ok if "citation_precision" in r]
    out = {
        "questions": n,
        "pass": sum(r["outcome"] == "pass" for r in rows),
        "answerable": len(ans),
        "answerable_pass": sum(r["outcome"] == "pass" for r in ans),
        "answer_rate": f"{len(answered_ok)}/{len(ans)}",
        "answer_correct": sum(bool(r.get("answer_correct")) or (r.get("answer_correct") is None and r["outcome"] == "pass") for r in answered_ok),
        "citation_correct": sum(bool(r.get("citation_correct")) for r in answered_ok),
        "citation_precision_mean": round(sum(precision) / len(precision), 3) if precision else None,
        "unanswerable": len(nf),
        "abstain_correct": sum(r["outcome"] == "pass" for r in nf),
        "hallucinated_answers": sum(r.get("stage") == "hallucinated_answer" for r in rows),
        "retrieval_recall@6": f"{sum(r['gold_rank'] is not None and r['gold_rank'] <= TOP_K_MODEL for r in ans)}/{len(ans)}",
        "failure_stages": dict(Counter(r["stage"] for r in rows if r["stage"])),
        "errors": sum(r["status"] == "error" for r in rows),
        "latency_p50_ms": round(_percentile(lat, 50)) if lat else None,
        "latency_p95_ms": round(_percentile(lat, 95)) if lat else None,
    }
    if status:
        out.update({"wall_seconds": status["wall_seconds"], "throughput_qps": status["throughput_qps"],
                    "concurrency": status["concurrency"], "unique_questions": status["unique_questions"]})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--retrieval-only", action="store_true")
    ap.add_argument("--provider", default=os.getenv("PROVIDER", "ollama"))
    ap.add_argument("--model")
    ap.add_argument("--sets", help="comma-separated set names (default: all available)")
    ap.add_argument("--concurrency", type=int)
    ap.add_argument("--skip-unconfigured", action="store_true", help="exit quietly if the provider has no key")
    ap.add_argument("--label", default="", help="free text stored with the run (hardware, notes)")
    args = ap.parse_args()

    sets, skipped = load_sets(args.sets.split(",") if args.sets else None)
    for s in skipped:
        print(f"skipped: {s}")
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    with tempfile.TemporaryDirectory() as data_dir:
        service = EvidenceService(data_dir)
        if args.retrieval_only:
            report = retrieval_eval(service, sets)
            print(f"\n{'set':<24}{'n':>4}{'R@1':>7}{'R@3':>7}{'R@6':>7}{'R@20':>7}{'MRR':>7}")
            for name, r in report.items():
                print(f"{name:<24}{r['answerable']:>4}{r['recall@1']:>7}{r['recall@3']:>7}{r['recall@6']:>7}"
                      f"{r['recall@20']:>7}{r['mrr']:>7}")
                for m in r["misses_at_6"]:
                    print(f"    miss {m['id']} rank={m['rank']} :: {m['question']}  top3={m['top3']}")
            (RESULTS / "retrieval.json").write_text(json.dumps({"stamp": stamp, "sets": report}, indent=2))
            print(f"\nSaved {RESULTS / 'retrieval.json'}")
            return

        try:
            provider = build_provider(args.provider, args.model)
        except ProviderError as exc:
            if args.skip_unconfigured:
                print(f"skip {args.provider}: {exc}")
                return
            raise SystemExit(str(exc))
        print(f"Provider {provider.name} · model {provider.model} · concurrency {args.concurrency or provider.max_concurrency}")
        all_rows, per_set = [], {}
        for s in sets:
            rows, status = run_set(service, s, provider.name, provider.model, args.concurrency)
            for r in rows:
                r["set"] = s["name"]
            all_rows += rows
            per_set[s["name"]] = {"kind": s["kind"], **summarise(rows, status)}
            p = per_set[s["name"]]
            print(f"  -> pass {p['pass']}/{p['questions']} · answerable {p['answerable_pass']}/{p['answerable']}"
                  f" · abstain {p['abstain_correct']}/{p['unanswerable']} · stages {p['failure_stages']}"
                  f" · wall {p.get('wall_seconds')}s · p50 {p['latency_p50_ms']}ms")

    safe_model = re.sub(r"[^\w.-]+", "_", provider.model)
    base = RESULTS / f"{stamp}_{provider.name}_{safe_model}"
    run = {"stamp": stamp, "provider": provider.name, "model": provider.model, "label": args.label,
           "prompt_version": PROMPT_VERSION, "concurrency": args.concurrency or provider.max_concurrency,
           "local": provider.is_local, "sets": per_set, "overall": summarise(all_rows)}
    base.with_suffix(".json").write_text(json.dumps(run, indent=2))
    with base.with_suffix(".rows.jsonl").open("w") as f:
        for r in all_rows:
            f.write(json.dumps(r) + "\n")
    print(f"\nOverall: {json.dumps(run['overall'])}\nSaved {base}.json")
    fails = [r for r in all_rows if r["outcome"] == "fail"]
    if fails:
        print("\nFailures:")
        for r in fails:
            print(f"  [{r['set']}] {r['id']} {r['stage']}: {r['question']} -> {r['status']} '{(r['answer'] or r['model_answer'])[:90]}' {r['notes'][:2]}")


if __name__ == "__main__":
    main()
