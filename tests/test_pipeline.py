import json

from conftest import ScriptedProvider

from evidence_qa.ingestion import extract_document
from evidence_qa.llm.base import ProviderError
from evidence_qa.llm.registry import build_provider
from evidence_qa.qa import answer_question
from evidence_qa.retrieval.index import EvidenceIndex


def _index(fixtures_dir, name="change_policy.docx"):
    path = fixtures_dir / name
    chunks, _ = extract_document(path.name, path.read_bytes())
    return EvidenceIndex(chunks)


def test_verified_answer(fixtures_dir):
    r = answer_question("Who must approve production changes before deployment?", _index(fixtures_dir), ScriptedProvider())
    assert r.status == "answered"
    assert r.citations and r.citations[0].verified
    assert r.citations[0].span is not None
    assert r.retrieval_ms >= 0 and r.generation_ms >= 0


def test_invented_quote_is_not_shown_as_answer(fixtures_dir):
    fake = ScriptedProvider(lambda q, recs: {"status": "answered", "answer": "The CISO approves all changes.",
                                             "citations": [{"id": "E1", "quote": "The CISO approves all changes"}]})
    r = answer_question("Who approves changes?", _index(fixtures_dir), fake)
    assert r.status == "needs_review" and r.answer == ""
    assert r.model_answer == "The CISO approves all changes."


def test_number_not_in_evidence_goes_to_review(fixtures_dir):
    def reply(q, recs):
        alias = next(k for k, v in recs.items() if "48 hours" in v)
        return {"status": "answered", "answer": "Within 24 hours.",
                "citations": [{"id": alias, "quote": "reviewed by the CAB within 48 hours"}]}
    r = answer_question("Within how many hours must emergency changes be reviewed?", _index(fixtures_dir),
                        ScriptedProvider(reply))
    assert r.status == "needs_review"


def test_abstention_and_no_hits(fixtures_dir):
    r = answer_question("What was the 2025 revenue?", _index(fixtures_dir), ScriptedProvider())
    assert r.status == "not_found" and not r.citations
    r = answer_question("zzzz qqqq", _index(fixtures_dir), ScriptedProvider())
    assert r.status == "not_found"


def test_malformed_json_is_retried_once(fixtures_dir):
    replies = iter(["not json at all", json.dumps({"status": "not_found", "answer": "x", "citations": []})])
    fake = ScriptedProvider(lambda q, recs: next(replies))
    r = answer_question("Who owns Atlas?", _index(fixtures_dir), fake)
    assert r.status == "not_found" and fake.calls == 2


def test_provider_failure_is_an_error_row_not_a_crash(fixtures_dir):
    class Down(ScriptedProvider):
        def complete_json(self, *a):
            raise ProviderError("Cannot reach http://localhost:11434")
    r = answer_question("Who owns Atlas?", _index(fixtures_dir), Down())
    assert r.status == "error" and "11434" in r.error


def test_extractive_baseline_runs_without_a_model(fixtures_dir):
    r = answer_question("Who must approve production changes before deployment?", _index(fixtures_dir),
                        build_provider("extractive"))
    assert r.status == "answered" and "Change Advisory Board" in r.answer
