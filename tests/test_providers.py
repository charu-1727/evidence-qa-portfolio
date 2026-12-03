import json

import pytest

from evidence_qa.llm import providers
from evidence_qa.llm.base import ProviderError
from evidence_qa.llm.registry import build_provider, describe_presets


def test_ollama_disables_thinking_and_constrains_json(monkeypatch):
    sent = {}

    def fake_post(url, payload, headers, timeout, retries=3):
        sent.update(payload)
        return {"message": {"content": '{"status":"not_found","answer":"","citations":[]}'}, "eval_count": 5}

    monkeypatch.setattr(providers, "_post", fake_post)
    p = build_provider("ollama", "qwen3:4b")
    out = p.complete_json("sys", "user", {"type": "object"})
    assert sent["think"] is False and sent["format"] == {"type": "object"}
    assert sent["options"]["temperature"] == 0
    assert json.loads(out.text)["status"] == "not_found"


def test_ollama_retries_without_think_flag_on_old_servers(monkeypatch):
    calls = []

    def fake_post(url, payload, headers, timeout, retries=3):
        calls.append(dict(payload))
        if "think" in payload:
            raise ProviderError('HTTP 400: "think" value is not supported')
        return {"message": {"content": "{}"}}

    monkeypatch.setattr(providers, "_post", fake_post)
    build_provider("ollama", "llama3").complete_json("s", "u", {})
    assert "think" in calls[0] and "think" not in calls[1]


def test_openai_compatible_falls_back_for_reasoning_models(monkeypatch):
    calls = []

    def fake_post(url, payload, headers, timeout, retries=3):
        calls.append(dict(payload))
        if "max_tokens" in payload:
            raise ProviderError("HTTP 400: Unsupported parameter: 'max_tokens'")
        return {"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 3}}

    monkeypatch.setattr(providers, "_post", fake_post)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    build_provider("openai").complete_json("s", "u", {})
    assert "max_completion_tokens" in calls[-1]


def test_anthropic_reads_forced_tool_call(monkeypatch):
    def fake_post(url, payload, headers, timeout, retries=3):
        assert payload["tool_choice"]["name"] == "submit_answer"
        assert headers["x-api-key"] == "k"
        return {"content": [{"type": "tool_use", "input": {"status": "answered", "answer": "a", "citations": []}}]}

    monkeypatch.setattr(providers, "_post", fake_post)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    out = build_provider("anthropic").complete_json("s", "u", {})
    assert json.loads(out.text)["answer"] == "a"


def test_hosted_provider_without_key_fails_clearly(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="OPENAI_API_KEY"):
        build_provider("openai")
    names = {p["name"]: p for p in describe_presets()}
    assert names["ollama"]["configured"] and names["ollama"]["local"]
