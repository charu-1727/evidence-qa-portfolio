"""Retrieval ablation: which signal earns its place? (no model needed)

Runs recall@1 / recall@6 on every golden set with parts of the ranker switched off.
    python scripts/ablate_retrieval.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

from evidence_qa.ingestion import extract_document  # noqa: E402
from evidence_qa.retrieval import index as idx_mod  # noqa: E402
from run_eval import is_gold, load_sets  # noqa: E402

VARIANTS = {
    "full (BM25 + char + identifiers)": {},
    "no identifier logic": {"LABEL_BONUS": 0.0, "MENTION_BONUS": 0.0},
    "BM25 only (+ identifiers)": {"drop": "char"},
    "char n-grams only (+ identifiers)": {"drop": "bm25"},
}


def run(variant: dict, sets) -> dict:
    saved = {k: getattr(idx_mod, k) for k in ("LABEL_BONUS", "MENTION_BONUS")}
    for k, v in variant.items():
        if k != "drop":
            setattr(idx_mod, k, v)
    original_scores = idx_mod.BM25.scores
    original_transform = None
    if variant.get("drop") == "bm25":
        idx_mod.BM25.scores = lambda self, q: np.zeros(len(self.docs))
    out = {}
    try:
        for s in sets:
            chunks, _ = extract_document(Path(s["document"]).name, (ROOT / s["document"]).read_bytes())
            index = idx_mod.EvidenceIndex(chunks)
            if variant.get("drop") == "char":
                original_transform = index.char.transform
                index.char_matrix = index.char_matrix * 0
            r1 = r6 = n = 0
            for case in s["cases"]:
                if case["expected_status"] != "answered" or not case["gold_evidence"]:
                    continue
                hits = index.search(case["question"], top_k=6)
                ranks = [h.rank for h in hits if is_gold(h.chunk.text, case["gold_evidence"])]
                n += 1
                r1 += bool(ranks and ranks[0] == 1)
                r6 += bool(ranks)
            out[s["name"]] = (r1, r6, n)
    finally:
        for k, v in saved.items():
            setattr(idx_mod, k, v)
        idx_mod.BM25.scores = original_scores
        del original_transform
    return out


def main():
    sets, skipped = load_sets(None)
    results = {name: run(v, sets) for name, v in VARIANTS.items()}
    names = [s["name"] for s in sets]
    print("| Variant | " + " | ".join(names) + " | Total R@1 | Total R@6 |")
    print("|---|" + "---|" * (len(names) + 2))
    for variant, res in results.items():
        cells = [f"{res[n][0]}/{res[n][2]} · {res[n][1]}/{res[n][2]}" for n in names]
        t1, t6, tn = (sum(res[n][i] for n in names) for i in range(3))
        print(f"| {variant} | " + " | ".join(cells) + f" | {t1}/{tn} | {t6}/{tn} |")
    print("\nCells are recall@1 · recall@6.")


if __name__ == "__main__":
    main()
