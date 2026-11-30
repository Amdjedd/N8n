from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class ProviderError(Exception):
    """Erreur générique d'un fournisseur (réessayable sur un autre candidat)."""


class ProviderUnavailable(ProviderError):
    """Fournisseur injoignable ou non configuré."""


class ProviderRefusal(ProviderError):
    """Le modèle a refusé la requête (stop_reason=refusal)."""


@dataclass
class LLMRequest:
    system: str
    messages: list[dict[str, str]]
    max_tokens: int = 4096
    json_schema: dict[str, Any] | None = None
    effort: str | None = None
    temperature: float = 0.2
    meta: dict[str, Any] = field(default_factory=dict)
    num_ctx: int | None = None  # fenêtre de contexte demandée (Ollama) ; None = valeur du fournisseur

    def prompt_chars(self) -> int:
        return len(self.system) + sum(len(m.get("content", "")) for m in self.messages)


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    truncated: bool = False
    raw_stop_reason: str | None = None


class LLMProvider(Protocol):
    name: str
    paid: bool

    def available(self) -> bool: ...

    def has_model(self, model: str) -> bool: ...

    def generate(self, model: str, req: LLMRequest) -> LLMResult: ...
