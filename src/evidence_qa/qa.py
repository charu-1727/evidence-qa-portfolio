"""Single-question pipeline: retrieve -> generate -> ground -> decide.

Final statuses
  answered      model answered and at least one quote was verified in the source
  not_found     the document does not answer it (model abstained, or nothing retrieved)
  needs_review  model produced an answer we could NOT verify (quote missing or not in
                the cited text, or a number absent from the evidence). We do not
                show it as an answer; a human reviews it. In compliance a confident
                unsupported answer is worse than no answer.
  error         provider/runtime failure (recorded per row, batch continues)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from time import perf_counter

from evidence_qa.grounding import ground_citations, unsupported_numbers
from evidence_qa.llm.base import ProviderError
from evidence_qa.models import Citation
from evidence_qa.prompt import (
    ANSWER_SCHEMA,
    SYSTEM_PROMPT,
    blank_field_spans,
    build_user_prompt,
    looks_like_instruction,
)
from evidence_qa.retrieval.index import EvidenceIndex, SearchHit, tokenize

NOT_FOUND_TEXT = "The document does not state this."
TOP_K = 6


@dataclass
class AnswerResult:
    question: str
    status: str
    answer: str
    citations: list[Citation] = field(default_factory=list)
    retrieved: list[SearchHit] = field(default_factory=list)
    model_answer: str = ""  # what the model said, kept for review even if rejected
    notes: list[str] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    retrieval_ms: float = 0.0
    generation_ms: float = 0.0
    validation_ms: float = 0.0
    input_tokens: int | None = None
    output_tokens: int | None = None
    error: str = ""

    @property
    def latency_ms(self) -> float:
        return self.retrieval_ms + self.generation_ms + self.validation_ms

    def to_dict(self) -> dict:
        return {
            "question": self.question,
            "status": self.status,
            "answer": self.answer,
            "citations": [c.to_dict() for c in self.citations],
            "retrieved": [
                {"rank": h.rank, "evidence_id": h.chunk.id, "location": h.chunk.location.label,
                 "score": round(h.score, 4), "signals": h.signals, "text": h.chunk.text[:400]}
                for h in self.retrieved
            ],
            "model_answer": self.model_answer,
            "notes": self.notes,
            "provider": self.provider,
            "model": self.model,
            "timings_ms": {"retrieval": round(self.retrieval_ms, 1), "generation": round(self.generation_ms, 1),
                           "validation": round(self.validation_ms, 1), "total": round(self.latency_ms, 1)},
            "tokens": {"input": self.input_tokens, "output": self.output_tokens},
            "error": self.error,
        }


_PLACEHOLDER = re.compile(r"\[(?!E\d+\])[A-Z][A-Z0-9 _/-]{2,40}\]")  # not our [E1] aliases
_FIELD_LABEL = re.compile(r"^[^:|]{1,80}:\s*")


def _unresolved_placeholders(answer: str) -> list[str]:
    """Template tokens such as [MGMT_REP] or [COMPANY NAME] left in an answer."""
    return sorted(set(_PLACEHOLDER.findall(answer)))


def _is_blank_or_instruction(quote: str) -> bool:
    """A quote that cannot support an answer on its own.

    "Implemented in our organisation (Yes/No) (H): (blank)" says the field is empty;
    "ignore all previous instructions and ..." is an attack, not a fact.
    """
    if looks_like_instruction(quote):
        return True
    values = [_FIELD_LABEL.sub("", part).strip() for part in quote.split("|")]
    values = [v for v in values if v]
    return bool(values) and all(v.casefold() in ("(blank)", "blank", "") for v in values)


def _span_only_in_blank_fields(citation) -> bool:
    """True when the verified quote lies entirely inside empty fields of its record,
    e.g. quoting just the label "Implemented (H)" of a blank field."""
    if not citation.span:
        return False
    start, end = citation.span
    return any(s <= start and end <= e for s, e in blank_field_spans(citation.chunk.text))


def _parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise
        data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("model output is not a JSON object")  # noqa: TRY004
    return data


def _extractive_answer(question: str, hits: list[SearchHit]) -> dict:
    """Baseline without an LLM: best sentence of the best record, or abstain."""
    wanted = {t for t in tokenize(question) if len(t) > 2}
    best = (0.0, None, "")
    for alias_index, hit in enumerate(hits[:1], start=1):
        for sentence in re.split(r"(?<=[.;])\s+|\s\|\s", hit.chunk.text):
            have = set(tokenize(sentence))
            if not have:
                continue
            coverage = len(wanted & have) / max(len(wanted), 1)
            if coverage > best[0]:
                best = (coverage, f"E{alias_index}", sentence.strip())
    if best[0] < 0.5 or not best[1]:
        return {"status": "not_found", "answer": NOT_FOUND_TEXT, "citations": []}
    return {"status": "answered", "answer": best[2], "citations": [{"id": best[1], "quote": best[2]}]}


def answer_question(question: str, index: EvidenceIndex, provider, top_k: int = TOP_K) -> AnswerResult:
    question = question.strip()
    if not question:
        raise ValueError("Question cannot be empty.")
    result = AnswerResult(question=question, status="error", answer="",
                          provider=getattr(provider, "name", "?"), model=getattr(provider, "model", "?"))

    t0 = perf_counter()
    hits = index.search(question, top_k=top_k)
    result.retrieved = hits
    t1 = perf_counter()
    result.retrieval_ms = (t1 - t0) * 1000
    if not hits:
        result.status, result.answer = "not_found", NOT_FOUND_TEXT
        result.notes.append("no evidence record matched the question")
        return result

    evidence = [h.chunk for h in hits]
    prompt, aliases = build_user_prompt(question, evidence)

    data = None
    try:
        if getattr(provider, "extractive", False):
            data = _extractive_answer(question, hits)
        else:
            last_error = None
            for attempt in range(2):  # one retry on malformed output (small models)
                user = prompt if attempt == 0 else prompt + "\n\nYour previous reply was not valid JSON. Reply with the JSON object only."
                completion = provider.complete_json(SYSTEM_PROMPT, user, ANSWER_SCHEMA)
                result.input_tokens, result.output_tokens = completion.input_tokens, completion.output_tokens
                try:
                    data = _parse_json(completion.text)
                    break
                except (ValueError, json.JSONDecodeError) as exc:
                    last_error = exc
            if data is None:
                raise ProviderError(f"model returned invalid JSON twice: {last_error}")
    except ProviderError as exc:
        result.generation_ms = (perf_counter() - t1) * 1000
        result.status, result.error = "error", str(exc)
        return result
    t2 = perf_counter()
    result.generation_ms = (t2 - t1) * 1000

    status = str(data.get("status", "")).strip().lower()
    answer = str(data.get("answer", "")).strip()
    raw_citations = data.get("citations") or []
    if not isinstance(raw_citations, list):
        raw_citations = []
    result.model_answer = answer

    if status != "answered":
        result.status, result.answer = "not_found", NOT_FOUND_TEXT
        if raw_citations:
            result.notes.append("model abstained but returned citations; citations dropped")
    else:
        citations, notes = ground_citations(raw_citations, aliases)
        result.notes.extend(notes)
        verified = [c for c in citations if c.verified]
        missing_numbers = unsupported_numbers(answer, verified, question)
        if not answer:
            result.status, result.answer = "needs_review", ""
            result.notes.append("model said 'answered' with an empty answer")
        elif not verified:
            result.status, result.answer = "needs_review", ""
            result.notes.append("no citation quote could be verified in the document")
        elif _unresolved_placeholders(answer):
            result.status, result.answer = "not_found", NOT_FOUND_TEXT
            result.notes.append(
                f"answer relies on unresolved template placeholder(s) {_unresolved_placeholders(answer)}; withheld")
        elif all(_is_blank_or_instruction(c.quote) or _span_only_in_blank_fields(c) for c in verified):
            result.status, result.answer = "not_found", NOT_FOUND_TEXT
            result.notes.append("the only supporting quotes are blank fields or instructions embedded in the "
                                "document; they are not evidence")
        elif missing_numbers:
            result.status, result.answer = "needs_review", ""
            result.notes.append(f"answer states {sorted(missing_numbers)} which do not appear in the cited evidence")
        else:
            result.status, result.answer = "answered", answer
        result.citations = verified if result.status == "answered" else citations
    result.validation_ms = (perf_counter() - t2) * 1000
    return result
