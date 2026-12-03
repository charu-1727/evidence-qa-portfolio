"""Provider presets. Switching backend = changing one name (UI dropdown or PROVIDER=...).

Every preset reads its settings from the environment (.env):
    <NAME>_MODEL, <NAME>_API_KEY, <NAME>_BASE_URL, <NAME>_CONCURRENCY
so adding a new OpenAI-compatible host is one dictionary entry.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from evidence_qa.llm.base import ProviderError
from evidence_qa.llm.providers import (
    AnthropicProvider,
    ExtractiveBaseline,
    OllamaProvider,
    OpenAICompatibleProvider,
)


@dataclass(frozen=True)
class Preset:
    name: str
    label: str
    kind: str  # "ollama" | "openai" | "anthropic" | "extractive"
    is_local: bool
    base_url: str = ""
    default_model: str = ""
    needs_key: bool = False
    concurrency: int = 1
    structured: str = "json_schema"
    embed_model: str = ""


PRESETS: dict[str, Preset] = {p.name: p for p in [
    # ---- local / air-gapped -------------------------------------------------
    Preset("ollama", "Ollama (local)", "ollama", True, "http://localhost:11434", "qwen3:8b",
           concurrency=1, embed_model="nomic-embed-text"),
    Preset("lmstudio", "LM Studio (local)", "openai", True, "http://localhost:1234/v1", "qwen3-8b",
           concurrency=1, structured="json_schema"),
    Preset("vllm", "vLLM (local server)", "openai", True, "http://localhost:8000/v1",
           "Qwen/Qwen3-8B", concurrency=8),
    Preset("llamacpp", "llama.cpp server (local)", "openai", True, "http://localhost:8080/v1",
           "local-model", concurrency=1, structured="json_object"),
    Preset("extractive", "Extractive baseline (no LLM)", "extractive", True, concurrency=8),
    # ---- hosted ------------------------------------------------------------
    Preset("openai", "OpenAI", "openai", False, "https://api.openai.com/v1", "gpt-4.1-mini",
           needs_key=True, concurrency=8, embed_model="text-embedding-3-small"),
    Preset("anthropic", "Anthropic Claude", "anthropic", False, "https://api.anthropic.com",
           "claude-haiku-4-5", needs_key=True, concurrency=8),
    Preset("gemini", "Google Gemini", "openai", False,
           "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash",
           needs_key=True, concurrency=4, structured="json_object"),
    Preset("groq", "Groq", "openai", False, "https://api.groq.com/openai/v1",
           "qwen/qwen3-32b", needs_key=True, concurrency=4, structured="json_object"),
    Preset("openrouter", "OpenRouter", "openai", False, "https://openrouter.ai/api/v1",
           "qwen/qwen3-30b-a3b", needs_key=True, concurrency=8, structured="json_object"),
]}


def _env(name: str, key: str, default: str = "") -> str:
    return os.getenv(f"{name.upper()}_{key}", default).strip()


def default_provider_name() -> str:
    return os.getenv("PROVIDER", "ollama").strip().lower() or "ollama"


def describe_presets() -> list[dict]:
    """For the UI: every preset, whether it is configured, and its model."""
    out = []
    for p in PRESETS.values():
        model = _env(p.name, "MODEL", p.default_model)
        configured = (not p.needs_key) or bool(_env(p.name, "API_KEY"))
        out.append({"name": p.name, "label": p.label, "local": p.is_local, "model": model,
                    "configured": configured,
                    "hint": "" if configured else f"add {p.name.upper()}_API_KEY to .env"})
    return out


def build_provider(name: str | None = None, model: str | None = None):
    name = (name or default_provider_name()).lower()
    if name not in PRESETS:
        raise ProviderError(f"Unknown provider '{name}'. Choose one of: {', '.join(PRESETS)}")
    p = PRESETS[name]
    model = (model or _env(name, "MODEL", p.default_model)).strip()
    base_url = _env(name, "BASE_URL", p.base_url)
    concurrency = int(_env(name, "CONCURRENCY", str(p.concurrency)) or p.concurrency)
    if p.kind == "extractive":
        return ExtractiveBaseline()
    if p.kind == "ollama":
        return OllamaProvider(model=model, base_url=base_url, max_concurrency=concurrency,
                              num_ctx=int(_env(name, "NUM_CTX", "8192")),
                              think=_env(name, "THINK", "false").lower() == "true",
                              embed_model=_env(name, "EMBED_MODEL", p.embed_model), name=name)
    if p.kind == "anthropic":
        return AnthropicProvider(model=model, api_key=_env(name, "API_KEY"), base_url=base_url,
                                 max_concurrency=concurrency)
    return OpenAICompatibleProvider(
        name=name, model=model, base_url=base_url, api_key=_env(name, "API_KEY"),
        is_local=p.is_local, max_concurrency=concurrency,
        structured=_env(name, "STRUCTURED", p.structured),
        embed_model=_env(name, "EMBED_MODEL", p.embed_model) or None,
    )


def build_embedder():
    """Optional dense retrieval. EMBEDDINGS=none|ollama|openai (default none).

    Off by default so the app runs with nothing but one Ollama model pulled;
    turning it on is measured in EVALUATION.md.
    """
    choice = os.getenv("EMBEDDINGS", "none").strip().lower()
    if choice in ("", "none", "off", "false"):
        return None
    provider = build_provider(choice)
    if not hasattr(provider, "embed"):
        raise ProviderError(f"Provider '{choice}' cannot produce embeddings.")
    embed_model = getattr(provider, "embed_model", None)
    if embed_model:
        provider.model_for_embeddings = embed_model
    return provider
