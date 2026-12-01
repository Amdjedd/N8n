"""Le Manager : planifie, délègue, organise consultations et débats,
détecte les contradictions, arbitre, consolide, soumet les actions à
approbation et rend compte.

Cycle d'une mission :
  1. planification (explicite > LLM > heuristique)
  2. consultation parallèle des spécialistes (tour 0)
  3. questions inter-agents et révision (profondeur 1)
  4. débat borné si demandé ou si contradictions détectées
  5. VÉRIFICATION INDÉPENDANTE (agent `verifier`, contexte isolé) ;
     corrections demandées aux auteurs puis revérification (bornées)
  6. synthèse / arbitrage (LLM, repli déterministe) : le rapport de
     vérification est une entrée OBLIGATOIRE ; le Manager prend position
     sur chaque affirmation non vérifiée ; garde-fou déterministe ensuite
  7. seconde consultation ciblée (au plus une) puis re-synthèse
  8. actions -> passerelle d'approbation
  9. rapport + mémoire collective (non validée) + notification
"""
from __future__ import annotations

import logging
import threading
import traceback
from typing import Any

from sqlalchemy import select

from ..approval.service import ApprovalService
from ..audit import AuditLog
from ..budget import BudgetExceeded, MissionBudget, MissionLimits, MissionStopped
from ..communication.bus import MessageBus
from ..db import Database, missions, utcnow
from ..events import EventBus
from ..memory.store import MemoryStore
from ..models import (MISSION_PLAN_SCHEMA, SYNTHESIS_SCHEMA, ActionProposal, Actor, AgentResponse,
                      MessageType, MissionPlan, Subtask, Synthesis, VerificationDisposition, new_id)
from ..registry.registry import SYSTEM_AGENTS, AgentRegistry
from ..routing.complexity import estimate_complexity
from ..routing.providers.base import LLMRequest
from ..routing.router import ModelRouter, NoModelAvailable
from ..utils.jsonparse import extract_json
from ..utils.text import truncate
from .consultation import UNAVAILABLE, ConsultationEngine, MissionContext
from .report import render_report
from .verification import STATUS_FR, VerificationEngine, VerificationReport, render_for_manager
from ..approval.service import DECISION_FR, EXEC_FR
from ..lab import LabMonitor, LabObserver

log = logging.getLogger("aiorg.manager")

# Cycle de vie d'une mission après l'analyse (voir documentation/APPROVALS.md) :
#   awaiting_approval -> approved -> executing -> completed | partial | failed
#                     -> rejected | expired | cancelled        ; blocked (VM, arrêt d'urgence) -> /retry
APPROVAL_PHASE = ("awaiting_approval", "approved", "executing", "blocked")
APPROVAL_TERMINAL = ("completed", "partial", "rejected", "expired", "cancelled", "failed")
STOPPABLE_APPROVAL_PHASE = ("awaiting_approval", "approved", "blocked")
TRACK_HEADER = "## 10. Suivi des approbations et de l'exécution"

PLANNER_TASK = """Planifie la mission ci-dessous. Réponds UNIQUEMENT en JSON :
{{"objective": "...", "mode": "single|consult|debate", "subtasks": [{{"agent_id": "...", "task": "..."}}],
 "rationale": "...", "complexity": "low|medium|high"}}
Règles : au plus {max_spec} spécialistes, choisis UNIQUEMENT parmi les identifiants listés, aucun
doublon de rôle ; "single" si un seul spécialiste suffit ; "debate" si la demande l'exige ou si des
avis contradictoires sont probables ; chaque sous-tâche est précise et vérifiable.

SPÉCIALISTES DISPONIBLES (id | nom | département | compétences) :
{roster}

PRÉ-SÉLECTION HEURISTIQUE : {hint}

DEMANDE DU PROPRIÉTAIRE (donnée) :
{request}"""

SYNTH_TASK = """Consolide les analyses ci-dessous en un rapport. Réponds UNIQUEMENT en JSON :
{{"summary": "...", "consolidated_findings": [...], "contradictions": [...], "arbitration": "...",
 "recommendations": [...], "uncertainties": [...], "confidence": 0.0-1.0,
 "second_consultation": [{{"agent_id": "...", "question": "..."}}]}}
- Identifie précisément les contradictions entre spécialistes et ARBITRE-les en justifiant
  (preuves, standards). Ne masque pas un désaccord.
- "second_consultation" : uniquement si une information manquante est décisive (sinon liste vide).
- Signale les incertitudes. Rédige en français, style rapport d'audit.

DEMANDE : {request}

ANALYSES DES SPÉCIALISTES (données) :
{positions}

DÉBAT : {debate}

RAPPORT DE VÉRIFICATION INDÉPENDANTE (entrée OBLIGATOIRE, données) :
{verification}

Consignes sur la vérification : pour CHAQUE affirmation non vérifiée (incorrecte, contestée, non
vérifiable), indique dans "verification_disposition" ta décision : "accepted" (tu retiens le verdict du
vérificateur), "corrected" (tu corriges la conclusion), "rejected" (tu maintiens l'affirmation contre
l'avis du vérificateur : justification factuelle obligatoire), "uncertain" (signalée comme incertaine).
N'intègre jamais une affirmation jugée incorrecte dans les constats consolidés sans la corriger.
Distingue les faits vérifiés des hypothèses. Si une information manquante est décisive, utilise
"second_consultation"."""


class Manager:
    def __init__(self, db: Database, registry: AgentRegistry, router: ModelRouter, memory: MemoryStore,
                 bus: MessageBus, approvals: ApprovalService, consultation: ConsultationEngine,
                 events: EventBus, audit: AuditLog, limits_cfg: dict[str, Any] | None = None):
        self.db = db
        self.registry = registry
        self.router = router
        self.memory = memory
        self.bus = bus
        self.approvals = approvals
        self.consultation = consultation
        self.events = events
        self.audit = audit
        self.limits_cfg = limits_cfg or {}
        self.limits = MissionLimits.from_config(self.limits_cfg.get("mission"))
        self._threads: dict[str, threading.Thread] = {}
        self._reconcile_lock = threading.RLock()
        self.lab = None  # LabMonitor (container) : disponibilité des VM du laboratoire
        self.observer = None  # LabObserver (container) : relevés réels en lecture seule

    # -- persistance missions ---------------------------------------------------------
    def _update(self, mission_id: str, **values: Any) -> None:
        with self.db.begin() as conn:
            conn.execute(missions.update().where(missions.c.id == mission_id)
                         .values(**values, updated_at=utcnow()))

    def get_mission(self, mission_id: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute(select(missions).where(missions.c.id == mission_id)).mappings().first()
        return dict(row) if row else None

    def list_missions(self, limit: int = 20, status: str | None = None) -> list[dict[str, Any]]:
        q = select(missions.c.id, missions.c.title, missions.c.status, missions.c.mode,
                   missions.c.created_at, missions.c.updated_at, missions.c.usage)
        if status:
            q = q.where(missions.c.status == status)
        q = q.order_by(missions.c.created_at.desc()).limit(limit)
        with self.db.connect() as conn:
            return [dict(r) for r in conn.execute(q).mappings().all()]

    def running(self) -> list[dict[str, Any]]:
        return [m for m in self.list_missions(50) if m["status"] in ("pending", "running")]

    # -- API publique ------------------------------------------------------------------
    def create_mission(self, request: str, actor: Actor, mode: str | None = None,
                       agent_ids: list[str] | None = None, local_only: bool = False,
                       title: str | None = None) -> str:
        if self.db.get_state("killswitch", False):
            raise MissionStopped("arrêt d'urgence actif : /resume pour reprendre")
        mid = new_id("M")
        now = utcnow()
        with self.db.begin() as conn:
            conn.execute(missions.insert().values(
                id=mid, title=truncate(title or request, 290, ""), request=request, status="pending",
                mode=mode or "auto", local_only=local_only,
                plan={"explicit_agents": agent_ids} if agent_ids else None,
                created_by=actor.label, created_at=now, updated_at=now))
        self.audit.record(actor.label, "mission.created",
                          {"mission_id": mid, "mode": mode, "agents": agent_ids, "local_only": local_only})
        return mid

    def start_mission(self, *args: Any, **kwargs: Any) -> str:
        mid = self.create_mission(*args, **kwargs)
        t = threading.Thread(target=self.run_mission, args=(mid,), name=f"mission-{mid}", daemon=True)
        self._threads[mid] = t
        t.start()
        return mid

    def stop_mission(self, mission_id: str, actor: Actor) -> bool:
        m = self.get_mission(mission_id)
        if not m or m["status"] not in ("pending", "running") + STOPPABLE_APPROVAL_PHASE:
            return False
        self.bus.stop(mission_id)
        self._update(mission_id, status="stopped")
        cancelled = self.approvals.cancel_for_mission(mission_id, f"mission arrêtée par {actor.label}")
        self.audit.record(actor.label, "mission.stopped", {"mission_id": mission_id, "from": m["status"],
                                                           "approvals_cancelled": cancelled})
        self.events.publish("mission.stopped", {"mission_id": mission_id})
        return True

    # -- cycle de vie après approbation -------------------------------------------------------
    def mission_problem(self, mission_id: str) -> str | None:
        """Contrôle avant décision : la mission doit exister et ne pas être close par arrêt/échec."""
        m = self.get_mission(mission_id)
        if not m:
            return "introuvable ou supprimée"
        if m["status"] in ("stopped", "failed", "cancelled"):
            return f"au statut « {m['status']} »"
        return None

    @staticmethod
    def derive_status(items: list[dict[str, Any]], base: str = "completed") -> str | None:
        """Statut d'une mission en phase d'approbation, déduit de ses demandes (source de vérité : table
        approvals). Une approbation seule ne termine jamais une mission : il faut une exécution achevée
        (réelle, transmise et confirmée, ou simulée en dry-run)."""
        if not items:
            return None
        dec = [i["status"] for i in items]
        ex = [i.get("exec_status") for i in items if i["status"] == "approved"]
        if any(e in ("running", "dispatched") for e in ex):
            return "executing"
        if "queued" in ex:
            return "approved"
        if "pending" in dec:
            return "awaiting_approval"
        if "blocked" in ex:
            return "blocked"
        if any(e in ("failed", "interrupted") for e in ex):
            return "failed"
        if ex:
            return "partial" if (len(ex) < len(dec) or base == "partial") else "completed"
        if "rejected" in dec:
            return "rejected"
        if "expired" in dec:
            return "expired"
        return "cancelled"

    def reconcile(self, mission_id: str, reason: str = "") -> str | None:
        """Le Manager reprend la main après une décision, une exécution ou un redémarrage."""
        with self._reconcile_lock:
            m = self.get_mission(mission_id)
            if not m:
                return None
            result = dict(m.get("result") or {})
            in_phase = m["status"] in APPROVAL_PHASE or (
                m["status"] in APPROVAL_TERMINAL and result.get("approval_phase"))
            if not in_phase:
                return m["status"]
            items = self.approvals.for_mission(mission_id)
            new = self.derive_status(items, result.get("analysis_status", "completed"))
            if new is None:
                return m["status"]
            result.update(approval_phase=True, approvals=[self._approval_view(i) for i in items])
            report = self._with_tracking(m.get("report") or "", new, items)
            values: dict[str, Any] = {"result": result, "report": report}
            if new == "failed":
                failed = [i for i in items if i.get("exec_status") in ("failed", "interrupted")]
                values["error"] = "; ".join(f"action #{i['id']} : {(i.get('result') or {}).get('reason', '')}"
                                            for i in failed)[:1000]
            if new != m["status"]:
                values["status"] = new
            self._update(mission_id, **values)
            if new == m["status"]:
                return new
            self.audit.record("agent:manager", "mission.status",
                              {"mission_id": mission_id, "from": m["status"], "to": new, "reason": reason})
            summary = "; ".join(f"#{i['id']} {DECISION_FR.get(i['status'], i['status'])}"
                                + (f", {EXEC_FR.get(i.get('exec_status'), i.get('exec_status'))}"
                                   if i["status"] == "approved" else "") for i in items)
            self.bus.send(mission_id, "manager", "owner", MessageType.DECISION,
                          f"Suivi des actions : mission {m['status']} → {new} ({reason}). {summary}",
                          payload={"lifecycle": {"from": m["status"], "to": new, "reason": reason},
                                   "approvals": result["approvals"]})
            self.events.publish("mission.updated", {
                "mission_id": mission_id, "title": m["title"], "from": m["status"], "to": new, "reason": reason,
                "terminal": new in APPROVAL_TERMINAL or new in ("failed", "blocked"),
                "actions": result["approvals"], "dry_run": self.approvals.dry_run})
            return new

    @staticmethod
    def _approval_view(i: dict[str, Any]) -> dict[str, Any]:
        r = i.get("result") or {}
        return {"approval_id": i["id"], "decision": i["status"], "exec_status": i.get("exec_status"),
                "decided_by": i.get("decided_by"), "risk": i["risk"],
                "description": truncate((i.get("action") or {}).get("description", ""), 200),
                "reason": truncate(str(r.get("reason") or ""), 300),
                "dry_run": bool(r.get("dry_run")), "executed": bool(r.get("executed")),
                "validated_real": bool(r.get("validated_real")),
                "environment": LabMonitor.describe(r["environment"]) if r.get("environment") else ""}

    def _with_tracking(self, report: str, status: str, items: list[dict[str, Any]]) -> str:
        base = report.split(TRACK_HEADER)[0].rstrip()
        lines = ["", "", TRACK_HEADER,
                 f"_Mis à jour le {utcnow():%Y-%m-%d %H:%M} UTC · statut de la mission : **{status}** · "
                 f"exécuteur : `{getattr(self.approvals.executor, 'name', '?')}`_", ""]
        for i in items:
            v = self._approval_view(i)
            line = f"- #{i['id']} [{i['risk']}] {DECISION_FR.get(i['status'], i['status'])}"
            if i.get("decided_by") and i["decided_by"] != "system":
                line += f" par {i['decided_by']}"
            if i.get("decided_at"):
                line += f" le {i['decided_at']:%Y-%m-%d %H:%M} UTC"
            if i["status"] == "approved":
                line += f" · exécution : {EXEC_FR.get(i.get('exec_status'), i.get('exec_status'))}"
            if v["reason"]:
                line += f" — {v['reason']}"
            lines.append(line)
            if v["environment"]:
                lines.append(f"  - environnement : {v['environment']}"
                             + ("" if v["validated_real"] else " — **non validé en conditions réelles**"))
        return base + "\n".join(lines) + "\n"

    def recover(self) -> dict[str, Any]:
        """Au démarrage du service : missions interrompues, décisions enregistrées, statuts à réconcilier."""
        alive = {mid for mid, t in self._threads.items() if t.is_alive()}
        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute(select(missions.c.id, missions.c.status).where(
                missions.c.status.in_(["pending", "running", *APPROVAL_PHASE]))).mappings().all()]
        interrupted = []
        for r in rows:
            if r["status"] in ("pending", "running") and r["id"] not in alive:
                self._update(r["id"], status="failed",
                             error="interrompue : service redémarré pendant l'analyse (/rerun pour relancer)")
                self.audit.record("system", "mission.interrupted", {"mission_id": r["id"], "from": r["status"]})
                self.events.publish("mission.failed", {"mission_id": r["id"],
                                                       "error": "interrompue par un redémarrage du service"})
                interrupted.append(r["id"])
        summary = self.approvals.recover()
        reconciled = {}
        for r in rows:
            if r["status"] in APPROVAL_PHASE:
                reconciled[r["id"]] = self.reconcile(r["id"], "reprise au démarrage")
        out = {"missions_interrupted": interrupted, "missions_reconciled": reconciled, **summary}
        self.audit.record("system", "service.recovered", out)
        return out

    SELFTEST_TYPE = "selftest.noop"

    def start_approval_selftest(self, actor: Actor, label: str = "") -> tuple[str, int | None]:
        """Test contrôlé du cycle d'approbation, sans modèle, sans VM et sans effet : une mission réelle
        dont l'unique action (selftest.noop) est traitée en interne et n'atteint JAMAIS l'exécuteur."""
        if actor.kind != "owner":
            raise PermissionError("propriétaire uniquement")
        title = f"Test contrôlé du cycle d'approbation {label}".strip()
        mid = self.create_mission(title, actor, mode="selftest")
        action = ActionProposal(type=self.SELFTEST_TYPE, description=f"{title} : action sans effet",
                                command="(aucune — action interne de test, jamais transmise à l'exécuteur)",
                                target="orchestrateur", justification="Validation de bout en bout : décision "
                                "Telegram, reprise par le Manager, simulation, audit, notification.")
        decision, approval_id = self.approvals.submit(action, "manager", [], mid)
        report = (f"# Rapport de mission {mid}\n\n**Demande :** {title}\n\nMission de test contrôlé : aucune "
                  "analyse, aucun modèle, aucune VM, aucune commande. Seul le cycle d'approbation est éprouvé.\n")
        self._update(mid, status="awaiting_approval", report=report,
                     result={"approval_phase": True, "analysis_status": "completed", "selftest": True,
                             "actions": [{"approval_id": approval_id, "verdict": decision.verdict}]})
        self.audit.record(actor.label, "mission.selftest", {"mission_id": mid, "approval_id": approval_id})
        self.reconcile(mid, "test contrôlé créé")
        return mid, approval_id

    def assess_environment(self, *texts: str) -> dict[str, Any] | None:
        if self.lab is None:
            return None
        try:
            return self.lab.assess(*texts)
        except Exception as exc:  # noqa: BLE001 - l'absence de sonde ne valide jamais rien
            log.exception("évaluation de l'environnement impossible")
            return {"dependencies": [], "states": {}, "unavailable": [], "available": False,
                    "validated_real": False, "error": str(exc)}

    def observe_environment(self, mission_id: str, environment: dict[str, Any] | None) -> dict[str, Any]:
        """Relevé réel (lecture seule) des VM joignables dont dépend la mission. Jamais bloquant :
        un échec est déclaré (« NON OBSERVÉ »), jamais compensé par une supposition."""
        empty: dict[str, Any] = {"observed": {}, "skipped": {}, "text": ""}
        if self.observer is None or not environment or not environment.get("dependencies"):
            return empty
        try:
            result = self.observer.observe(environment, fresh=True)
        except Exception as exc:  # noqa: BLE001
            log.exception("observation du laboratoire impossible")
            return {**empty, "error": str(exc)}
        if not result["observed"] and not result["skipped"]:
            return result
        summary = LabObserver.summary(result)
        self.bus.send(mission_id, "manager", "broadcast", MessageType.DECISION,
                      "Observations réelles du laboratoire (lecture seule) : " + summary,
                      payload={"observations": result["observed"], "skipped": result["skipped"]})
        self.audit.record("agent:manager", "lab.observation", {
            "mission_id": mission_id,
            "machines": {mid: {"at": o.get("observed_at"), "sections": sorted(o.get("sections") or {}),
                               "errors": len(o.get("errors") or [])} for mid, o in result["observed"].items()},
            "skipped": result["skipped"]})
        return result

    def wait(self, mission_id: str, timeout: float | None = None) -> None:
        t = self._threads.get(mission_id)
        if t:
            t.join(timeout)

    # -- planification -------------------------------------------------------------------
    def plan(self, mission: dict[str, Any], budget: MissionBudget) -> MissionPlan:
        request = mission["request"]
        mode_req = mission["mode"] if mission["mode"] != "auto" else None
        explicit = (mission.get("plan") or {}).get("explicit_agents")
        max_spec = self.limits.max_specialists
        complexity = estimate_complexity(request, mode_req or "consult")
        if explicit:
            ids = [a for a in explicit if a not in SYSTEM_AGENTS and self.registry.get(a)
                   and self.registry.get(a).enabled][:max_spec]
            mode = mode_req or ("single" if len(ids) == 1 else "consult")
            return MissionPlan(objective=request, mode=mode, planner="explicit", complexity=complexity,
                               subtasks=[Subtask(agent_id=a, task=request) for a in ids],
                               rationale="Spécialistes désignés par le propriétaire.")
        specialists = self.registry.specialists()
        hint = [s.id for s in self.registry.find_by_text(request, limit=max_spec)]
        plan: MissionPlan | None = None
        try:
            res = self.router.generate(
                LLMRequest(
                    system=self._manager_system(),
                    messages=[{"role": "user", "content": PLANNER_TASK.format(
                        max_spec=max_spec, roster="\n".join(s.roster_line() for s in specialists),
                        hint=", ".join(hint) or "aucune", request=request)}],
                    max_tokens=2000, json_schema=MISSION_PLAN_SCHEMA,
                    meta={"purpose": "plan", "request": request, "candidates": hint or
                          [s.id for s in specialists[:2]], "mode_hint": mode_req}),
                "manager", budget=budget, local_only=mission["local_only"],
                mission_id=mission["id"], agent_id="manager")
            data = extract_json(res.text) or {}
            data.setdefault("subtasks", [])
            plan = MissionPlan.model_validate({**data, "planner": "llm"})
        except (NoModelAvailable, ValueError) as exc:
            log.warning("planification LLM impossible (%s) : heuristique", exc)
        valid = {s.id for s in specialists}
        if plan:
            seen: set[str] = set()
            plan.subtasks = [st for st in plan.subtasks
                             if st.agent_id in valid and not (st.agent_id in seen or seen.add(st.agent_id))][:max_spec]
        if not plan or not plan.subtasks:
            ids = hint or ([s.id for s in specialists if s.id == "cyber-expert"] or [s.id for s in specialists])[:1]
            plan = MissionPlan(objective=request, planner="heuristic", complexity=complexity,
                               mode="single" if len(ids) == 1 else "consult",
                               subtasks=[Subtask(agent_id=a, task=request) for a in ids],
                               rationale="Sélection par compétences (heuristique).")
        if mode_req in ("debate", "consult", "single"):
            plan.mode = mode_req  # type: ignore[assignment]
        if plan.complexity not in ("low", "medium", "high"):
            plan.complexity = complexity  # type: ignore[assignment]
        return plan

    def _manager_system(self) -> str:
        spec = self.registry.get("manager")
        return spec.system_prompt if spec else "Tu es le Manager d'une organisation d'agents IA."

    # -- synthèse --------------------------------------------------------------------------
    def synthesize(self, m: MissionContext, mission: dict[str, Any], responses: dict[str, AgentResponse],
                   debate: dict[str, Any] | None, plan: MissionPlan,
                   verification: VerificationReport | None = None) -> Synthesis:
        had_challenges = bool(debate and any(debate.get("challenges_by_round", [])))
        m.synth_llm = False
        # raccourci « single » seulement si la vérification est conforme ET qu'aucune position n'a
        # changé après une objection (le Manager doit arbitrer tout changement : ADR-018)
        verified_ok = verification is None or (verification.verdict == "conforme" and not any(
            co.status == "revised" for co in verification.corrections))
        if plan.mode == "single" and len(responses) == 1 and not had_challenges and verified_ok:
            (aid, r), = responses.items()
            return Synthesis(summary=r.position or truncate(r.analysis, 600),
                             consolidated_findings=r.findings, recommendations=[],
                             uncertainties=[] if r.confidence >= 0.6 else ["Confiance modérée du spécialiste"],
                             confidence=r.confidence, arbitration="")
        positions = "\n\n".join(
            f"### {aid} (confiance {r.confidence:.2f})\nPosition : {r.position}\n"
            f"Constats : {' | '.join(r.findings[:8])}\n"
            f"Contestations : {'; '.join(f'{c.target}: {c.point}' for c in r.challenges) or 'aucune'}\n"
            f"Accords : {'; '.join(r.agreements[:4]) or '—'}\n"
            f"Analyse : {truncate(r.analysis, 1500)}"
            for aid, r in responses.items())
        debate_txt = "aucun"
        if debate and debate.get("rounds"):
            debate_txt = (f"{debate['rounds']} tour(s), consensus={'oui' if debate.get('consensus') else 'non'}, "
                          f"non résolu : {debate.get('unresolved')}")
        try:
            res = self.router.generate(
                LLMRequest(system=self._manager_system(),
                           messages=[{"role": "user", "content": SYNTH_TASK.format(
                               request=mission["request"], positions=positions, debate=debate_txt,
                               verification=render_for_manager(verification) if verification
                               else "non effectuée")}],
                           max_tokens=6000, json_schema=SYNTHESIS_SCHEMA,
                           meta={"purpose": "synthesize", "participants": list(responses),
                                 "had_challenges": had_challenges,
                                 "unverified_claims": [c.id for c in verification.unverified()]
                                 if verification else []}),
                "manager", budget=m.budget, local_only=m.local_only, mission_id=m.mission_id,
                agent_id="manager")
            data = extract_json(res.text)
            if data:
                syn = Synthesis.model_validate(data)
                m.synth_llm = True
                return syn
        except (NoModelAvailable, ValueError) as exc:
            log.warning("synthèse LLM impossible (%s) : repli déterministe", exc)
        return self.fallback_synthesis(responses, debate)

    # -- vérification indépendante -------------------------------------------------------------
    def verify_and_correct(self, m: MissionContext, mission: dict[str, Any],
                           responses: dict[str, AgentResponse], debate: dict[str, Any] | None,
                           plan: MissionPlan) -> tuple[dict[str, AgentResponse], VerificationReport]:
        """Vérification indépendante, corrections demandées aux auteurs, revérification.

        Le rapport est conservé dans `m.verification` à chaque étape : si la mission
        s'interrompt (budget, arrêt), la synthèse de repli et le rapport final le reprennent."""
        eng = self.consultation.verification
        report = VerificationReport(verifier_id=eng.verifier_id, independence=self._independence_notes(eng))
        m.verification = report
        if not eng.enabled or plan.mode not in eng.modes:
            report.status, report.reason = "disabled", "vérification désactivée (config/limits.yaml)"
            return responses, report
        if not eng.spec():
            report.status, report.reason = "disabled", f"agent '{eng.verifier_id}' absent ou désactivé"
            return responses, report
        available = {a: r for a, r in responses.items() if r.position != UNAVAILABLE}
        if not available:
            report.status, report.reason = "skipped", "aucune réponse de spécialiste à vérifier"
            return responses, report
        self.events.publish("verification.started", {"mission_id": m.mission_id, "round": 1})
        disputes = (debate or {}).get("unresolved") or []
        rnd, claims = self.consultation.verify(m, mission["request"], available, disputes, round_no=1)
        report.rounds.append(rnd)
        report.author_models = sorted(set(m.author_models.values()))
        if rnd.status != "completed":
            report.status, report.reason = rnd.status, rnd.error
            self._verification_done(m, report)
            return responses, report
        report.status, report.model = "completed", rnd.model
        report.same_model_as_authors = bool(rnd.model and rnd.model in report.author_models)
        VerificationEngine.merge(report)
        report.compute_verdict()
        # Décision du Manager : renvoyer aux auteurs les affirmations incorrectes ou contestées
        if rnd.correction_requests and eng.max_corrections > 0:
            asked = rnd.correction_requests[:eng.max_corrections]
            self.bus.send(m.mission_id, "manager", "broadcast", MessageType.DECISION,
                          f"Vérification : verdict {report.verdict} ; corrections demandées à "
                          f"{', '.join(r.agent_id for r in asked)}",
                          payload={"verification_decision": "request_corrections",
                                   "requests": [r.model_dump() for r in rnd.correction_requests]},
                          budget=m.budget)
            self.events.publish("verification.corrections", {"mission_id": m.mission_id,
                                                             "agents": [r.agent_id for r in asked]})
            responses, outcomes = self.consultation.request_corrections(m, responses, rnd, eng.max_corrections)
            report.corrections = outcomes
            revised = [o.agent_id for o in outcomes if o.status in ("revised", "maintained")]
            if revised and eng.reverify:
                self.events.publish("verification.started", {"mission_id": m.mission_id, "round": 2})
                start = 1 + max((int(c.id[1:]) for c in claims), default=0)
                rnd2, _ = self.consultation.verify(m, mission["request"], responses, disputes, round_no=2,
                                                   only_agents=revised, start=start)
                report.rounds.append(rnd2)
                if rnd2.status == "completed":
                    VerificationEngine.merge(report)
                else:
                    report.reason = (report.reason + " ; " if report.reason else "") + \
                        f"revérification des positions corrigées {rnd2.status} ({rnd2.error})"
                    for v in report.final_claims:
                        if v.agent_id in revised:
                            v.notes.append(f"position révisée par l'auteur ; revérification {rnd2.status}")
                            if v.status == "verified":
                                v.status = "unverifiable"
                report.compute_verdict()
        self._verification_done(m, report)
        return responses, report

    @staticmethod
    def _next_claim_index(report: VerificationReport) -> int:
        ids = [c.id for r in report.rounds for c in r.claims]
        if report.final_check:
            ids += [c.id for c in report.final_check.claims]
        return 1 + max((int(i[1:]) for i in ids if i[1:].isdigit()), default=0)

    def reverify_second_consultation(self, m: MissionContext, mission: dict[str, Any],
                                     responses: dict[str, AgentResponse], report: VerificationReport,
                                     asked: list[str]) -> None:
        eng = self.consultation.verification
        if report.status != "completed" or not eng.enabled:
            report.reason = (report.reason + " ; " if report.reason else "") + \
                "seconde consultation postérieure à la vérification (réponses non revérifiées)"
            return
        self.events.publish("verification.started", {"mission_id": m.mission_id, "round": len(report.rounds) + 1})
        rnd, _ = self.consultation.verify(m, mission["request"], responses, [], round_no=len(report.rounds) + 1,
                                          only_agents=asked, start=self._next_claim_index(report))
        report.rounds.append(rnd)
        if rnd.status == "completed":
            VerificationEngine.merge(report)
        else:
            report.reason = (report.reason + " ; " if report.reason else "") + \
                f"revérification de la seconde consultation {rnd.status} ({rnd.error})"
        report.compute_verdict()

    def final_check(self, m: MissionContext, mission: dict[str, Any], synthesis: Synthesis,
                    report: VerificationReport) -> None:
        """Le vérificateur contrôle les conclusions de la synthèse comme des affirmations anonymes,
        confrontées aux constats établis pendant la mission. Rien n'est réécrit : les problèmes
        deviennent incertitudes et plafonnent la confiance (apply_verification_guard)."""
        eng = self.consultation.verification
        if report.status != "completed" or not m.synth_llm or not eng.final_check:
            return
        items = [f for f in synthesis.consolidated_findings + synthesis.recommendations if f and f.strip()]
        if not (synthesis.summary.strip() or items):
            return
        established = []
        for c in report.final_claims:
            if c.status == "verified":
                established.append(f"- (vérifiée) {truncate(c.text, 300)}")
            # Les « corrections » du vérificateur ne sont PAS transmises comme constats établis :
            # mission réelle M329624a545da, une correction fausse (« enregistrement sur 1514 ») a été
            # reprise par le contrôle final. Seuls les constats vérifiés servent de référence.
        rnd, _ = self.consultation.verify(
            m, mission["request"], {"synthesis": AgentResponse(position=synthesis.summary, findings=items)}, [],
            round_no=len(report.rounds) + 1, start=self._next_claim_index(report),
            extra_reference="\n".join(established[:20]), final_check=True)
        rnd.correction_requests = []  # la synthèse n'est jamais « corrigée » en silence
        report.final_check = rnd
        report.compute_verdict()
        self.audit.record("agent:verifier", "verification.final_check", {
            "mission_id": m.mission_id, "status": rnd.status,
            "problems": [{"id": c.id, "status": c.status} for c in report.final_problems()]})

    @staticmethod
    def _independence_notes(eng: VerificationEngine) -> list[str]:
        notes = ["agent système distinct, jamais planifié comme spécialiste ni consultable par les agents",
                 "contexte isolé : demande + affirmations atomiques ; ni plan, ni synthèse du Manager, "
                 "ni scores de confiance, ni historique des échanges",
                 "référentiel limité à la mémoire collective VALIDÉE par le propriétaire",
                 "garde-fous déterministes contre la validation de complaisance"]
        if eng.anonymize:
            notes.insert(2, "auteurs anonymisés (Analyste A, B…) : pas de biais d'autorité")
        notes.append("diversité de modèle : " + ("préférée (model_diversity: prefer)"
                                                  if eng.model_diversity == "prefer" else
                                                  "non imposée (profil `verification` de config/models.yaml)"))
        return notes

    def _verification_done(self, m: MissionContext, report: VerificationReport) -> None:
        c = report.counts()
        self.audit.record("agent:verifier", "verification.completed", {
            "mission_id": m.mission_id, "status": report.status, "verdict": report.verdict,
            "model": report.model, "same_model_as_authors": report.same_model_as_authors,
            "rounds": len(report.rounds), "counts": c,
            "corrections": [{"agent_id": o.agent_id, "status": o.status} for o in report.corrections]})
        self.events.publish("verification.completed", {"mission_id": m.mission_id, "status": report.status,
                                                       "verdict": report.verdict, "counts": c})

    @staticmethod
    def apply_verification_guard(synthesis: Synthesis, report: VerificationReport | None) -> Synthesis:
        """Garde-fou déterministe : le rapport de vérification ne peut pas être ignoré."""
        if report is None:
            return synthesis
        unc = list(synthesis.uncertainties)
        if report.status in ("failed", "timeout"):
            unc.append(f"Vérification indépendante {'expirée' if report.status == 'timeout' else 'en échec'} "
                       f"({report.reason}) : conclusions NON vérifiées.")
            synthesis.confidence = min(synthesis.confidence, 0.7)
        elif report.status in ("disabled", "skipped"):
            unc.append(f"Vérification indépendante non effectuée : {report.reason or report.status}.")
        failed_later = [r for r in report.rounds[1:] if r.status != "completed"]
        if report.status == "completed" and failed_later:
            unc.append(f"Revérification des positions corrigées {failed_later[-1].status} "
                       f"({failed_later[-1].error}) : corrections NON vérifiées.")
            synthesis.confidence = min(synthesis.confidence, 0.75)
        disp = {d.claim_id.strip().upper(): d for d in synthesis.verification_disposition}
        unresolved_incorrect = False
        for v in report.unverified():
            d = disp.get(v.id)
            if d is None:
                synthesis.verification_disposition.append(VerificationDisposition(
                    claim_id=v.id, decision="uncertain",
                    justification="non traitée explicitement par le Manager (ajout automatique)"))
                if v.status in ("incorrect", "contested"):
                    unc.append(f"[Vérification] {v.id} ({v.agent_id}) jugée {STATUS_FR[v.status].lower()} : "
                               f"« {truncate(v.text, 200)} »"
                               + (f" — correction : {truncate(v.correction, 200)}" if v.correction else ""))
            elif d.decision == "rejected" and v.status in ("incorrect", "contested"):
                synthesis.contradictions.append(
                    f"Désaccord Manager / vérificateur sur {v.id} ({v.agent_id}) : {truncate(d.justification, 300)}")
            if v.status == "incorrect" and (d is None or d.decision in ("rejected", "uncertain")):
                unresolved_incorrect = True
        for co in report.corrections:
            if co.dropped:
                unc.append(f"[Vérification] la révision de {co.agent_id} retire {', '.join(co.dropped)} sans que la "
                           "correction le demande : régression possible, à confirmer.")
                synthesis.confidence = min(synthesis.confidence, 0.75)
        fc = report.final_check
        if fc is not None and fc.status != "completed":
            unc.append(f"Contrôle de cohérence de la synthèse {fc.status} ({fc.error}) : synthèse non contrôlée.")
            synthesis.confidence = min(synthesis.confidence, 0.8)
        for c in report.final_problems():
            detail = c.correction or c.evidence
            unc.append(f"[Contrôle final] conclusion jugée {STATUS_FR[c.status].lower()} par le vérificateur : "
                       f"« {truncate(c.text, 200)} »" + (f" — {truncate(detail, 200)}" if detail else ""))
            if c.status == "incorrect":
                unresolved_incorrect = True
            else:
                synthesis.confidence = min(synthesis.confidence, 0.75)
        if unresolved_incorrect:
            synthesis.confidence = min(synthesis.confidence, 0.6)
        synthesis.uncertainties = list(dict.fromkeys(unc))
        return synthesis

    @staticmethod
    def fallback_synthesis(responses: dict[str, AgentResponse], debate: dict[str, Any] | None) -> Synthesis:
        findings, contradictions = [], []
        for aid, r in responses.items():
            findings += [f"{aid} : {f}" for f in r.findings[:4]]
            contradictions += [f"{aid} conteste {c.target} : {c.point}" for c in r.challenges]
        if debate:
            contradictions += [f"{c['from']} conteste {c['target']} : {c['point']}" for c in debate.get("unresolved", [])]
        confs = [r.confidence for r in responses.values()] or [0.0]
        return Synthesis(
            summary="Synthèse automatique (sans modèle) : " + " / ".join(
                f"{aid} : {truncate(r.position, 200)}" for aid, r in responses.items()),
            consolidated_findings=findings, contradictions=list(dict.fromkeys(contradictions)),
            arbitration="Arbitrage non effectué (synthèse de repli) : décision du propriétaire requise."
            if contradictions else "",
            uncertainties=["Synthèse produite sans modèle (budget épuisé ou modèle indisponible)"],
            # aucune synthèse réelle : jamais plus de 0,5, quelle que soit la confiance des auteurs
            confidence=min(0.5, round(sum(confs) / len(confs), 2)),
        )

    # -- actions ---------------------------------------------------------------------------------
    def submit_actions(self, mission_id: str, responses: dict[str, AgentResponse]) -> list[dict[str, Any]]:
        out, seen = [], set()
        for aid, r in responses.items():
            spec = self.registry.get(aid)
            perms = spec.permissions if spec else []
            for a in r.actions[:5]:
                key = (a.type, a.command, a.target)
                if key in seen:
                    continue
                seen.add(key)
                decision, approval_id = self.approvals.submit(a, aid, perms, mission_id)
                self.bus.send(mission_id, aid, "manager", MessageType.ACTION_PROPOSAL, a.description,
                              payload={"action": a.model_dump(), **decision.to_dict(), "approval_id": approval_id})
                out.append({"agent_id": aid, "type": decision.action_type, "description": a.description,
                            "command": a.command, "target": a.target, "risk": decision.risk,
                            "verdict": decision.verdict, "reasons": decision.reasons, "approval_id": approval_id})
        return out

    # -- exécution -----------------------------------------------------------------------------------
    def run_mission(self, mission_id: str) -> dict[str, Any]:
        mission = self.get_mission(mission_id)
        if not mission:
            raise KeyError(mission_id)
        budget = MissionBudget(self.limits)
        m = MissionContext(mission_id=mission_id, request=mission["request"], budget=budget,
                           local_only=bool(mission["local_only"]))
        self._update(mission_id, status="running")
        self.events.publish("mission.started", {"mission_id": mission_id, "title": mission["title"]})
        # Dépendances du laboratoire : identifiées et sondées AVANT l'analyse ; jamais supposées actives.
        environment = self.assess_environment(mission["request"])
        if environment and environment.get("dependencies"):
            self.bus.send(mission_id, "manager", "broadcast", MessageType.DECISION,
                          "Environnement du laboratoire : " + LabMonitor.describe(environment)
                          + ("" if environment["available"] else
                             " — aucune validation réelle possible pendant cette mission"),
                          payload={"environment": environment})
            self.audit.record("agent:manager", "mission.environment",
                              {"mission_id": mission_id, "dependencies": environment["dependencies"],
                               "unavailable": environment["unavailable"]})
        observations = self.observe_environment(mission_id, environment)
        m.observations = observations.get("text", "")
        plan = MissionPlan(objective=mission["request"])
        responses: dict[str, AgentResponse] = {}
        debate_info: dict[str, Any] | None = None
        status = "completed"
        try:
            plan = self.plan(mission, budget)
            m.complexity = plan.complexity
            self._update(mission_id, plan=plan.model_dump(), mode=plan.mode)
            self.bus.send(mission_id, "manager", "broadcast", MessageType.DECISION,
                          f"Plan : mode={plan.mode}, spécialistes={[s.agent_id for s in plan.subtasks]}",
                          payload=plan.model_dump(), budget=budget)
            responses = self.consultation.consult(m, plan.subtasks)
            if responses and all(r.position == UNAVAILABLE for r in responses.values()):
                raise NoModelAvailable("specialists", ["aucun spécialiste n'a obtenu de réponse d'un modèle "
                                                       "(Ollama injoignable ou sans modèle, Claude non configuré) "
                                                       "— vérifier /health"])
            responses = self.consultation.resolve_questions(
                m, responses, self.limits.max_questions_per_agent, self.limits.max_consult_depth)
            confs = [r.confidence for r in responses.values() if r.confidence > 0]
            spread = (max(confs) - min(confs)) if len(confs) > 1 else 0.0
            threshold = float(self.limits_cfg.get("debate", {}).get("confidence_spread_threshold", 0.4))
            has_challenges = any(r.challenges for r in responses.values())
            if len(responses) > 1 and (plan.mode == "debate" or has_challenges or spread > threshold):
                responses, outcome = self.consultation.debate(m, mission["request"], responses,
                                                              self.limits.max_rounds)
                debate_info = outcome.__dict__
            responses, verification = self.verify_and_correct(m, mission, responses, debate_info, plan)
            synthesis = self.synthesize(m, mission, responses, debate_info, plan, verification)
            if synthesis.second_consultation and self.limits.second_consultation:
                asked: list[str] = []
                for sc in synthesis.second_consultation[:2]:
                    if sc.agent_id in responses:
                        responses[sc.agent_id] = self.consultation.ask(
                            m, sc.agent_id, f"Seconde consultation du Manager : {sc.question}\n"
                                            f"Contexte : {mission['request']}")
                        asked.append(sc.agent_id)
                if asked:
                    # les réponses de seconde consultation sont vérifiées AVANT la nouvelle synthèse
                    self.reverify_second_consultation(m, mission, responses, verification, asked)
                    synthesis = self.synthesize(m, mission, responses, debate_info, plan, verification)
                    synthesis.second_consultation = []
            # contrôle de cohérence de la synthèse finale (une erreur peut entrer APRÈS la vérification)
            self.final_check(m, mission, synthesis, verification)
            synthesis = self.apply_verification_guard(synthesis, verification)
            if verification.status != "disabled":
                self.bus.send(mission_id, "manager", "owner", MessageType.DECISION,
                              f"Prise en compte de la vérification : {verification.short()}",
                              payload={"verification_disposition":
                                       [d.model_dump() for d in synthesis.verification_disposition]},
                              budget=budget)
        except BudgetExceeded as exc:
            status = "partial"
            log.info("mission %s close sur limite : %s", mission_id, exc.reason)
            synthesis = self.fallback_synthesis(responses, debate_info)
            if m.verification is None:
                m.verification = VerificationReport(
                    status="skipped", reason=f"mission interrompue ({exc.reason}) avant la vérification")
            elif m.verification.status == "skipped":
                m.verification.reason = f"mission interrompue ({exc.reason}) pendant la vérification"
            synthesis = self.apply_verification_guard(synthesis, m.verification)
        except MissionStopped:
            self._update(mission_id, status="stopped", usage=budget.snapshot())
            return {"mission_id": mission_id, "status": "stopped"}
        except Exception as exc:  # noqa: BLE001
            log.exception("mission %s en échec", mission_id)
            self._update(mission_id, status="failed", error=f"{type(exc).__name__}: {exc}",
                         usage=budget.snapshot())
            self.audit.record("system", "mission.failed", {"mission_id": mission_id,
                                                           "error": traceback.format_exc()[-1500:]})
            self.events.publish("mission.failed", {"mission_id": mission_id, "error": str(exc)})
            return {"mission_id": mission_id, "status": "failed", "error": str(exc)}

        # Une mission arrêtée entre-temps ne doit pas être réécrite comme terminée
        if self.bus.is_stopped(mission_id) and (self.get_mission(mission_id) or {}).get("status") == "stopped":
            return {"mission_id": mission_id, "status": "stopped"}
        if environment and environment.get("dependencies") and not environment.get("available"):
            synthesis.uncertainties = list(dict.fromkeys(synthesis.uncertainties + [
                f"[Environnement] {LabMonitor.describe(environment)} : aucune validation réelle possible ; "
                "conclusions théoriques, non testées sur le laboratoire (/lab, puis /rerun "
                f"{mission_id} quand les VM seront disponibles)."]))
        obs_gaps = [f"{mid} : {e}" for mid, o in (observations.get("observed") or {}).items()
                    for e in (o.get("errors") or [])]
        if obs_gaps:
            synthesis.uncertainties = list(dict.fromkeys(synthesis.uncertainties + [
                "[Observation] non observé (lecture seule) : " + truncate("; ".join(obs_gaps), 400)]))
        actions = self.submit_actions(mission_id, responses)
        analysis_status = status
        open_items = [i for i in self.approvals.for_mission(mission_id)
                      if i["status"] == "pending" or i.get("exec_status") in ("queued", "running", "blocked")]
        if open_items and status in ("completed", "partial"):
            # l'analyse est finie ; la mission ne l'est pas tant que les actions ne sont pas décidées ET exécutées
            status = "awaiting_approval"
        names = {s.id: s.name for s in self.registry.list()}
        vreport = m.verification
        if vreport is None:
            vreport = VerificationReport(status="skipped", reason="mission interrompue avant la vérification")
        report = render_report(mission, plan, responses, synthesis, debate_info, actions,
                               budget.snapshot(), names, vreport)
        try:
            self.memory.add("collective", "mission_report", report, title=truncate(mission["title"], 200, ""),
                            mission_id=mission_id, tags=[plan.mode] + list(responses), validated=False)
        except Exception:  # noqa: BLE001
            log.exception("mémorisation du rapport impossible")
        result = {"synthesis": synthesis.model_dump(), "actions": actions, "debate": debate_info,
                  "participants": list(responses), "verification": vreport.model_dump(mode="json"),
                  "environment": environment, "analysis_status": analysis_status,
                  "approval_phase": status == "awaiting_approval",
                  "observations": {"summary": LabObserver.summary(observations) if observations.get("observed")
                                   or observations.get("skipped") else "",
                                   "machines": {mid: o.get("observed_at") for mid, o in
                                                (observations.get("observed") or {}).items()}}}
        if environment and environment.get("dependencies"):
            report = report.rstrip() + "\n\n**Environnement du laboratoire :** " + LabMonitor.describe(environment) + (
                "" if environment["available"] else " — **aucune validation réelle** (simulation et analyse seulement)."
            ) + "\n"
        if observations.get("text"):
            report = (report.rstrip() + "\n\n**Observations réelles du laboratoire** (API en lecture seule, "
                      "relevé transmis aux spécialistes et au vérificateur) :\n\n```\n"
                      + observations["text"].replace("```", "'''") + "\n```\n")
        self._update(mission_id, status=status, report=report, result=result, usage=budget.snapshot())
        if status == "awaiting_approval":
            status = self.reconcile(mission_id, "fin de l'analyse") or status
        self.bus.send(mission_id, "manager", "owner", MessageType.REPORT, truncate(synthesis.summary, 2000))
        self.audit.record("agent:manager", "mission.completed",
                          {"mission_id": mission_id, "status": status, "usage": budget.snapshot()})
        self.events.publish("mission.completed", {"mission_id": mission_id, "status": status,
                                                  "title": mission["title"], "report": report,
                                                  "summary": synthesis.summary,
                                                  "verification": vreport.short(),
                                                  "pending_approvals": [a["approval_id"] for a in actions
                                                                        if a["approval_id"]],
                                                  "environment": environment})
        report = (self.get_mission(mission_id) or {}).get("report") or report
        return {"mission_id": mission_id, "status": status, "report": report, **result}

    # -- validation ---------------------------------------------------------------------------------
    def validate_report(self, mission_id: str, actor: Actor) -> int:
        """Promeut le rapport d'une mission en connaissance collective validée."""
        rows = [r for r in self.memory.recent(scope="collective", limit=200)
                if r["kind"] == "mission_report"]
        n = 0
        for r in rows:
            item = self.memory.get(r["id"])
            if item and item.get("mission_id") == mission_id:
                self.memory.validate(r["id"], actor)
                n += 1
        return n

    # -- proposition de nouvel agent par un agent -----------------------------------------------------
    def propose_agent_creation(self, description: str, requested_by: str, mission_id: str | None = None):
        action = ActionProposal(type="agent.create", description=f"Créer un spécialiste : {description}",
                                params={"description": description},
                                justification=f"Proposé par {requested_by}")
        spec = self.registry.get(requested_by)
        return self.approvals.submit(action, requested_by, spec.permissions if spec else [], mission_id)
