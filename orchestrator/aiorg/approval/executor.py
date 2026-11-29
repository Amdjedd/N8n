"""Exécuteurs des actions APPROUVÉES.

- DryRunExecutor (défaut) : n'exécute rien, journalise l'intention.
- N8nWebhookExecutor : transmet l'action à un workflow n8n dédié, signée
  par HMAC-SHA256 (secret partagé AIORG_N8N_HMAC_SECRET). Le workflow
  vérifie la signature et l'horodatage avant toute exécution.

L'orchestrateur n'exécute JAMAIS lui-même de commande système.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Protocol

import httpx2 as httpx


class ActionExecutor(Protocol):
    name: str

    def execute(self, approval: dict[str, Any]) -> dict[str, Any]: ...


class DryRunExecutor:
    name = "dryrun"

    def execute(self, approval: dict[str, Any]) -> dict[str, Any]:
        return {
            "executed": False,
            "dry_run": True,
            "reason": "exécuteur dry-run : action approuvée et journalisée, non exécutée "
                      "(AIORG_EXECUTOR=n8n pour l'exécution via workflow)",
        }


def sign_payload(secret: str, payload: str, ts: int) -> str:
    return hmac.new(secret.encode(), f"{ts}.{payload}".encode(), hashlib.sha256).hexdigest()


class N8nWebhookExecutor:
    name = "n8n"

    def __init__(self, url: str, secret: str, timeout_s: float = 30.0, transport: Any = None):
        if not url or not secret or secret.upper().startswith("CHANGE_ME"):
            raise ValueError("AIORG_N8N_EXECUTOR_URL et AIORG_N8N_HMAC_SECRET requis")
        self.url = url
        self.secret = secret
        self.client = httpx.Client(timeout=timeout_s, transport=transport)

    def execute(self, approval: dict[str, Any]) -> dict[str, Any]:
        payload = json.dumps({
            "approval_id": approval["id"],
            "mission_id": approval.get("mission_id"),
            "agent_id": approval.get("agent_id"),
            "action_type": approval.get("action_type"),
            "action": approval.get("action"),
            "risk": approval.get("risk"),
        }, ensure_ascii=False, sort_keys=True, default=str)
        ts = int(time.time())
        body = {"payload": payload, "ts": ts, "signature": sign_payload(self.secret, payload, ts)}
        r = self.client.post(self.url, json=body)
        if r.status_code >= 400:
            return {"executed": False, "dispatched": False, "reason": f"n8n HTTP {r.status_code}",
                    "body": r.text[:300]}
        try:
            data = r.json()
        except ValueError:
            data = {"raw": r.text[:300]}
        # Transmis à n8n : l'exécution effective est rapportée par le callback signé.
        return {"executed": False, "dispatched": True, "dispatched_to": "n8n", "response": data}
