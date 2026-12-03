"""Model-provider interface. Every backend (local or hosted) implements this."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class ProviderError(RuntimeError):
    """A provider call failed (network, auth, rate limit, bad output)."""


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None


@runtime_checkable
class LLMProvider(Protocol):
    name: str  # preset name, e.g. "ollama"
    model: str
    is_local: bool
    max_concurrency: int

    def complete_json(self, system: str, user: str, schema: dict) -> Completion:
        """Return a JSON document that follows `schema`."""
        ...


@runtime_checkable
class Embedder(Protocol):
    name: str
    model: str

    def embed(self, texts: list[str]) -> list[list[float]]:
        ...
