"""API REST de l'orchestrateur.

Authentification : Bearer AIORG_API_TOKEN (comparaison à temps constant)
sur toutes les routes sauf /health (lecture seule, sans donnée sensible),
/telegram/webhook (secret Telegram) et /actions/{id}/result (HMAC n8n).
Le port est publié sur 127.0.0.1 uniquement (docker-compose).
"""
from __future__ import annotations

import hmac
import json
import time
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from ..approval.executor import sign_payload
from ..approval.permissions import PermissionDenied
from ..approval.service import ApprovalError
from ..budget import MissionStopped
from ..container import Container
from .. import __version__
from ..models import Actor, AgentSpec
from ..registry.registry import RegistryError


class MissionIn(BaseModel):
    request: str = Field(min_length=3, max_length=20000)
    mode: str | None = Field(default=None, pattern="^(auto|single|consult|debate)$")
    agents: list[str] | None = None
    local_only: bool = False
    wait: bool = False


class CommandIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class AgentCreateIn(BaseModel):
    description: str | None = None
    spec: dict[str, Any] | None = None


class DecisionIn(BaseModel):
    code: str | None = None
    action_hash: str | None = None  # empreinte de l'action présentée (facultative, vérifiée si fournie)


class KillIn(BaseModel):
    active: bool


class NotifyIn(BaseModel):
    text: str = Field(min_length=1, max_length=3500)
    source: str = Field(default="n8n", max_length=40)


class ActionResultIn(BaseModel):
    payload: str
    ts: int
    signature: str


def create_app(c: Container) -> FastAPI:
    app = FastAPI(title="AI Agent Infrastructure — Orchestrateur", version=__version__)
    owner = Actor.owner("api")

    def auth(authorization: str = Header(default="")) -> Actor:
        token = c.settings.api_token
        if c.settings.is_placeholder(token):
            raise HTTPException(503, "AIORG_API_TOKEN non configuré")
        supplied = authorization.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(401, "jeton invalide")
        return owner

    def guard(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (PermissionDenied, PermissionError) as exc:
            raise HTTPException(403, str(exc)) from exc
        except (RegistryError, ApprovalError, ValueError, MissionStopped) as exc:
            raise HTTPException(409, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc

    # -- santé ----------------------------------------------------------------------
    @app.get("/health")
    def health() -> dict[str, Any]:
        h = c.health()
        return {k: h[k] for k in ("status", "database", "llm_mode", "killswitch", "agents_enabled")} | {
            "providers": {k: v["available"] for k, v in h["providers"].items()}}

    @app.get("/status")
    def status(actor: Actor = Depends(auth)) -> dict[str, Any]:
        return {"health": c.health(), "missions": c.manager.list_missions(10),
                "pending_approvals": len(c.approvals.list("pending"))}

    # -- commandes (interface unifiée) ------------------------------------------------
    @app.post("/command")
    def command(body: CommandIn, actor: Actor = Depends(auth)) -> dict[str, Any]:
        r = c.commands.handle(body.text, actor)
        return {"text": r.text, "buttons": r.buttons, "mission_id": r.mission_id}

    # -- agents --------------------------------------------------------------------------
    @app.get("/agents")
    def list_agents(actor: Actor = Depends(auth)) -> list[dict[str, Any]]:
        return [s.model_dump(exclude={"system_prompt"}) for s in c.registry.list()]

    @app.get("/agents/{agent_id}")
    def get_agent(agent_id: str, actor: Actor = Depends(auth)) -> dict[str, Any]:
        s = c.registry.get(agent_id)
        if not s:
            raise HTTPException(404, "agent introuvable")
        return s.model_dump()

    @app.post("/agents")
    def create_agent(body: AgentCreateIn, actor: Actor = Depends(auth)) -> dict[str, Any]:
        if body.spec:
            spec = guard(lambda: c.registry.create(AgentSpec(**body.spec), actor))
        elif body.description:
            spec = guard(c.factory.create_from_request, body.description, actor)
        else:
            raise HTTPException(422, "description ou spec requis")
        return spec.model_dump()

    @app.patch("/agents/{agent_id}")
    def update_agent(agent_id: str, changes: dict[str, Any], actor: Actor = Depends(auth)) -> dict[str, Any]:
        return guard(c.registry.update, agent_id, changes, actor).model_dump()

    @app.post("/agents/{agent_id}/enable")
    def enable_agent(agent_id: str, actor: Actor = Depends(auth)) -> dict[str, Any]:
        return guard(c.registry.set_enabled, agent_id, True, actor).model_dump(exclude={"system_prompt"})

    @app.post("/agents/{agent_id}/disable")
    def disable_agent(agent_id: str, actor: Actor = Depends(auth)) -> dict[str, Any]:
        return guard(c.registry.set_enabled, agent_id, False, actor).model_dump(exclude={"system_prompt"})

    @app.put("/agents/{agent_id}/permissions")
    def set_permissions(agent_id: str, permissions: list[str], actor: Actor = Depends(auth)) -> dict[str, Any]:
        return guard(c.registry.set_permissions, agent_id, permissions, actor).model_dump(exclude={"system_prompt"})

    @app.delete("/agents/{agent_id}")
    def delete_agent(agent_id: str, actor: Actor = Depends(auth)) -> dict[str, str]:
        guard(c.registry.delete, agent_id, actor)
        return {"deleted": agent_id}

    # -- missions --------------------------------------------------------------------------
    @app.post("/missions")
    def create_mission(body: MissionIn, actor: Actor = Depends(auth)) -> dict[str, Any]:
        mode = None if body.mode in (None, "auto") else body.mode
        if body.wait:
            mid = guard(c.manager.create_mission, body.request, actor, mode=mode, agent_ids=body.agents,
                        local_only=body.local_only)
            return c.manager.run_mission(mid)
        mid = guard(c.manager.start_mission, body.request, actor, mode=mode, agent_ids=body.agents,
                    local_only=body.local_only)
        return {"mission_id": mid, "status": "running"}

    @app.get("/missions")
    def list_missions(limit: int = 20, actor: Actor = Depends(auth)) -> list[dict[str, Any]]:
        return c.manager.list_missions(min(limit, 200))

    @app.get("/missions/{mission_id}")
    def get_mission(mission_id: str, actor: Actor = Depends(auth)) -> dict[str, Any]:
        m = c.manager.get_mission(mission_id)
        if not m:
            raise HTTPException(404, "mission introuvable")
        return m

    @app.get("/missions/{mission_id}/messages")
    def mission_messages(mission_id: str, actor: Actor = Depends(auth)) -> list[dict[str, Any]]:
        return c.bus.history(mission_id)

    @app.post("/missions/{mission_id}/stop")
    def stop_mission(mission_id: str, actor: Actor = Depends(auth)) -> dict[str, Any]:
        return {"stopped": c.manager.stop_mission(mission_id, actor)}

    # -- approbations ------------------------------------------------------------------------
    @app.get("/approvals")
    def list_approvals(status: str | None = "pending", actor: Actor = Depends(auth)) -> list[dict[str, Any]]:
        return [{k: v for k, v in a.items() if k != "code"} for a in c.approvals.list(status)]

    @app.post("/approvals/{approval_id}/approve")
    def approve(approval_id: int, body: DecisionIn, actor: Actor = Depends(auth)) -> dict[str, Any]:
        res = guard(c.approvals.approve, approval_id, actor, body.code, presented_hash=body.action_hash)
        return {k: v for k, v in res.items() if k != "code"}

    @app.post("/approvals/{approval_id}/reject")
    def reject(approval_id: int, actor: Actor = Depends(auth)) -> dict[str, Any]:
        res = guard(c.approvals.reject, approval_id, actor)
        return {k: v for k, v in res.items() if k != "code"}

    @app.post("/approvals/{approval_id}/retry")
    def retry(approval_id: int, actor: Actor = Depends(auth)) -> dict[str, Any]:
        result = guard(c.approvals.retry, approval_id, actor)
        item = c.approvals.get(approval_id) or {}
        return {"approval_id": approval_id, "exec_status": item.get("exec_status"), "result": result}

    @app.get("/lab")
    def lab_status(fresh: bool = False, actor: Actor = Depends(auth)) -> dict[str, Any]:
        """État des VM du laboratoire (sonde TCP en lecture seule ; aucune VM n'est démarrée)."""
        return c.lab.status_all(fresh=fresh) if c.lab else {}

    @app.get("/lab/observations/{machine}")
    def lab_observation(machine: str, actor: Actor = Depends(auth)) -> dict[str, Any]:
        """Relevé réel en lecture seule (Wazuh, OPNsense) d'une VM joignable ; aucune modification."""
        if not c.observer or not c.observer.supported(machine):
            raise HTTPException(404, "aucune API configurée pour cette machine")
        state = c.lab.check_one(machine, fresh=True) if c.lab else {"state": "unknown"}
        if state.get("state") != "up":
            return {"machine": machine, "state": state, "observed": False}
        obs = c.observer.observe_one(machine, fresh=True)
        c.audit.record(actor.label, "lab.observation", {
            "machine": machine, "at": obs.get("observed_at"), "sections": sorted(obs.get("sections") or {}),
            "errors": len(obs.get("errors") or [])})
        return {"machine": machine, "state": state, "observed": True, "observation": obs}

    @app.post("/actions/{approval_id}/result")
    def action_result(approval_id: int, body: ActionResultIn) -> dict[str, str]:
        secret = c.settings.n8n_hmac_secret
        if c.settings.is_placeholder(secret):
            raise HTTPException(503, "secret HMAC non configuré")
        if abs(time.time() - body.ts) > 300:
            raise HTTPException(401, "horodatage hors fenêtre")
        expected = sign_payload(secret, body.payload, body.ts)
        if not hmac.compare_digest(expected, body.signature):
            raise HTTPException(401, "signature invalide")
        data = json.loads(body.payload)
        if int(data.get("approval_id", -1)) != approval_id:
            raise HTTPException(400, "identifiant incohérent")
        guard(c.approvals.record_result, approval_id, data.get("result", data))
        return {"status": "recorded"}

    # -- arrêt d'urgence / coûts / audit ---------------------------------------------------------
    @app.post("/killswitch")
    def killswitch(body: KillIn, actor: Actor = Depends(auth)) -> dict[str, Any]:
        r = c.commands.handle("/killswitch" if body.active else "/resume", actor)
        return {"active": body.active, "message": r.text}

    @app.post("/notify")
    def notify(body: NotifyIn, actor: Actor = Depends(auth)) -> dict[str, bool]:
        """Notification au propriétaire (Telegram) — utilisé par les workflows n8n."""
        c.audit.record(actor.label, "owner.notify", {"source": body.source, "chars": len(body.text)})
        c.events.publish("owner.notify", {"text": body.text, "source": body.source})
        return {"queued": True}

    @app.get("/usage")
    def usage_summary(actor: Actor = Depends(auth)) -> dict[str, float]:
        g = c.spend_guard
        return {"today_usd": g.spent_today(), "7d_usd": g.spent_since(7), "30d_usd": g.spent_since(30),
                "daily_budget_usd": g.daily_budget_usd}

    @app.get("/audit/verify")
    def audit_verify(actor: Actor = Depends(auth)) -> dict[str, Any]:
        ok, bad = c.audit.verify()
        return {"intact": ok, "first_invalid_id": bad}

    # -- console de supervision (grand workflow global) -----------------------------------------
    from ..ui.routes import mount_ui

    app.state.topology = mount_ui(app, c, auth)

    # -- webhook Telegram (optionnel) ----------------------------------------------------------------
    @app.post("/telegram/webhook")
    async def telegram_webhook(request: Request,
                               x_telegram_bot_api_secret_token: str = Header(default="")) -> dict[str, bool]:
        secret = c.settings.telegram_webhook_secret
        bot = getattr(app.state, "telegram_bot", None)
        if bot is None or c.settings.is_placeholder(secret):
            raise HTTPException(404, "webhook désactivé")
        if not hmac.compare_digest(x_telegram_bot_api_secret_token.encode(), secret.encode()):
            raise HTTPException(401, "secret invalide")
        update = await request.json()
        import anyio

        await anyio.to_thread.run_sync(bot.handle_update, update)
        return {"ok": True}

    return app
