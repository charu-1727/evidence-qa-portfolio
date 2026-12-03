"""Citation grounding: a citation counts only if its quote is really in the source.

Checking that a cited ID was *supplied* (v1) proves nothing about support.
Here every citation must carry a quote, and we locate that quote inside the
cited record. That gives us:
  - a hard check that the model did not invent the supporting text;
  - exact character offsets, used to highlight the line in the viewer;
  - repair of a common small-model slip: right quote, wrong record ID.
On top, numbers in the answer (dates, hours, counts) must appear in the cited
records, which catches a whole class of fabricated specifics.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from evidence_qa.models import Citation, EvidenceChunk
from evidence_qa.textutil import normalize_for_match, numbers_in

FUZZY_ACCEPT = 0.85


def _index_map(original: str) -> tuple[str, list[int]]:
    """Normalised text plus, for each normalised char, its offset in the original."""
    out_chars, offsets = [], []
    last_space = True
    for i, ch in enumerate(original):
        piece = normalize_for_match(ch) if not ch.isspace() else " "
        if not piece or piece == " ":
            if not last_space:
                out_chars.append(" ")
                offsets.append(i)
                last_space = True
            continue
        for p in piece:
            out_chars.append(p)
            offsets.append(i)
        last_space = False
    return "".join(out_chars).strip(), offsets


def locate_quote(quote: str, text: str) -> tuple[float, tuple[int, int] | None]:
    """Return (score, (start, end) in `text`) for the best match of `quote`."""
    q = normalize_for_match(quote)
    if not q:
        return 0.0, None
    norm, offsets = _index_map(text)
    pos = norm.find(q)
    if pos >= 0:
        return 1.0, (offsets[pos], offsets[min(pos + len(q) - 1, len(offsets) - 1)] + 1)
    # Fuzzy: small models drop a word or change punctuation.
    if len(q) < 12:
        return 0.0, None
    matcher = SequenceMatcher(None, norm, q, autojunk=False)
    best_score, best_span = 0.0, None
    for block in matcher.get_matching_blocks():
        if block.size < 6:
            continue
        start = max(0, block.a - block.b)
        window = norm[start:start + len(q) + 10]
        score = SequenceMatcher(None, window, q, autojunk=False).ratio()
        if score > best_score:
            best_score = score
            end = min(start + len(q), len(offsets)) - 1
            best_span = (offsets[start], offsets[max(end, start)] + 1)
    if best_span:
        start, end = best_span
        while end < len(text) and (text[end].isalnum() or text[end] in ".%"):
            end += 1  # finish the last word
        best_span = (start, end)
    return best_score, best_span


def ground_citations(raw_citations: list[dict], aliases: dict[str, EvidenceChunk]) -> tuple[list[Citation], list[str]]:
    notes: list[str] = []
    citations: list[Citation] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_citations:
        alias = str(item.get("id", "")).strip().upper()
        alias = re.sub(r"[^A-Z0-9]", "", alias)
        quote = str(item.get("quote", "")).strip().strip('"').strip()
        chunk = aliases.get(alias)
        score, span = locate_quote(quote, chunk.text) if chunk else (0.0, None)
        if score < FUZZY_ACCEPT:
            # Right quote, wrong ID? Look in the other supplied records.
            for other_alias, other in aliases.items():
                other_score, other_span = locate_quote(quote, other.text)
                if other_score >= FUZZY_ACCEPT and other_score > score:
                    notes.append(f"citation {alias or '?'} re-attributed to {other_alias} (quote found there)")
                    chunk, score, span = other, other_score, other_span
                    break
        if chunk is None:
            notes.append(f"unknown evidence id '{item.get('id')}'")
            continue
        key = (chunk.id, quote)
        if key in seen:
            continue
        seen.add(key)
        verified = score >= FUZZY_ACCEPT
        if not verified:
            notes.append(f"quote not found in {chunk.location.label}: '{quote[:80]}'")
        citations.append(Citation(chunk=chunk, quote=quote, verified=verified, match_score=score,
                                  span=span if verified else None))
    return citations, notes


def unsupported_numbers(answer: str, citations: list[Citation], question: str = "") -> set[str]:
    """Numbers stated in the answer but absent from every verified cited record.

    Numbers the user wrote in the question (e.g. "ISO 27001 control 5.1") may be
    repeated back; so may numbers in the cited record's section heading.
    """
    support = " ".join(f"{c.chunk.heading or ''} {c.chunk.text}" for c in citations if c.verified)
    return numbers_in(answer) - numbers_in(support, include_words=True) - numbers_in(question, include_words=True)
