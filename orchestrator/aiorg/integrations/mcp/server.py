"""Serveur MCP minimal (stdio, JSON-RPC 2.0) exposant l'organisation d'agents.

Permet à un client MCP (Claude Code, Claude Desktop) de consulter l'état,
lister les agents et lancer des missions. Il relaie vers l'API REST locale
(AIORG_MCP_API_URL, défaut http://127.0.0.1:8800) avec AIORG_API_TOKEN.

SÉCURITÉ : aucun outil d'approbation, de permission, de suppression ou
d'arrêt d'urgence n'est exposé. Un client IA ne peut ni approuver une
action, ni modifier des permissions : ces décisions restent humaines
(Telegram / API propriétaire).

Configuration côté Claude Code (Windows) :
  claude mcp add aiorg -- docker exec -i aiorg-orchestrator-1 python -m aiorg mcp
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable

import httpx2 as httpx

from ... import __version__

SUPPORTED_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]

TOOLS: list[dict[str, Any]] = [
    {"name": "aiorg_status", "description": "État de l'organisation : santé, missions récentes, approbations en attente.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "aiorg_list_agents", "description": "Liste des agents (id, nom, département, profil modèle, activé).",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "aiorg_start_mission",
     "description": "Lance une mission confiée au Manager. Les actions sensibles produites resteront soumises "
                    "à l'approbation humaine du propriétaire.",
     "inputSchema": {"type": "object", "properties": {
         "request": {"type": "string", "description": "Demande en langage naturel"},
         "mode": {"type": "string", "enum": ["auto", "single", "consult", "debate"]},
         "agents": {"type": "array", "items": {"type": "string"}, "description": "Identifiants d'agents (optionnel)"},
         "local_only": {"type": "boolean", "description": "Interdire les modèles cloud (données sensibles)"}},
         "required": ["request"], "additionalProperties": False}},
    {"name": "aiorg_get_mission", "description": "Statut et rapport d'une mission.",
     "inputSchema": {"type": "object", "properties": {"mission_id": {"type": "string"}},
                     "required": ["mission_id"], "additionalProperties": False}},
    {"name": "aiorg_list_approvals", "description": "Demandes d'approbation en attente (lecture seule).",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
]


class AiorgApi:
    def __init__(self, base_url: str, token: str, transport: Any = None):
        self.client = httpx.Client(base_url=base_url.rstrip("/"), timeout=30.0, transport=transport,
                                   headers={"Authorization": f"Bearer {token}"})

    def get(self, path: str) -> Any:
        r = self.client.get(path)
        r.raise_for_status()
        return r.json()

    def post(self, path: str, body: dict[str, Any]) -> Any:
        r = self.client.post(path, json=body)
        r.raise_for_status()
        return r.json()


class McpServer:
    def __init__(self, api: AiorgApi):
        self.api = api
        self.handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            "aiorg_status": lambda a: self.api.get("/status"),
            "aiorg_list_agents": lambda a: [{k: x[k] for k in ("id", "name", "department", "model_profile", "enabled")}
                                            for x in self.api.get("/agents")],
            "aiorg_start_mission": self._start,
            "aiorg_get_mission": lambda a: self._mission(a["mission_id"]),
            "aiorg_list_approvals": lambda a: self.api.get("/approvals?status=pending"),
        }

    def _start(self, a: dict[str, Any]) -> Any:
        body = {"request": a["request"], "mode": a.get("mode") or "auto", "agents": a.get("agents"),
                "local_only": bool(a.get("local_only", False)), "wait": False}
        return self.api.post("/missions", body)

    def _mission(self, mission_id: str) -> Any:
        m = self.api.get(f"/missions/{mission_id}")
        return {k: m.get(k) for k in ("id", "status", "title", "mode", "report", "error", "usage")}

    # -- JSON-RPC ---------------------------------------------------------------
    def handle(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        mid = msg.get("id")
        if mid is None:  # notification : pas de réponse
            return None
        try:
            if method == "initialize":
                requested = (msg.get("params") or {}).get("protocolVersion")
                version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
                result: Any = {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                               "serverInfo": {"name": "aiorg", "version": __version__},
                               "instructions": "Organisation d'agents IA. Les approbations restent humaines."}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                params = msg.get("params") or {}
                name = params.get("name")
                if name not in self.handlers:
                    return self._error(mid, -32602, f"outil inconnu : {name}")
                try:
                    data = self.handlers[name](params.get("arguments") or {})
                    result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, default=str)}],
                              "isError": False}
                except Exception as exc:  # noqa: BLE001 - erreur d'outil rapportée au client
                    result = {"content": [{"type": "text", "text": f"Erreur : {exc}"}], "isError": True}
            else:
                return self._error(mid, -32601, f"méthode non prise en charge : {method}")
        except Exception as exc:  # noqa: BLE001
            return self._error(mid, -32603, str(exc))
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    @staticmethod
    def _error(mid: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

    def serve(self, stdin=sys.stdin, stdout=sys.stdout) -> None:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                stdout.write(json.dumps(self._error(None, -32700, "JSON invalide")) + "\n")
                stdout.flush()
                continue
            resp = self.handle(msg)
            if resp is not None:
                stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                stdout.flush()


def main() -> int:
    url = os.environ.get("AIORG_MCP_API_URL", "http://127.0.0.1:8800")
    token = os.environ.get("AIORG_API_TOKEN", "")
    if not token:
        sys.stderr.write("AIORG_API_TOKEN manquant\n")
        return 1
    McpServer(AiorgApi(url, token)).serve()
    return 0
