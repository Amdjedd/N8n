"""Fournisseur Ollama (API REST locale : /api/chat, /api/tags, /api/embed).

Aucun téléchargement de modèle n'est jamais déclenché : seuls les modèles
déjà présents (`ollama list`) sont utilisables.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

import httpx2 as httpx

from .base import LLMRequest, LLMResult, ProviderError, ProviderUnavailable

log = logging.getLogger("aiorg.ollama")


def _norm(name: str) -> str:
    return name if ":" in name else f"{name}:latest"


class OllamaProvider:
    name = "ollama"
    paid = False

    def __init__(self, base_url: str, timeout_s: float = 600, num_ctx: int = 8192,
                 keep_alive: str = "10m", models_cache_ttl_s: int = 60,
                 transport: Any = None):
        self.base_url = base_url.rstrip("/")
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        self.cache_ttl = models_cache_ttl_s
        self._models: set[str] = set()
        self._models_ts = 0.0
        self._lock = threading.Lock()
        self.client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_s, connect=5.0),
            transport=transport,
        )

    # -- découverte ---------------------------------------------------------
    def list_models(self, force: bool = False) -> set[str]:
        with self._lock:
            if not force and time.monotonic() - self._models_ts < self.cache_ttl and self._models_ts:
                return set(self._models)
        try:
            r = self.client.get("/api/tags", timeout=5.0)
            r.raise_for_status()
            models = {_norm(m.get("name") or m.get("model", "")) for m in r.json().get("models", [])}
        except Exception as exc:  # noqa: BLE001
            log.debug("ollama /api/tags indisponible: %s", exc)
            models = set()
        with self._lock:
            self._models = models
            self._models_ts = time.monotonic()
        return set(models)

    def available(self) -> bool:
        return bool(self.list_models())

    def has_model(self, model: str) -> bool:
        return _norm(model) in self.list_models()

    # -- génération ---------------------------------------------------------
    def generate(self, model: str, req: LLMRequest) -> LLMResult:
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": req.system}] + req.messages,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {
                # jamais en dessous du réglage global ; plus grand si la requête l'exige
                # (vérificateur : réflexion qwen3 + rapport JSON long)
                "num_ctx": max(self.num_ctx, int(req.num_ctx or 0)),
                "num_predict": req.max_tokens,
                "temperature": req.temperature,
            },
        }
        if req.json_schema:
            body["format"] = req.json_schema  # sorties structurées Ollama
        try:
            r = self.client.post("/api/chat", json=body)
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(f"ollama injoignable: {exc}") from exc
        if r.status_code == 404:
            raise ProviderError(f"modèle ollama absent: {model}")
        if r.status_code >= 400:
            raise ProviderError(f"ollama HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        text = (data.get("message") or {}).get("content", "")
        return LLMResult(
            text=text,
            provider=self.name,
            model=model,
            tokens_in=int(data.get("prompt_eval_count") or 0),
            tokens_out=int(data.get("eval_count") or 0),
            cost_usd=0.0,
            truncated=data.get("done_reason") == "length",
            raw_stop_reason=data.get("done_reason"),
        )

    # -- embeddings ---------------------------------------------------------
    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        try:
            r = self.client.post("/api/embed", json={"model": model, "input": texts}, timeout=120.0)
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(f"ollama injoignable: {exc}") from exc
        if r.status_code >= 400:
            raise ProviderError(f"ollama embed HTTP {r.status_code}: {r.text[:200]}")
        return r.json().get("embeddings", [])
