"""Hybrid retrieval over one document's evidence records.

Signals, fused with reciprocal-rank fusion (RRF):
  1. BM25 over words (light stemming, negations kept)     - policy wording
  2. character 3-5-gram TF-IDF                              - codes, typos, abbreviations
  3. dense embeddings (optional, local or hosted)           - paraphrase / synonyms
Then identifier logic on top of the fused score:
  - a record *labelled* with an identifier from the question (row "Nr.: 5.1",
    heading "5.1 Policies ...") is promoted strongly;
  - a record that merely *mentions* it (a cross-reference) gets a small bump.

Why RRF and not a weighted score sum: the three scorers live on different
scales that shift with document length; ranks are comparable, raw scores are
not. No per-document tuning is needed.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from evidence_qa.identifiers import identifier_set, leading_identifiers
from evidence_qa.models import EvidenceChunk

RRF_K = 60
LABEL_BONUS = 1.0
MENTION_BONUS = 0.02  # roughly "one good rank" in RRF units

# Small stop list; deliberately keeps "no", "not", "never", "without".
STOPWORDS = frozenset(
    ["a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "by", "with", "at", "from", "as", "is", "are", "was", "were", "be", "been", "being", "this", "that", "these", "those", "it", "its", "do", "does", "did", "has", "have", "had", "what", "which", "who", "whom", "whose", "when", "where", "why", "how", "can", "could", "should", "would", "will", "shall", "may", "might", "must", "our", "we", "you", "your", "their", "they", "there", "than", "then", "so", "such", "any", "all", "about", "into", "over", "under", "per", "via", "i", "me", "my", "us"]
)
_TOKEN = re.compile(r"[a-z0-9]+(?:[.-][a-z0-9]+)*")


def _stem(token: str) -> str:
    if len(token) <= 4 or any(ch.isdigit() for ch in token):
        return token
    for suffix, repl in (("ies", "y"), ("ing", ""), ("edly", ""), ("ed", ""), ("es", ""), ("s", "")):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: -len(suffix)] + repl
    return token


def tokenize(text: str) -> list[str]:
    tokens = []
    for raw in _TOKEN.findall(text.casefold()):
        if raw in STOPWORDS:
            continue
        tokens.append(_stem(raw))
        if "-" in raw or "." in raw:  # also index the pieces of "multi-factor", "cc6.1"
            tokens.extend(_stem(p) for p in re.split(r"[.-]", raw) if p and p not in STOPWORDS)
    return tokens


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.2, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = [Counter(d) for d in docs]
        self.lengths = np.array([len(d) for d in docs], dtype=float)
        self.avgdl = float(self.lengths.mean()) if len(docs) else 0.0
        df = Counter(term for d in self.docs for term in d)
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: list[str]) -> np.ndarray:
        out = np.zeros(len(self.docs))
        if not self.avgdl:
            return out
        norm = self.k1 * (1 - self.b + self.b * self.lengths / self.avgdl)
        for term in set(query):
            idf = self.idf.get(term)
            if idf is None:
                continue
            tf = np.array([d.get(term, 0) for d in self.docs], dtype=float)
            out += idf * tf * (self.k1 + 1) / (tf + norm)
        return out


@dataclass(frozen=True)
class SearchHit:
    chunk: EvidenceChunk
    score: float
    rank: int
    signals: dict = field(default_factory=dict)


def _ranks(scores: np.ndarray) -> np.ndarray:
    """1-based rank per position (ties broken by position); zero scores rank last."""
    order = np.argsort(-scores, kind="stable")
    ranks = np.empty(len(scores), dtype=float)
    ranks[order] = np.arange(1, len(scores) + 1)
    ranks[scores <= 0] = np.inf
    return ranks


class EvidenceIndex:
    """Search one extracted document. Build once per document, reuse for every question."""

    def __init__(self, chunks: list[EvidenceChunk], embedder=None, embeddings: np.ndarray | None = None):
        # Header rows of a spreadsheet describe columns; they are not evidence.
        self.chunks = [c for c in chunks if c.metadata.get("kind") != "header"]
        if not self.chunks:
            raise ValueError("Cannot index an empty document.")
        texts = [f"{c.heading or ''}\n{c.text}".strip() for c in self.chunks]
        self.bm25 = BM25([tokenize(t) for t in texts])
        self.char = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True,
                                    lowercase=True, min_df=1)
        self.char_matrix = self.char.fit_transform(texts)
        self.labels = [set(c.metadata.get("labels") or ()) or leading_identifiers(c.text) for c in self.chunks]
        self.mentions = [set(c.identifiers) or identifier_set(c.text) for c in self.chunks]
        self.embedder = embedder
        self.embeddings = embeddings
        if embedder is not None and embeddings is None:
            self.embeddings = self._normalise(np.array(embedder.embed(texts), dtype=np.float32))

    @staticmethod
    def _normalise(matrix: np.ndarray) -> np.ndarray:
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return matrix / norms

    @property
    def uses_embeddings(self) -> bool:
        return self.embeddings is not None

    def search(self, question: str, top_k: int = 6, sheet: str | None = None) -> list[SearchHit]:
        if not question.strip() or top_k < 1:
            return []
        n = len(self.chunks)
        bm25 = self.bm25.scores(tokenize(question))
        char = (self.char_matrix @ self.char.transform([question]).T).toarray().ravel()
        signals = {"bm25": bm25, "char": char}
        if self.embeddings is not None and self.embedder is not None:
            q = self._normalise(np.array(self.embedder.embed([question]), dtype=np.float32))[0]
            signals["dense"] = self.embeddings @ q

        fused = np.zeros(n)
        rank_by_signal = {}
        for name, scores in signals.items():
            ranks = _ranks(scores)
            rank_by_signal[name] = ranks
            fused += np.where(np.isfinite(ranks), 1.0 / (RRF_K + ranks), 0.0)

        wanted = identifier_set(question)
        if wanted:
            for i in range(n):
                if wanted & self.labels[i]:
                    fused[i] += LABEL_BONUS
                elif wanted & self.mentions[i]:
                    fused[i] += MENTION_BONUS

        if sheet is not None:
            for i, chunk in enumerate(self.chunks):
                if chunk.location.sheet != sheet:
                    fused[i] = -1

        # Lexical evidence of *some* overlap is required unless dense retrieval is on.
        has_signal = (bm25 > 0) | (char > 0.05)
        if "dense" in signals:
            has_signal |= signals["dense"] > 0.3
        order = np.argsort(-fused, kind="stable")
        hits = []
        for i in order:
            if fused[i] <= 0 or not has_signal[i]:
                continue
            hits.append(SearchHit(
                chunk=self.chunks[i],
                score=float(fused[i]),
                rank=len(hits) + 1,
                signals={name: (int(r[i]) if np.isfinite(r[i]) else None) for name, r in rank_by_signal.items()},
            ))
            if len(hits) >= top_k:
                break
        return hits
