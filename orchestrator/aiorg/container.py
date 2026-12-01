"""Assemblage des composants (injection de dépendances explicite)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from .approval import ApprovalGate, ApprovalService, DryRunExecutor, N8nWebhookExecutor
from .audit import AuditLog
from .budget import MissionStopped, SpendGuard
from .commands import CommandService
from .communication.bus import MessageBus
from .config import Settings
from .db import Database
from .events import EventBus
from .lab import LabMonitor, LabObserver
from .manager import ConsultationEngine, Manager
from .memory import HashingEmbedder, MemoryStore, OllamaEmbedder
from .models import Actor
from .registry import AgentFactory, AgentRegistry
from .routing import ModelRouter
from .routing.providers import ClaudeProvider, MockProvider, OllamaProvider

log = logging.getLogger("aiorg")


@dataclass
class Container:
    settings: Settings
    db: Database
    audit: AuditLog
    events: EventBus
    registry: AgentRegistry
    factory: AgentFactory
    router: ModelRouter
    memory: MemoryStore
    bus: MessageBus
    approvals: ApprovalService
    consultation: ConsultationEngine
    manager: Manager
    commands: CommandService
    spend_guard: SpendGuard
    models_cfg: dict[str, Any]
    policy_cfg: dict[str, Any]
    limits_cfg: dict[str, Any]
    lab: Any = None
    observer: Any = None

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok" if self.db.ping() else "degraded",
            "database": "postgresql" if self.db.is_postgres else "sqlite",
            "llm_mode": self.settings.llm_mode,
            "executor": self.settings.executor,
            "killswitch": bool(self.db.get_state("killswitch", False)),
            "providers": self.router.status(),
            "agents_enabled": len(self.registry.list(enabled_only=True)),
            "spent_today_usd": round(self.spend_guard.spent_today(), 4),
            "daily_budget_usd": self.settings.daily_budget_usd,
        }


def build_container(settings: Settings | None = None, mock_responder=None,
                    providers: dict[str, Any] | None = None) -> Container:
    settings = settings or Settings.from_env()
    models_cfg = settings.load_yaml("models")
    policy_cfg = settings.load_yaml("policy")
    limits_cfg = settings.load_yaml("limits")

    db = Database(settings.database_url)
    db.init_schema()
    audit = AuditLog(db, settings.data_dir / "logs" / "audit.jsonl")
    events = EventBus()
    spend_guard = SpendGuard(db, settings.daily_budget_usd)

    ollama_cfg = models_cfg.get("providers", {}).get("ollama", {})
    claude_cfg = models_cfg.get("providers", {}).get("claude", {})
    ollama = OllamaProvider(settings.ollama_base_url, timeout_s=ollama_cfg.get("timeout_s", 600),
                            num_ctx=ollama_cfg.get("num_ctx", 8192),
                            keep_alive=ollama_cfg.get("keep_alive", "10m"),
                            models_cache_ttl_s=ollama_cfg.get("models_cache_ttl_s", 60))
    if providers is None:
        providers = {}
        if settings.llm_mode == "mock":
            providers["mock"] = MockProvider(mock_responder)
        else:
            if ollama_cfg.get("enabled", True):
                providers["ollama"] = ollama
            if claude_cfg.get("enabled", True):
                providers["claude"] = ClaudeProvider(
                    models_cfg.get("pricing_usd_per_mtok", {}), timeout_s=claude_cfg.get("timeout_s", 180),
                    max_retries=claude_cfg.get("max_retries", 2),
                    refusal_fallback=claude_cfg.get("refusal_fallback", True))

    def stop_check() -> None:
        if db.get_state("killswitch", False):
            raise MissionStopped("arrêt d'urgence actif")

    router = ModelRouter(models_cfg, providers, db=db, spend_guard=spend_guard,
                         force_provider="mock" if settings.llm_mode == "mock" else None,
                         stop_check=stop_check)

    emb_cfg = models_cfg.get("embeddings", {})
    dim = int(emb_cfg.get("dimensions", 768))
    if settings.llm_mode == "mock" or emb_cfg.get("provider") != "ollama":
        embedder = HashingEmbedder(dim)
    else:
        embedder = OllamaEmbedder(ollama, settings.ollama_embed_model or emb_cfg.get("model", "nomic-embed-text"), dim)
    memory = MemoryStore(db, embedder, audit)

    registry = AgentRegistry(db, audit, events, valid_profiles=set(models_cfg.get("profiles", {})))
    registry.seed_from_dir(settings.agents_dir)
    factory = AgentFactory(registry, router, settings.agents_dir)

    if settings.executor == "n8n":
        executor = N8nWebhookExecutor(settings.n8n_executor_url, settings.n8n_hmac_secret)
    else:
        executor = DryRunExecutor()
    gate = ApprovalGate(policy_cfg)
    approvals = ApprovalService(db, gate, audit, events, executor, policy_cfg)

    def _agent_create(item: dict[str, Any], approver: Actor) -> dict[str, Any]:
        desc = (item["action"].get("params") or {}).get("description") or item["action"].get("description", "")
        spec = factory.create_from_request(desc, approver)
        return {"executed": True, "internal": True, "agent_id": spec.id}

    def _memory_collective(item: dict[str, Any], approver: Actor) -> dict[str, Any]:
        a = item["action"]
        mid = memory.add("collective", (a.get("params") or {}).get("kind", "knowledge"),
                         a.get("description", ""), title=(a.get("params") or {}).get("title", ""),
                         mission_id=item.get("mission_id"), validated=True)
        return {"executed": True, "internal": True, "memory_id": mid}

    approvals.register_internal("agent.create", _agent_create)
    approvals.register_internal("selftest.noop", lambda item, approver: {
        "executed": False, "dry_run": True, "internal": True,
        "reason": "test contrôlé : action interne sans effet, simulée (jamais transmise à l'exécuteur)"})
    approvals.register_internal("memory.write.collective", _memory_collective)

    bus = MessageBus(db)
    consultation = ConsultationEngine(registry, router, memory, bus, limits_cfg)
    manager = Manager(db, registry, router, memory, bus, approvals, consultation, events, audit, limits_cfg)
    commands = CommandService(manager=manager, registry=registry, factory=factory, approvals=approvals,
                              memory=memory, db=db, audit=audit, spend_guard=spend_guard, router=router)
    c = Container(settings=settings, db=db, audit=audit, events=events, registry=registry, factory=factory,
                  router=router, memory=memory, bus=bus, approvals=approvals, consultation=consultation,
                  manager=manager, commands=commands, spend_guard=spend_guard, models_cfg=models_cfg,
                  policy_cfg=policy_cfg, limits_cfg=limits_cfg)
    commands.health = c.health
    # Cycle de vie : la décision rend la main au Manager ; l'environnement du lab est revérifié avant exécution.
    lab_cfg = settings.load_yaml("lab")
    lab = LabMonitor(lab_cfg)
    manager.lab = lab
    c.lab = lab
    # Observations réelles en lecture seule (Wazuh, OPNsense) : données transmises aux missions.
    observer = LabObserver(lab_cfg)
    manager.observer = observer
    c.observer = observer
    approvals.mission_check = manager.mission_problem
    approvals.on_settled = manager.reconcile

    def _env_for(item: dict[str, Any]) -> dict[str, Any]:
        a = item.get("action") or {}
        mission = manager.get_mission(item["mission_id"]) if item.get("mission_id") else None
        texts = [a.get("description", ""), a.get("command") or "", a.get("target") or "",
                 (mission or {}).get("request", "")]
        return lab.assess(*texts, fresh=True)

    approvals.env_check = _env_for
    return c
