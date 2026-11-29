"""Limites de mission (tours, messages, appels, tokens, coût, durée) et
plafond de dépenses journalier global.

Chaque appel modèle passe par `MissionBudget.check()` AVANT exécution et
`record()` APRÈS. Le dépassement lève BudgetExceeded : le Manager clôt
alors la mission avec un rapport partiel.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select

from .db import Database, usage


class BudgetExceeded(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class MissionStopped(Exception):
    pass


@dataclass
class MissionLimits:
    max_rounds: int = 3
    max_messages: int = 60
    max_llm_calls: int = 30
    max_tokens: int = 120_000
    max_cost_usd: float = 0.50
    max_seconds: int = 1800
    max_specialists: int = 4
    max_questions_per_agent: int = 2
    max_consult_depth: int = 1
    second_consultation: bool = True

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None) -> "MissionLimits":
        cfg = cfg or {}
        known = {k: v for k, v in cfg.items() if k in cls.__dataclass_fields__}
        return cls(**known)


@dataclass
class MissionBudget:
    limits: MissionLimits
    started: float = field(default_factory=time.monotonic)
    llm_calls: int = 0
    messages: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    rounds: int = 0
    exhausted_reason: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def check(self, kind: str = "llm") -> None:
        with self._lock:
            reason = None
            lim = self.limits
            if self.elapsed() > lim.max_seconds:
                reason = f"durée max atteinte ({lim.max_seconds}s)"
            elif kind == "llm" and self.llm_calls >= lim.max_llm_calls:
                reason = f"appels modèle max atteints ({lim.max_llm_calls})"
            elif kind == "message" and self.messages >= lim.max_messages:
                reason = f"messages max atteints ({lim.max_messages})"
            elif self.tokens >= lim.max_tokens:
                reason = f"tokens max atteints ({lim.max_tokens})"
            elif self.cost_usd >= lim.max_cost_usd:
                reason = f"coût max atteint ({lim.max_cost_usd:.2f} USD)"
            if reason:
                self.exhausted_reason = self.exhausted_reason or reason
                raise BudgetExceeded(reason)

    def can_spend(self, estimated_usd: float) -> bool:
        with self._lock:
            return self.cost_usd + estimated_usd <= self.limits.max_cost_usd

    def record_llm(self, tokens_in: int, tokens_out: int, cost_usd: float) -> None:
        with self._lock:
            self.llm_calls += 1
            self.tokens += int(tokens_in) + int(tokens_out)
            self.cost_usd += float(cost_usd)

    def record_message(self) -> None:
        with self._lock:
            self.messages += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "llm_calls": self.llm_calls,
                "messages": self.messages,
                "tokens": self.tokens,
                "cost_usd": round(self.cost_usd, 6),
                "rounds": self.rounds,
                "elapsed_s": round(self.elapsed(), 1),
                "exhausted_reason": self.exhausted_reason,
            }


class SpendGuard:
    """Plafond de dépenses cloud journalier (UTC), calculé depuis la table usage."""

    def __init__(self, db: Database, daily_budget_usd: float):
        self.db = db
        self.daily_budget_usd = daily_budget_usd

    def spent_today(self) -> float:
        start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        with self.db.connect() as conn:
            total = conn.execute(
                select(func.coalesce(func.sum(usage.c.cost_usd), 0.0)).where(usage.c.ts >= start)
            ).scalar_one()
        return float(total or 0.0)

    def allows(self, estimated_usd: float) -> bool:
        return self.spent_today() + estimated_usd <= self.daily_budget_usd

    def spent_since(self, days: int) -> float:
        start = datetime.now(timezone.utc) - timedelta(days=days)
        with self.db.connect() as conn:
            total = conn.execute(
                select(func.coalesce(func.sum(usage.c.cost_usd), 0.0)).where(usage.c.ts >= start)
            ).scalar_one()
        return float(total or 0.0)
