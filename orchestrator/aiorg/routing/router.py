"""Routeur de modèles : profil -> chaîne de candidats -> premier qui répond.

Garde-fous appliqués à CHAQUE appel :
  1. arrêt d'urgence (killswitch) et budget de mission ;
  2. mission local_only => candidats cloud exclus ;
  3. modèle Ollama non installé => ignoré (aucun téléchargement) ;
  4. coût estimé > budget mission ou plafond journalier => cloud ignoré ;
  5. circuit breaker par fournisseur (échecs consécutifs => mise à l'écart).
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from ..budget import BudgetExceeded, MissionBudget, SpendGuard
from ..db import Database, usage, utcnow
from .providers.base import LLMProvider, LLMRequest, LLMResult, ProviderError

log = logging.getLogger("aiorg.router")


class NoModelAvailable(Exception):
    def __init__(self, profile: str, attempts: list[str]):
        super().__init__(f"aucun modèle disponible pour le profil '{profile}': {attempts}")
        self.profile = profile
        self.attempts = attempts


@dataclass
class _Circuit:
    failures: int = 0
    open_until: float = 0.0


class ModelRouter:
    def __init__(self, cfg: dict[str, Any], providers: dict[str, LLMProvider],
                 db: Database | None = None, spend_guard: SpendGuard | None = None,
                 force_provider: str | None = None,
                 stop_check: Callable[[], None] | None = None):
        self.cfg = cfg or {}
        self.providers = providers
        self.db = db
        self.spend_guard = spend_guard
        self.force_provider = force_provider  # "mock" en mode démo/test
        self.stop_check = stop_check
        cb = self.cfg.get("circuit_breaker", {})
        self.failure_threshold = int(cb.get("failure_threshold", 2))
        self.cooldown_s = float(cb.get("cooldown_s", 120))
        self._circuits: dict[str, _Circuit] = {}
        self._lock = threading.Lock()

    # -- configuration --------------------------------------------------------
    def profile(self, name: str) -> dict[str, Any]:
        profiles = self.cfg.get("profiles", {})
        return profiles.get(name) or profiles.get("analysis") or {"chain": [], "max_tokens": 4096}

    def resolve_profile(self, base: str, complexity: str, allow_escalation: bool) -> str:
        if complexity == "high" and allow_escalation:
            return self.cfg.get("escalation", {}).get("high_complexity_profile", base)
        return base

    def candidates(self, profile_name: str, local_only: bool = False) -> list[tuple[str, str]]:
        if self.force_provider:
            return [(self.force_provider, f"{self.force_provider}-model")]
        out: list[tuple[str, str]] = []
        for entry in self.profile(profile_name).get("chain", []):
            prov, _, model = str(entry).partition("/")
            if not model:
                continue
            p = self.providers.get(prov)
            if p is None:
                continue
            if local_only and getattr(p, "paid", False):
                continue
            out.append((prov, model))
        return out

    # -- circuit breaker ------------------------------------------------------
    def _circuit_open(self, prov: str) -> bool:
        with self._lock:
            c = self._circuits.get(prov)
            return bool(c and c.open_until > time.monotonic())

    def _record_failure(self, prov: str) -> None:
        with self._lock:
            c = self._circuits.setdefault(prov, _Circuit())
            c.failures += 1
            if c.failures >= self.failure_threshold:
                c.open_until = time.monotonic() + self.cooldown_s
                c.failures = 0
                log.warning("circuit ouvert pour %s (%ss)", prov, self.cooldown_s)

    def _record_success(self, prov: str) -> None:
        with self._lock:
            self._circuits[prov] = _Circuit()

    def status(self) -> dict[str, Any]:
        out = {}
        for name, p in self.providers.items():
            try:
                avail = p.available()
            except Exception:  # noqa: BLE001
                avail = False
            out[name] = {"available": avail, "circuit_open": self._circuit_open(name)}
        return out

    # -- génération -----------------------------------------------------------
    def generate(self, req: LLMRequest, profile_name: str, budget: MissionBudget | None = None,
                 local_only: bool = False, mission_id: str | None = None,
                 agent_id: str | None = None, prefer_not: set[str] | None = None) -> LLMResult:
        """prefer_not : modèles (« fournisseur/modèle ») à placer en fin de chaîne quand un
        autre candidat existe — diversité de modèle du vérificateur indépendant."""
        if self.stop_check:
            self.stop_check()
        if budget:
            budget.check("llm")
        prof = self.profile(profile_name)
        req.max_tokens = min(req.max_tokens or prof.get("max_tokens", 4096), prof.get("max_tokens", 8000))
        if prof.get("effort") and not req.effort:
            req.effort = prof["effort"]
        attempts: list[str] = []
        cands = self.candidates(profile_name, local_only)
        if prefer_not:
            cands = ([c for c in cands if f"{c[0]}/{c[1]}" not in prefer_not]
                     + [c for c in cands if f"{c[0]}/{c[1]}" in prefer_not])
        for prov_name, model in cands:
            p = self.providers[prov_name]
            label = f"{prov_name}/{model}"
            if self._circuit_open(prov_name):
                attempts.append(f"{label}: circuit ouvert")
                continue
            try:
                if not p.available():
                    attempts.append(f"{label}: fournisseur indisponible")
                    continue
                if not p.has_model(model):
                    attempts.append(f"{label}: modèle non installé")
                    continue
            except Exception as exc:  # noqa: BLE001
                attempts.append(f"{label}: {exc}")
                continue
            if getattr(p, "paid", False):
                est = p.estimate_cost(model, req.prompt_chars(), req.max_tokens)  # type: ignore[attr-defined]
                if budget and not budget.can_spend(est):
                    attempts.append(f"{label}: budget mission insuffisant")
                    continue
                if self.spend_guard and not self.spend_guard.allows(est):
                    attempts.append(f"{label}: plafond journalier atteint")
                    continue
            try:
                result = p.generate(model, req)
            except ProviderError as exc:
                self._record_failure(prov_name)
                attempts.append(f"{label}: {exc}")
                log.info("échec %s : %s", label, exc)
                continue
            except Exception as exc:  # noqa: BLE001 - robustesse
                self._record_failure(prov_name)
                attempts.append(f"{label}: erreur inattendue {type(exc).__name__}")
                log.exception("erreur inattendue %s", label)
                continue
            self._record_success(prov_name)
            if budget:
                budget.record_llm(result.tokens_in, result.tokens_out, result.cost_usd)
            self._record_usage(result, mission_id, agent_id)
            return result
        raise NoModelAvailable(profile_name, attempts)

    def _record_usage(self, r: LLMResult, mission_id: str | None, agent_id: str | None) -> None:
        if not self.db:
            return
        try:
            with self.db.begin() as conn:
                conn.execute(usage.insert().values(
                    ts=utcnow(), mission_id=mission_id, agent_id=agent_id, provider=r.provider,
                    model=r.model, tokens_in=r.tokens_in, tokens_out=r.tokens_out, cost_usd=r.cost_usd,
                ))
        except Exception:  # noqa: BLE001
            log.exception("enregistrement usage impossible")


__all__ = ["ModelRouter", "NoModelAvailable", "BudgetExceeded"]
