import json
import re
from pathlib import Path

import pytest

from evidence_qa.llm.base import Completion

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "eval" / "fixtures"
SAMPLES = ROOT / "sample_data"


class ScriptedProvider:
    """Deterministic stand-in for a model: returns whatever `reply(question, records)` builds."""

    is_local = True

    def __init__(self, reply=None, name="fake", model="fake-1", max_concurrency=4, delay=0.0):
        self.name, self.model, self.max_concurrency = name, model, max_concurrency
        self.reply = reply or oracle_reply
        self.delay = delay
        self.calls = 0

    def complete_json(self, system, user, schema):
        import time
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        question = re.search(r"QUESTION: (.*)", user).group(1)
        records = dict(re.findall(r'<record id="(E\d+)"[^>]*>.*?TEXT: (.*?)\n', user, flags=re.DOTALL))
        out = self.reply(question, records)
        return Completion(out if isinstance(out, str) else json.dumps(out))


def oracle_reply(question, records):
    """Pick the record sharing most words with the question and quote its start."""
    if "revenue" in question.lower():
        return {"status": "not_found", "answer": "The document does not state this.", "citations": []}
    words = set(re.findall(r"\w+", question.lower()))
    best = max(records, key=lambda k: len(words & set(re.findall(r"\w+", records[k].lower()))))
    quote = " ".join(records[best].split()[:8])
    return {"status": "answered", "answer": quote, "citations": [{"id": best, "quote": quote}]}


@pytest.fixture
def fixtures_dir():
    return FIXTURES


@pytest.fixture
def samples_dir():
    return SAMPLES
