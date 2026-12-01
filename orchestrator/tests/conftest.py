from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """Chaque test : données dans un répertoire temporaire, aucun secret réel."""
    monkeypatch.setenv("AIORG_HOME", str(ROOT))
    monkeypatch.setenv("AIORG_DATA_DIR", str(tmp_path / "data"))
    # jamais de surcharge locale du poste réel (adresses des VM du lab, modèles…) dans les tests
    monkeypatch.setenv("AIORG_LOCAL_CONFIG_DIR", str(tmp_path / "no-local-config"))
    for var in ("ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN", "AIORG_DATABASE_URL", "WAZUH_API_USER",
                "WAZUH_API_PASSWORD", "OPNSENSE_API_KEY", "OPNSENSE_API_SECRET"):
        monkeypatch.delenv(var, raising=False)
    yield


def make_container(responder=None, providers=None, **overrides):
    from aiorg.config import Settings
    from aiorg.container import build_container

    params = {"database_url": "sqlite://", "llm_mode": "mock", "executor": "dryrun",
              "telegram_bot_token": "", "api_token": "test-token"}
    params.update(overrides)
    if providers is not None:
        params["llm_mode"] = "auto"
    s = Settings.from_env(**params)
    c = build_container(s, mock_responder=responder, providers=providers)
    c.commands.background = False
    return c


@pytest.fixture
def container():
    return make_container()


@pytest.fixture
def owner():
    from aiorg.models import Actor

    return Actor.owner("test")


def pg_url() -> str | None:
    return os.environ.get("AIORG_TEST_DATABASE_URL")
