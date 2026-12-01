"""File d'approbation : création, décision par le propriétaire, expiration, puis exécution
via l'exécuteur configuré (dry-run par défaut), avec un cycle d'exécution durable.

Cycle d'une demande (colonne `status` = décision, `exec_status` = exécution) :

    pending ──approve──▶ approved/queued ──claim──▶ approved/running ──▶ simulated | executed
       │                       │                         │                 dispatched ──callback──▶ executed | failed
       │                       │                         └──▶ failed | blocked (VM, arrêt d'urgence) ──/retry──▶ running
       ├──reject──▶ rejected   └── (redémarrage) queued ⇒ reprise ; running ⇒ interrupted (jamais rejouée)
       ├──TTL────▶ expired
       └──mission arrêtée / action modifiée──▶ cancelled | invalidated

Invariants :
  - seul un acteur kind='owner' décide ; un agent ne peut jamais approuver (ni sa propre action) ;
  - une décision n'est valable que pour l'action EXACTE présentée : empreinte SHA-256
    (`action_hash`) calculée à la soumission, revérifiée à la décision et avant chaque exécution ;
  - une demande décidée, expirée, annulée ne peut plus être approuvée (réponse tardive ou doublon) ;
  - risques élevés : code de confirmation exigé ;
  - exécution idempotente : la réservation `queued|blocked → running` est atomique ; une
    exécution interrompue n'est jamais rejouée automatiquement ;
  - l'exécuteur dry-run n'exécute rien : une approbation ne peut pas le contourner ;
  - l'état (arrêt d'urgence, disponibilité des VM) est revérifié juste avant l'exécution.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
from datetime import timedelta
from typing import Any, Callable

from sqlalchemy import select

from ..audit import AuditLog
from ..db import Database, approvals, utcnow
from ..events import EventBus
from ..models import ActionProposal, Actor
from .executor import ActionExecutor
from .permissions import PermissionDenied
from .policy import ApprovalGate, GateDecision

log = logging.getLogger("aiorg.approval")

DECISION_FR = {"pending": "en attente", "approved": "approuvée", "rejected": "rejetée", "expired": "expirée",
               "cancelled": "annulée", "invalidated": "invalidée (action modifiée)"}
EXEC_FR = {None: "—", "queued": "en file d'exécution", "running": "en cours d'exécution",
           "simulated": "simulée (dry-run, aucune commande exécutée)", "executed": "exécutée",
           "dispatched": "transmise à l'exécuteur (compte rendu attendu)", "failed": "en échec",
           "blocked": "bloquée (environnement indisponible)", "interrupted": "interrompue (résultat inconnu)"}
EXEC_DONE = {"simulated", "executed", "failed", "interrupted"}
EXEC_RETRYABLE = {"queued", "blocked"}


class ApprovalError(Exception):
    pass


def action_fingerprint(item: dict[str, Any]) -> str:
    """Empreinte de l'action telle que présentée au propriétaire (mission, agent, type, action, risque)."""
    canon = json.dumps({"mission_id": item.get("mission_id"), "agent_id": item.get("agent_id"),
                        "action_type": item.get("action_type"), "action": item.get("action"),
                        "risk": item.get("risk")}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


class ApprovalService:
    def __init__(self, db: Database, gate: ApprovalGate, audit: AuditLog, events: EventBus,
                 executor: ActionExecutor, policy: dict[str, Any]):
        self.db = db
        self.gate = gate
        self.audit = audit
        self.events = events
        self.executor = executor
        self.ttl = timedelta(minutes=int(policy.get("approval_ttl_minutes", 60)))
        # Délai au-delà duquel une décision non exécutée (blocage, redémarrage) n'est plus reprise.
        self.resume_window = timedelta(hours=float(policy.get("approval_resume_hours", 24)))
        self.code_for = set(policy.get("confirmation_code_for", ["high", "critical"]))
        # Actions internes (sans effet hors orchestrateur) exécutées après
        # approbation par un gestionnaire dédié plutôt que par l'exécuteur.
        self.internal_handlers: dict[str, Any] = {}
        # Branchements (container) : contrôle de mission, évaluation de l'environnement, rappel du Manager.
        self.mission_check: Callable[[str], str | None] | None = None
        self.env_check: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self.on_settled: Callable[[str, str], None] | None = None

    def register_internal(self, action_type: str, handler) -> None:
        """handler(approval: dict, approver: Actor) -> dict"""
        self.internal_handlers[action_type] = handler

    @property
    def dry_run(self) -> bool:
        return getattr(self.executor, "name", "") == "dryrun"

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
        row = dict(mission_id=mission_id, agent_id=agent_id, action_type=decision.action_type,
                   action=action.model_dump(), risk=decision.risk, reasons=decision.reasons,
                   status="pending", code=secrets.token_hex(3).upper(),
                   requested_at=now, expires_at=now + self.ttl, exec_attempts=0)
        row["action_hash"] = action_fingerprint(row)
        with self.db.begin() as conn:
            res = conn.execute(approvals.insert().values(**row))
            approval_id = int(res.inserted_primary_key[0])
        self.audit.record(f"agent:{agent_id}", "approval.requested",
                          {"approval_id": approval_id, "mission_id": mission_id, "risk": decision.risk,
                           "action_hash": row["action_hash"]})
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

    def for_mission(self, mission_id: str) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            return [dict(r) for r in conn.execute(select(approvals).where(approvals.c.mission_id == mission_id)
                                                  .order_by(approvals.c.id)).mappings().all()]

    def _settled(self, item: dict[str, Any] | None, reason: str) -> None:
        """Rend la main au Manager pour la mission concernée (réconciliation de son statut)."""
        if item and item.get("mission_id") and self.on_settled:
            try:
                self.on_settled(item["mission_id"], reason)
            except Exception:  # noqa: BLE001 - la décision est enregistrée ; la reprise se fera au redémarrage
                log.exception("réconciliation de la mission %s impossible", item.get("mission_id"))

    def expire_old(self) -> int:
        now = utcnow()
        with self.db.begin() as conn:
            stale = conn.execute(select(approvals.c.id, approvals.c.mission_id)
                                 .where(approvals.c.status == "pending", approvals.c.expires_at < now)).all()
            if not stale:
                return 0
            res = conn.execute(
                approvals.update()
                .where(approvals.c.id.in_([s.id for s in stale]), approvals.c.status == "pending")
                .values(status="expired", decided_at=now, decided_by="system")
            )
        for s in stale:
            self.audit.record("system", "approval.expired", {"approval_id": s.id, "mission_id": s.mission_id})
        for mid in dict.fromkeys(s.mission_id for s in stale if s.mission_id):
            self._settled({"mission_id": mid}, "approbation expirée")
        return res.rowcount or 0

    # -- décision -----------------------------------------------------------------------
    def _refuse_stale(self, item: dict[str, Any]) -> None:
        st = item["status"]
        when = f" le {item['decided_at']:%Y-%m-%d %H:%M} UTC" if item.get("decided_at") else ""
        who = f" par {item['decided_by']}" if item.get("decided_by") and item["decided_by"] != "system" else ""
        if st == "approved":
            raise ApprovalError(f"demande #{item['id']} déjà approuvée{who}{when} : aucune nouvelle exécution "
                                f"(exécution : {EXEC_FR.get(item.get('exec_status'), item.get('exec_status'))})")
        if st == "expired":
            raise ApprovalError(f"demande #{item['id']} expirée{when} : décision tardive refusée, "
                                "une nouvelle approbation est nécessaire")
        raise ApprovalError(f"demande #{item['id']} déjà {DECISION_FR.get(st, st)}{who}{when}")

    def _decide(self, approval_id: int, actor: Actor, status: str, code: str | None,
                presented_hash: str | None = None) -> dict[str, Any]:
        if actor.kind != "owner":
            self.audit.record(actor.label, "approval.forbidden", {"approval_id": approval_id, "decision": status})
            raise PermissionDenied("seul le propriétaire peut décider d'une approbation")
        self.expire_old()
        item = self.get(approval_id)
        if not item:
            raise ApprovalError(f"demande #{approval_id} introuvable")
        if item["status"] != "pending":
            self.audit.record(actor.label, "approval.duplicate_or_late",
                              {"approval_id": approval_id, "current": item["status"], "attempted": status})
            self._refuse_stale(item)
        # mission associée : doit exister et ne pas être arrêtée
        if item.get("mission_id") and self.mission_check:
            problem = self.mission_check(item["mission_id"])
            if problem:
                self._close(item, "cancelled", f"mission {item['mission_id']} : {problem}")
                raise ApprovalError(f"demande #{approval_id} annulée : mission {item['mission_id']} {problem}")
        # l'action doit être exactement celle présentée
        expected = item.get("action_hash") or ""
        if presented_hash and not expected.startswith(presented_hash.lower()):
            self.audit.record(actor.label, "approval.stale_button", {"approval_id": approval_id})
            raise ApprovalError(f"bouton périmé pour la demande #{approval_id} : l'action présentée ne correspond "
                                "plus ; utilisez le message d'approbation le plus récent")
        if expected and action_fingerprint(item) != expected:
            self._close(item, "invalidated", "action modifiée depuis sa présentation")
            raise ApprovalError(f"demande #{approval_id} invalidée : l'action a été modifiée depuis sa "
                                "présentation ; une nouvelle approbation est nécessaire")
        if status == "approved" and item["risk"] in self.code_for:
            if not code or not hmac.compare_digest(code.strip().upper(), item["code"]):
                raise ApprovalError(
                    f"code de confirmation requis pour un risque {item['risk']} : /approve {approval_id} <code>")
        values: dict[str, Any] = dict(status=status, decided_at=utcnow(), decided_by=actor.label)
        if status == "approved":
            values["exec_status"] = "queued"
            if not expected:  # demande antérieure à la v0.4.0 : l'empreinte fige l'action approuvée
                values["action_hash"] = action_fingerprint(item)
        with self.db.begin() as conn:
            res = conn.execute(
                approvals.update()
                .where(approvals.c.id == approval_id, approvals.c.status == "pending")
                .values(**values)
            )
            if not res.rowcount:
                raise ApprovalError("décision concurrente détectée : la demande a déjà été traitée")
        self.audit.record(actor.label, f"approval.{status}",
                          {"approval_id": approval_id, "mission_id": item.get("mission_id"),
                           "action_hash": values.get("action_hash", expected)})
        return self.get(approval_id)  # type: ignore[return-value]

    def _close(self, item: dict[str, Any], status: str, reason: str) -> None:
        with self.db.begin() as conn:
            conn.execute(approvals.update()
                         .where(approvals.c.id == item["id"], approvals.c.status == "pending")
                         .values(status=status, decided_at=utcnow(), decided_by="system",
                                 result={"executed": False, "reason": reason}))
        self.audit.record("system", f"approval.{status}", {"approval_id": item["id"], "reason": reason})
        self._settled(item, reason)

    def approve(self, approval_id: int, actor: Actor, code: str | None = None,
                presented_hash: str | None = None) -> dict[str, Any]:
        item = self._decide(approval_id, actor, "approved", code, presented_hash)
        self._settled(item, "approbation accordée")  # mission : awaiting_approval -> approved
        result = self.execute(approval_id, actor)
        self.events.publish("approval.decided", self.get(approval_id) or item)
        return {**(self.get(approval_id) or item), "result": result}

    def reject(self, approval_id: int, actor: Actor, presented_hash: str | None = None) -> dict[str, Any]:
        item = self._decide(approval_id, actor, "rejected", None, presented_hash)
        with self.db.begin() as conn:
            conn.execute(approvals.update().where(approvals.c.id == approval_id)
                         .values(result={"executed": False, "reason": f"refusée par {actor.label}"}))
        self.audit.record("system", "action.not_executed",
                          {"approval_id": approval_id, "reason": "approbation refusée"})
        item = self.get(approval_id) or item
        self.events.publish("approval.decided", item)
        self._settled(item, "approbation refusée")
        return item

    def cancel_for_mission(self, mission_id: str, reason: str) -> int:
        """Annule les demandes en attente (et les exécutions bloquées) d'une mission arrêtée."""
        n = 0
        for item in self.for_mission(mission_id):
            if item["status"] == "pending":
                with self.db.begin() as conn:
                    conn.execute(approvals.update()
                                 .where(approvals.c.id == item["id"], approvals.c.status == "pending")
                                 .values(status="cancelled", decided_at=utcnow(), decided_by="system",
                                         result={"executed": False, "reason": reason}))
                self.audit.record("system", "approval.cancelled", {"approval_id": item["id"], "reason": reason})
                n += 1
            elif item["status"] == "approved" and item.get("exec_status") in EXEC_RETRYABLE:
                self._finish(item["id"], "failed", {"executed": False, "reason": reason}, "action.not_executed")
                n += 1
        return n

    # -- exécution ------------------------------------------------------------------------
    def _claim(self, approval_id: int) -> bool:
        """Réservation atomique de l'exécution (idempotence : un seul exécutant)."""
        item = self.get(approval_id)
        if not item:
            return False
        with self.db.begin() as conn:
            res = conn.execute(
                approvals.update()
                .where(approvals.c.id == approval_id, approvals.c.status == "approved",
                       approvals.c.exec_status.in_(sorted(EXEC_RETRYABLE)))
                .values(exec_status="running", exec_started_at=utcnow(),
                        exec_attempts=int(item.get("exec_attempts") or 0) + 1)
            )
        return bool(res.rowcount)

    def _finish(self, approval_id: int, exec_status: str, result: dict[str, Any], event: str) -> dict[str, Any]:
        # Un compte rendu asynchrone (callback n8n) a pu arriver pendant l'envoi : on le conserve.
        current = (self.get(approval_id) or {}).get("result") or {}
        if isinstance(current, dict) and "callback" in current:
            result = {**result, "callback": current["callback"]}
        with self.db.begin() as conn:
            conn.execute(approvals.update().where(approvals.c.id == approval_id)
                         .values(result=result, exec_status=exec_status, exec_finished_at=utcnow()))
        self.audit.record("system", event, {"approval_id": approval_id, "exec_status": exec_status,
                                            "result": result})
        return result

    def execute(self, approval_id: int, approver: Actor | None = None) -> dict[str, Any]:
        """Exécute une action approuvée une seule fois ; renvoie le résultat (existant si déjà traitée)."""
        if not self._claim(approval_id):
            item = self.get(approval_id) or {}
            return {**(item.get("result") or {}), "idempotent": True,
                    "reason": (item.get("result") or {}).get("reason")
                    or f"exécution déjà {EXEC_FR.get(item.get('exec_status'), item.get('exec_status'))}"}
        item = self.get(approval_id) or {}
        self.audit.record("system", "action.executing", {"approval_id": approval_id,
                                                         "attempt": item.get("exec_attempts"),
                                                         "executor": getattr(self.executor, "name", "?")})
        self._settled(item, "exécution démarrée")  # mission : approved -> executing
        try:
            if item.get("action_hash") and action_fingerprint(item) != item["action_hash"]:
                result = self._finish(approval_id, "failed",
                                      {"executed": False, "reason": "intégrité : l'action a été modifiée après "
                                                                    "approbation ; non exécutée"}, "action.rejected_integrity")
            elif self.killswitch_active():
                result = self._finish(approval_id, "blocked", {"executed": False, "reason": "arrêt d'urgence actif "
                                      "(/resume puis /retry pour reprendre)"}, "action.blocked")
            else:
                result = self._run(item, approver)
        except Exception as exc:  # noqa: BLE001 - jamais d'état « running » orphelin
            log.exception("exécution de #%s en échec", approval_id)
            result = self._finish(approval_id, "failed", {"executed": False, "reason": f"erreur de reprise: {exc}"},
                                  "action.failed")
        self._settled(item, "exécution terminée")
        return result

    def _run(self, item: dict[str, Any], approver: Actor | None) -> dict[str, Any]:
        aid = item["id"]
        handler = self.internal_handlers.get(item["action_type"])
        env = None
        if not handler and self.env_check:
            env = self.env_check(item)
            if env.get("dependencies") and not env.get("available") and not self.dry_run:
                return self._finish(aid, "blocked", {
                    "executed": False, "environment": env,
                    "reason": "VM du laboratoire indisponible : " + ", ".join(env.get("unavailable", []))
                              + " — action NON exécutée (/lab pour l'état, /retry " + str(aid)
                              + " quand l'environnement est disponible)"}, "action.blocked")
        try:
            result = handler(item, approver) if handler else self.executor.execute(item)
        except Exception as exc:  # noqa: BLE001
            log.exception("exécuteur en échec")
            return self._finish(aid, "failed", {"executed": False, "reason": f"erreur exécuteur: {exc}"},
                                "action.failed")
        result = dict(result or {})
        if env is not None and env.get("dependencies"):
            result["environment"] = env
            result["validated_real"] = bool(env.get("validated_real")) and not self.dry_run
        if self.dry_run and not handler:
            # Garantie : en dry-run rien n'est exécuté, quoi que renvoie l'exécuteur.
            result.update(executed=False, dry_run=True)
            return self._finish(aid, "simulated", result, "action.not_executed")
        if handler and result.get("dry_run"):  # action interne de test contrôlé : simulée par nature
            result["executed"] = False
            return self._finish(aid, "simulated", result, "action.not_executed")
        if result.get("executed"):
            return self._finish(aid, "executed", result, "action.executed")
        if result.get("dispatched"):
            return self._finish(aid, "dispatched", result, "action.dispatched")
        return self._finish(aid, "failed", result, "action.failed")

    def retry(self, approval_id: int, actor: Actor) -> dict[str, Any]:
        """Reprise par le propriétaire d'une exécution bloquée (VM éteinte, arrêt d'urgence)."""
        if actor.kind != "owner":
            self.audit.record(actor.label, "approval.forbidden", {"approval_id": approval_id, "decision": "retry"})
            raise PermissionDenied("seul le propriétaire peut relancer une exécution")
        item = self.get(approval_id)
        if not item:
            raise ApprovalError(f"demande #{approval_id} introuvable")
        if item["status"] != "approved" or item.get("exec_status") not in EXEC_RETRYABLE:
            raise ApprovalError(f"demande #{approval_id} : rien à reprendre ({DECISION_FR.get(item['status'])}, "
                                f"exécution {EXEC_FR.get(item.get('exec_status'), item.get('exec_status'))})")
        if item.get("decided_at") and utcnow() - item["decided_at"] > self.resume_window:
            self._finish(approval_id, "failed", {"executed": False, "reason": "décision trop ancienne : "
                         "nouvelle approbation requise"}, "action.not_executed")
            self._settled(item, "décision périmée")
            raise ApprovalError(f"demande #{approval_id} : décision trop ancienne, relancez la mission")
        self.audit.record(actor.label, "action.retry", {"approval_id": approval_id})
        return self.execute(approval_id, actor)

    def record_result(self, approval_id: int, result: dict[str, Any]) -> None:
        """Callback de l'exécuteur n8n (résultat asynchrone)."""
        item = self.get(approval_id)
        if not item or item["status"] != "approved":
            raise ApprovalError(f"demande #{approval_id} non approuvée : compte rendu refusé")
        merged = dict(item.get("result") or {})
        merged["callback"] = result
        values: dict[str, Any] = {"result": merged}
        if item.get("exec_status") in ("dispatched", "running"):
            ok = not (result.get("ok") is False or str(result.get("status", "")).lower() in ("error", "failed"))
            values.update(exec_status="executed" if ok else "failed", exec_finished_at=utcnow())
        # simulated (dry-run) : le compte rendu est conservé, l'état reste « simulée »
        with self.db.begin() as conn:
            conn.execute(approvals.update().where(approvals.c.id == approval_id).values(**values))
        self.audit.record("n8n", "action.result", {"approval_id": approval_id, "result": result,
                                                   "exec_status": values.get("exec_status", item.get("exec_status"))})
        self.events.publish("action.result", {"approval_id": approval_id, "result": result})
        self._settled(item, "compte rendu de l'exécuteur")

    # -- reprise après redémarrage ----------------------------------------------------------------
    def recover(self) -> dict[str, Any]:
        """Au démarrage : expirations, reprise des décisions non exécutées, exécutions interrompues."""
        summary = {"expired": self.expire_old(), "resumed": [], "interrupted": [], "backfilled": [],
                   "pending": []}
        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute(select(approvals).where(
                approvals.c.status.in_(["approved", "pending"]))).mappings().all()]
        for item in rows:
            aid = item["id"]
            if item["status"] == "pending":
                summary["pending"].append(aid)
                if not item.get("action_hash"):
                    with self.db.begin() as conn:
                        conn.execute(approvals.update().where(approvals.c.id == aid)
                                     .values(action_hash=action_fingerprint(item)))
                continue
            st = item.get("exec_status")
            if st is None:  # décision antérieure à la v0.4.0 : état déduit du résultat enregistré
                r = item.get("result") or {}
                st = ("simulated" if r.get("dry_run") else "executed" if r.get("executed") else
                      "dispatched" if r.get("dispatched") else "failed" if r else "interrupted")
                with self.db.begin() as conn:
                    conn.execute(approvals.update().where(approvals.c.id == aid).values(exec_status=st))
                self.audit.record("system", "approval.backfilled", {"approval_id": aid, "exec_status": st})
                summary["backfilled"].append(aid)
                self._settled(item, "migration de l'état d'exécution")
            elif st == "running":
                self._finish(aid, "interrupted", {"executed": False, "reason": "service interrompu pendant "
                             "l'exécution : résultat inconnu, NON rejouée automatiquement (risque de double "
                             "exécution) — vérifier puis relancer la mission"}, "action.interrupted")
                summary["interrupted"].append(aid)
                self._settled(item, "exécution interrompue")
            elif st == "queued":
                if item.get("decided_at") and utcnow() - item["decided_at"] > self.resume_window:
                    self._finish(aid, "failed", {"executed": False, "reason": "décision trop ancienne au "
                                 "redémarrage : nouvelle approbation requise"}, "action.not_executed")
                    self._settled(item, "décision périmée")
                else:
                    self.audit.record("system", "action.resumed", {"approval_id": aid})
                    self.execute(aid)
                    summary["resumed"].append(aid)
        if any(summary[k] for k in ("resumed", "interrupted", "backfilled", "expired")):
            self.audit.record("system", "approval.recovered", summary)
        return summary
