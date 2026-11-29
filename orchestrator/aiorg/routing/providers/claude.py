"""Fournisseur Claude (SDK officiel Anthropic, API Messages).

- Pensée adaptative par défaut (paramètre `thinking` omis) ; profondeur
  pilotée par `output_config.effort`.
- Sorties structurées via `output_config.format` (JSON Schema).
- Repli serveur en cas de refus (`fallbacks="default"`, beta
  server-side-fallback-2026-07-01), désactivable dans models.yaml.
- La clé est lue par le SDK depuis ANTHROPIC_API_KEY (jamais journalisée).
"""
from __future__ import annotations

import logging
import os
from typing import Any

from .base import LLMRequest, LLMResult, ProviderError, ProviderRefusal, ProviderUnavailable

log = logging.getLogger("aiorg.claude")
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeProvider:
    name = "claude"
    paid = True

    def __init__(self, pricing: dict[str, dict[str, float]], timeout_s: float = 180,
                 max_retries: int = 2, refusal_fallback: bool = True, client: Any = None):
        self.pricing = pricing or {}
        self.refusal_fallback = refusal_fallback
        self._client = client
        self._timeout = timeout_s
        self._max_retries = max_retries

    @property
    def client(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic(timeout=self._timeout, max_retries=self._max_retries)
        return self._client

    def available(self) -> bool:
        return self._client is not None or bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())

    def has_model(self, model: str) -> bool:
        return True  # validé côté API

    def price(self, model: str) -> dict[str, float]:
        return self.pricing.get(model, {"input": 5.0, "output": 25.0})  # prudence si inconnu

    def estimate_cost(self, model: str, prompt_chars: int, max_tokens: int) -> float:
        p = self.price(model)
        expected_out = min(max_tokens, 2000)
        return (prompt_chars / 4 * p["input"] + expected_out * p["output"]) / 1_000_000

    def _cost(self, model: str, u: Any) -> float:
        p = self.price(model)
        tin = getattr(u, "input_tokens", 0) or 0
        tout = getattr(u, "output_tokens", 0) or 0
        cache_w = getattr(u, "cache_creation_input_tokens", 0) or 0
        cache_r = getattr(u, "cache_read_input_tokens", 0) or 0
        return (tin * p["input"] + cache_w * p["input"] * 1.25 + cache_r * p["input"] * 0.1
                + tout * p["output"]) / 1_000_000

    def generate(self, model: str, req: LLMRequest) -> LLMResult:
        if not self.available():
            raise ProviderUnavailable("ANTHROPIC_API_KEY absent")
        import anthropic

        output_config: dict[str, Any] = {}
        if req.effort:
            output_config["effort"] = req.effort
        if req.json_schema:
            output_config["format"] = {"type": "json_schema", "schema": req.json_schema}
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": req.max_tokens,
            "system": [{"type": "text", "text": req.system, "cache_control": {"type": "ephemeral"}}],
            "messages": req.messages,
        }
        if output_config:
            kwargs["output_config"] = output_config
        try:
            if self.refusal_fallback:
                try:
                    resp = self.client.beta.messages.create(
                        **kwargs, betas=[FALLBACK_BETA], fallbacks="default")
                except anthropic.BadRequestError as exc:
                    # Paramètre beta refusé (compte/plateforme) : on le désactive.
                    log.warning("repli serveur indisponible, désactivé: %s", exc.message)
                    self.refusal_fallback = False
                    resp = self.client.messages.create(**kwargs)
            else:
                resp = self.client.messages.create(**kwargs)
        except anthropic.AuthenticationError as exc:
            raise ProviderUnavailable("clé API Anthropic invalide") from exc
        except anthropic.RateLimitError as exc:
            raise ProviderUnavailable("limite de débit Anthropic") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderUnavailable(f"connexion Anthropic impossible: {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"Anthropic HTTP {exc.status_code}: {exc.message}") from exc

        if resp.stop_reason == "refusal":
            cat = getattr(getattr(resp, "stop_details", None), "category", None)
            raise ProviderRefusal(f"refus du modèle (catégorie: {cat})")
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        u = resp.usage
        tokens_in = (getattr(u, "input_tokens", 0) or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) \
            + (getattr(u, "cache_creation_input_tokens", 0) or 0)
        served_model = getattr(resp, "model", model) or model
        return LLMResult(
            text=text,
            provider=self.name,
            model=served_model,
            tokens_in=tokens_in,
            tokens_out=getattr(u, "output_tokens", 0) or 0,
            cost_usd=self._cost(served_model if served_model in self.pricing else model, u),
            truncated=resp.stop_reason == "max_tokens",
            raw_stop_reason=resp.stop_reason,
        )
