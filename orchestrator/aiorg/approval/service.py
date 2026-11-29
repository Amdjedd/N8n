"""File d'approbation : création, décision par le propriétaire, expiration,
puis exécution via l'exécuteur configuré (dry-run par défaut).

Invariants :
  - seul un acteur kind='owner' peut approuver ou rejeter ;
  - une demande expirée ou déjà décidée ne peut plus être approuvée ;
  - risques élevés : code de confirmation exigé ;
  - l'état (killswitch, statut) est revérifié juste avant l'exécution.
"""
from __future__ import annotations

import hmac
import logging
import secrets
from datetime import timedelta
from typing import Any

from sqlalchemy import select

from ..audit import AuditLog
from ..db import Database, approvals, utcnow
from ..events import EventBus
from ..models import ActionProposal, Actor
from .executor import ActionExecutor
from .permissions import PermissionDenied
from .policy import ApprovalGate, GateDecision

log = logging.getLogger("aiorg.approval")


class ApprovalError(Exception):
    pass


class ApprovalService:
    def __init__(self, db: Database, gate: ApprovalGate, audit: AuditLog, events: EventBus,
                 executor: ActionExecutor, policy: dict[str, Any]):
        self.db = db
        self.gate = gate
        self.audit = audit
        self.events = events
        self.executor = executor
        self.ttl = timedelta(minutes=int(policy.get("approval_ttl_minutes", 60)))
        self.code_for = set(policy.get("confirmation_code_for", ["high", "critical"]))
        # Actions internes (sans effet hors orchestrateur) exécutées après
        # approbation par un gestionnaire dédié plutôt que par l'exécuteur.
        self.internal_handlers: dict[str, Any] = {}

    def register_internal(self, action_type: str, handler) -> None:
        """handler(approval: dict, approver: Actor) -> dict"""
        self.internal_handlers[action_type] = handler

    # -- killswitch -----------------------------------------------------------------
    def killswitch_active(self) -> bool:
        return bool(self.db.get_state("killswitch", False))

    # -- soumission -----------------------------------------------------------------
    def submit(self, action: ActionProposal, agent_id: str, agent_permissions: list[str],
               mission_id: str | None = None) -> tuple[GateDecision, int | None]:
        decision = self.gate.evaluate(action, agent_permissions, killswitch=self.killswitch_active())
        self.audit.record(f"agent:{agent_id}", "action.evaluated",
                          {"mission_id": mission_id, "action": action.model_dump(), **decision.to_dict()})
        if decision.verdict != "required":
            return decision, None
        now = utcnow()
        with self.db.begin() as conn:
            res = conn.execute(approvals.insert().values(
                mission_id=mission_id, agent_id=agent_id, action_type=decision.action_type,
                action=action.model_dump(), risk=decision.risk, reasons=decision.reasons,
                status="pending", code=secrets.token_hex(3).upper(),
                requested_at=now, expires_at=now + self.ttl,
            ))
            approval_id = int(res.inserted_primary_key[0])
        self.audit.record(f"agent:{agent_id}", "approval.requested",
                          {"approval_id": approval_id, "mission_id": mission_id, "risk": decision.risk})
        self.events.publish("approval.requested", self.get(approval_id))
        return decision, approval_id

    # -- lecture ----------------------------------------------------------------------
    def get(self, approval_id: int) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute(select(approvals).where(approvals.c.id == approval_id)).mappings().first()
        return dict(row) if row else None

    def list(self, status: str | None = "pending", mission_id: str | None = None, limit: int = 50):
        self.expire_old()
        q = select(approvals).order_by(approvals.c.id.desc()).limit(limit)
        if status:
            q = q.where(approvals.c.status == status)
        if mission_id:
            q = q.where(approvals.c.mission_id == mission_id)
        with self.db.connect() as conn:
            return [dict(r) for r in conn.execute(q).mappings().all()]

    def expire_old(self) -> int:
        now = utcnow()
        with self.db.begin() as conn:
            res = conn.execute(
                approvals.update()
                .where(approvals.c.status == "pending", approvals.c.expires_at < now)
                .values(status="expired", decided_at=now, decided_by="system")
            )
        return res.rowcount or 0

    # -- décision -----------------------------------------------------------------------
    def _decide(self, approval_id: int, actor: Actor, status: str, code: str | None) -> dict[str, Any]:
        if actor.kind != "owner":
            self.audit.record(actor.label, "approval.forbidden", {"approval_id": approval_id})
            raise PermissionDenied("seul le propriétaire peut décider d'une approbation")
        self.expire_old()
        item = self.get(approval_id)
        if not item:
            raise ApprovalError(f"demande #{approval_id} introuvable")
        if item["status"] != "pending":
            raise ApprovalError(f"demande #{approval_id} déjà {item['status']}")
        if status == "approved" and item["risk"] in self.code_for:
            if not code or not hmac.compare_digest(code.strip().upper(), item["code"]):
                raise ApprovalError(
                    f"code de confirmation requis pour un risque {item['risk']} : /approve {approval_id} <code>")
        with self.db.begin() as conn:
            res = conn.execute(
                approvals.update()
                .where(approvals.c.id == approval_id, approvals.c.status == "pending")
                .values(status=status, decided_at=utcnow(), decided_by=actor.label)
            )
            if not res.rowcount:
                raise ApprovalError("décision concurrente détectée")
        self.audit.record(actor.label, f"approval.{status}", {"approval_id": approval_id})
        return self.get(approval_id)  # type: ignore[return-value]

    def approve(self, approval_id: int, actor: Actor, code: str | None = None) -> dict[str, Any]:
        item = self._decide(approval_id, actor, "approved", code)
        result = self._execute(item, actor)
        self.events.publish("approval.decided", self.get(approval_id) or item)
        return {**item, "result": result}

    def reject(self, approval_id: int, actor: Actor) -> dict[str, Any]:
        item = self._decide(approval_id, actor, "rejected", None)
        self.events.publish("approval.decided", item)
        return item

    def _execute(self, item: dict[str, Any], approver: Actor) -> dict[str, Any]:
        if self.killswitch_active():
            result = {"executed": False, "reason": "arrêt d'urgence actif"}
        else:
            current = self.get(item["id"])
            if not current or current["status"] != "approved":
                result = {"executed": False, "reason": "statut modifié avant exécution"}
            else:
                try:
                    handler = self.internal_handlers.get(item["action_type"])
                    result = handler(item, approver) if handler else self.executor.execute(item)
                except Exception as exc:  # noqa: BLE001
                    log.exception("exécution échouée")
                    result = {"executed": False, "reason": f"erreur exécuteur: {exc}"}
        # Un compte rendu asynchrone (callback n8n) a pu arriver pendant l'envoi : on le conserve.
        current = (self.get(item["id"]) or {}).get("result") or {}
        if isinstance(current, dict) and "callback" in current:
            result = {**result, "callback": current["callback"]}
        with self.db.begin() as conn:
            conn.execute(approvals.update().where(approvals.c.id == item["id"]).values(result=result))
        event = ("action.executed" if result.get("executed") else
                 "action.dispatched" if result.get("dispatched") else "action.not_executed")
        self.audit.record("system", event, {"approval_id": item["id"], "result": result})
        return result

    def record_result(self, approval_id: int, result: dict[str, Any]) -> None:
        """Callback de l'exécuteur n8n (résultat asynchrone)."""
        item = self.get(approval_id)
        if not item or item["status"] != "approved":
            raise ApprovalError(f"demande #{approval_id} non approuvée : compte rendu refusé")
        merged = dict(item.get("result") or {})
        merged["callback"] = result
        with self.db.begin() as conn:
            conn.execute(approvals.update().where(approvals.c.id == approval_id).values(result=merged))
        self.audit.record("n8n", "action.result", {"approval_id": approval_id, "result": result})
        self.events.publish("action.result", {"approval_id": approval_id, "result": result})
