"""Chargement de la configuration (variables d'environnement + YAML).

Ordre de priorité des fichiers YAML : config/<nom>.yaml puis surcharge
non versionnée config/local/<nom>.yaml (fusion récursive).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def _project_root() -> Path:
    env = os.environ.get("AIORG_HOME")
    if env:
        return Path(env)
    # orchestrator/aiorg/config.py -> racine du dépôt
    return Path(__file__).resolve().parents[2]


def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _split_ids(raw: str) -> list[int]:
    ids: list[int] = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            ids.append(int(part))
    return ids


def _bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "oui"}


@dataclass
class Settings:
    root: Path = field(default_factory=_project_root)
    database_url: str = ""
    api_token: str = ""
    llm_mode: str = "auto"          # auto | mock
    executor: str = "dryrun"        # dryrun | n8n
    log_level: str = "INFO"
    daily_budget_usd: float = 2.0
    ollama_base_url: str = "http://localhost:11434"
    ollama_embed_model: str = "nomic-embed-text"
    anthropic_api_key_present: bool = False
    telegram_bot_token: str = ""
    telegram_allowed_user_ids: list[int] = field(default_factory=list)
    telegram_mode: str = "polling"  # polling | webhook | disabled
    telegram_webhook_url: str = ""
    telegram_webhook_secret: str = ""
    n8n_executor_url: str = ""
    n8n_hmac_secret: str = ""
    host: str = "0.0.0.0"
    port: int = 8800

    @property
    def config_dir(self) -> Path:
        return Path(os.environ.get("AIORG_CONFIG_DIR", self.root / "config"))

    @property
    def agents_dir(self) -> Path:
        return Path(os.environ.get("AIORG_AGENTS_DIR", self.root / "agents"))

    @property
    def data_dir(self) -> Path:
        return Path(os.environ.get("AIORG_DATA_DIR", self.root / "data"))

    def load_yaml(self, name: str) -> dict[str, Any]:
        base_path = self.config_dir / f"{name}.yaml"
        # AIORG_LOCAL_CONFIG_DIR : répertoire des surcharges locales (les tests l'isolent du poste réel)
        local_dir = Path(os.environ.get("AIORG_LOCAL_CONFIG_DIR", self.config_dir / "local"))
        local_path = local_dir / f"{name}.yaml"
        data: dict[str, Any] = {}
        if base_path.exists():
            data = yaml.safe_load(base_path.read_text(encoding="utf-8")) or {}
        if local_path.exists():
            data = deep_merge(data, yaml.safe_load(local_path.read_text(encoding="utf-8")) or {})
        return data

    @classmethod
    def from_env(cls, **overrides: Any) -> "Settings":
        env = os.environ
        s = cls()
        default_db = f"sqlite:///{(s.data_dir / 'aiorg.db').as_posix()}"
        s.database_url = env.get("AIORG_DATABASE_URL", "") or default_db
        s.api_token = env.get("AIORG_API_TOKEN", "")
        s.llm_mode = env.get("AIORG_LLM_MODE", "auto").lower()
        s.executor = env.get("AIORG_EXECUTOR", "dryrun").lower()
        s.log_level = env.get("AIORG_LOG_LEVEL", "INFO").upper()
        try:
            s.daily_budget_usd = float(env.get("AIORG_DAILY_BUDGET_USD", "2.0"))
        except ValueError:
            s.daily_budget_usd = 2.0
        s.ollama_base_url = env.get("OLLAMA_BASE_URL", s.ollama_base_url).rstrip("/")
        s.ollama_embed_model = env.get("OLLAMA_EMBED_MODEL", s.ollama_embed_model)
        s.anthropic_api_key_present = bool(env.get("ANTHROPIC_API_KEY", "").strip())
        s.telegram_bot_token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
        s.telegram_allowed_user_ids = _split_ids(env.get("TELEGRAM_ALLOWED_USER_IDS", ""))
        s.telegram_mode = env.get("TELEGRAM_MODE", "polling").lower()
        s.telegram_webhook_url = env.get("TELEGRAM_WEBHOOK_URL", "").strip()
        s.telegram_webhook_secret = env.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
        s.n8n_executor_url = env.get("AIORG_N8N_EXECUTOR_URL", "").strip()
        s.n8n_hmac_secret = env.get("AIORG_N8N_HMAC_SECRET", "").strip()
        s.host = env.get("AIORG_HOST", s.host)
        try:
            s.port = int(env.get("AIORG_PORT", str(s.port)))
        except ValueError:
            pass
        for k, v in overrides.items():
            setattr(s, k, v)
        return s

    def is_placeholder(self, value: str) -> bool:
        return not value or value.upper().startswith("CHANGE_ME")
