"""Concrete providers. Three wire protocols cover every backend we support:

- Ollama native API        -> Ollama (local, air-gapped)
- OpenAI-compatible API    -> OpenAI, vLLM, LM Studio, llama.cpp server, Groq,
                              OpenRouter, Gemini (OpenAI endpoint), Together, Mistral...
- Anthropic Messages API   -> Claude

All calls go through httpx with explicit timeouts and bounded retries with
backoff on 429/5xx, so a flaky endpoint degrades a batch instead of killing it.
"""

from __future__ import annotations

import json
import random
import time

import httpx

from evidence_qa.llm.base import Completion, ProviderError

RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}


def _post(url: str, payload: dict, headers: dict, timeout: float, retries: int = 3) -> dict:
    delay = 1.0
    last_error = None
    for attempt in range(retries + 1):
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0)) as client:
                response = client.post(url, json=payload, headers=headers)
            if response.status_code in RETRY_STATUS and attempt < retries:
                retry_after = response.headers.get("retry-after")
                wait = float(retry_after) if retry_after and retry_after.replace(".", "").isdigit() else delay
                time.sleep(min(wait, 30) + random.random() * 0.25)
                delay *= 2
                continue
            if response.status_code >= 400:
                raise ProviderError(f"HTTP {response.status_code} from {url}: {response.text[:300]}")
            return response.json()
        except httpx.ConnectError as exc:
            raise ProviderError(f"Cannot reach {url}. Is the server running? ({exc})") from exc
        except (httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(delay)
                delay *= 2
                continue
    raise ProviderError(f"Request to {url} failed after retries: {last_error}")


class OllamaProvider:
    """Local models through Ollama. Thinking is disabled: qwen3 otherwise spends
    most of its latency on hidden reasoning tokens, and the task is extraction,
    not reasoning. Output is constrained to the JSON schema by Ollama itself."""

    is_local = True

    def __init__(self, model: str, base_url: str = "http://localhost:11434", num_ctx: int = 8192,
                 max_concurrency: int = 1, timeout: float = 300.0, think: bool = False,
                 embed_model: str | None = None, name: str = "ollama"):
        if not model:
            raise ProviderError("Set OLLAMA_MODEL (for example qwen3:4b).")
        self.name, self.model, self.base_url = name, model, base_url.rstrip("/")
        self.num_ctx, self.max_concurrency, self.timeout, self.think = num_ctx, max_concurrency, timeout, think
        self.embed_model = embed_model
        self._think_supported = True

    def complete_json(self, system: str, user: str, schema: dict) -> Completion:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "format": schema,
            "keep_alive": "30m",
            "options": {"temperature": 0, "num_ctx": self.num_ctx, "num_predict": 700, "seed": 7},
        }
        if self._think_supported:
            payload["think"] = self.think
        try:
            data = _post(f"{self.base_url}/api/chat", payload, {}, self.timeout)
        except ProviderError as exc:
            if "think" in str(exc).lower() and self._think_supported:
                self._think_supported = False  # older Ollama or model without the flag
                return self.complete_json(system, user, schema)
            raise
        content = data.get("message", {}).get("content", "")
        return Completion(content, data.get("prompt_eval_count"), data.get("eval_count"))

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), 64):
            data = _post(f"{self.base_url}/api/embed",
                         {"model": self.embed_model or self.model, "input": texts[start:start + 64],
                          "keep_alive": "30m"}, {}, self.timeout)
            vectors.extend(data["embeddings"])
        return vectors


class OpenAICompatibleProvider:
    """Any server that speaks the OpenAI chat-completions protocol."""

    def __init__(self, name: str, model: str, base_url: str, api_key: str = "", is_local: bool = False,
                 max_concurrency: int = 8, timeout: float = 120.0, structured: str = "json_schema",
                 embed_model: str | None = None, extra_headers: dict | None = None):
        if not model:
            raise ProviderError(f"Set {name.upper()}_MODEL.")
        if not is_local and not api_key:
            raise ProviderError(f"Set {name.upper()}_API_KEY in .env to use {name}.")
        self.name, self.model, self.base_url, self.api_key = name, model, base_url.rstrip("/"), api_key
        self.is_local, self.max_concurrency, self.timeout = is_local, max_concurrency, timeout
        self.structured, self.embed_model = structured, embed_model
        self.extra_headers = extra_headers or {}
        self._dropped_params: set[str] = set()
        self._use_max_completion_tokens = False

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def complete_json(self, system: str, user: str, schema: dict) -> Completion:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "max_tokens": 700,
        }
        if self.structured == "json_schema":
            payload["response_format"] = {"type": "json_schema",
                                          "json_schema": {"name": "answer", "schema": schema, "strict": True}}
        elif self.structured == "json_object":
            payload["response_format"] = {"type": "json_object"}
        for key in self._dropped_params:
            payload.pop(key, None)
        if self._use_max_completion_tokens:
            payload["max_completion_tokens"] = payload.pop("max_tokens", 700)
        try:
            data = _post(f"{self.base_url}/chat/completions", payload, self._headers(), self.timeout)
        except ProviderError as exc:
            message = str(exc)
            # Some compatible servers reject json_schema; degrade once to json_object.
            if self.structured == "json_schema" and "response_format" in message:
                self.structured = "json_object"
                return self.complete_json(system, user, schema)
            # Newer OpenAI reasoning models reject temperature / max_tokens.
            if "max_tokens" in message and not self._use_max_completion_tokens:
                self._use_max_completion_tokens = True
                return self.complete_json(system, user, schema)
            if "temperature" in message and "temperature" not in self._dropped_params:
                self._dropped_params.add("temperature")
                return self.complete_json(system, user, schema)
            raise
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as exc:
            raise ProviderError(f"Unexpected response from {self.name}: {str(data)[:300]}") from exc
        usage = data.get("usage") or {}
        return Completion(text, usage.get("prompt_tokens"), usage.get("completion_tokens"))

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), 128):
            data = _post(f"{self.base_url}/embeddings",
                         {"model": self.embed_model or self.model, "input": texts[start:start + 128]},
                         self._headers(), self.timeout)
            vectors.extend(item["embedding"] for item in sorted(data["data"], key=lambda d: d["index"]))
        return vectors


class AnthropicProvider:
    """Claude through the Messages API. Structured output via a forced tool call."""

    is_local = False

    def __init__(self, model: str, api_key: str, base_url: str = "https://api.anthropic.com",
                 max_concurrency: int = 8, timeout: float = 120.0, name: str = "anthropic"):
        if not api_key:
            raise ProviderError("Set ANTHROPIC_API_KEY in .env to use Claude.")
        if not model:
            raise ProviderError("Set ANTHROPIC_MODEL.")
        self.name, self.model, self.api_key, self.base_url = name, model, api_key, base_url.rstrip("/")
        self.max_concurrency, self.timeout = max_concurrency, timeout

    def complete_json(self, system: str, user: str, schema: dict) -> Completion:
        payload = {
            "model": self.model,
            "max_tokens": 700,
            "temperature": 0,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "tools": [{"name": "submit_answer", "description": "Submit the grounded answer.",
                       "input_schema": schema}],
            "tool_choice": {"type": "tool", "name": "submit_answer"},
        }
        headers = {"x-api-key": self.api_key, "anthropic-version": "2023-06-01",
                   "content-type": "application/json"}
        data = _post(f"{self.base_url}/v1/messages", payload, headers, self.timeout)
        for block in data.get("content", []):
            if block.get("type") == "tool_use":
                usage = data.get("usage") or {}
                return Completion(json.dumps(block.get("input", {})), usage.get("input_tokens"),
                                  usage.get("output_tokens"))
        raise ProviderError(f"Claude returned no structured answer: {str(data)[:300]}")


class ExtractiveBaseline:
    """No model at all: return the best-matching sentence of the top record.

    Useful as a floor in the comparison table, for tests, and as a last-resort
    air-gapped mode on hardware that cannot run an LLM. It abstains when the
    question's content words are mostly absent from the evidence.
    """

    name = "extractive"
    model = "none"
    is_local = True
    max_concurrency = 8
    extractive = True
