"""Le Manager : planifie, délègue, organise consultations et débats,
détecte les contradictions, arbitre, consolide, soumet les actions à
approbation et rend compte.

Cycle d'une mission :
  1. planification (explicite > LLM > heuristique)
  2. consultation parallèle des spécialistes (tour 0)
  3. questions inter-agents et révision (profondeur 1)
  4. débat borné si demandé ou si contradictions détectées
  5. synthèse / arbitrage (LLM, repli déterministe)
  6. seconde consultation ciblée (au plus une) puis re-synthèse
  7. actions -> passerelle d'approbation
  8. rapport + mémoire collective (non validée) + notification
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
                      MessageType, MissionPlan, Subtask, Synthesis, new_id)
from ..registry.registry import AgentRegistry
from ..routing.complexity import estimate_complexity
from ..routing.providers.base import LLMRequest
from ..routing.router import ModelRouter, NoModelAvailable
from ..utils.jsonparse import extract_json
from ..utils.text import truncate
from .consultation import UNAVAILABLE, ConsultationEngine, MissionContext
from .report import render_report

log = logging.getLogger("aiorg.manager")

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

DÉBAT : {debate}"""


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
        if not m or m["status"] not in ("pending", "running"):
            return False
        self.bus.stop(mission_id)
        self._update(mission_id, status="stopped")
        self.audit.record(actor.label, "mission.stopped", {"mission_id": mission_id})
        self.events.publish("mission.stopped", {"mission_id": mission_id})
        return True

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
            ids = [a for a in explicit if self.registry.get(a) and self.registry.get(a).enabled][:max_spec]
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
                   debate: dict[str, Any] | None, plan: MissionPlan) -> Synthesis:
        had_challenges = bool(debate and any(debate.get("challenges_by_round", [])))
        if plan.mode == "single" and len(responses) == 1 and not had_challenges:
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
                               request=mission["request"], positions=positions, debate=debate_txt)}],
                           max_tokens=6000, json_schema=SYNTHESIS_SCHEMA,
                           meta={"purpose": "synthesize", "participants": list(responses),
                                 "had_challenges": had_challenges}),
                "manager", budget=m.budget, local_only=m.local_only, mission_id=m.mission_id,
                agent_id="manager")
            data = extract_json(res.text)
            if data:
                return Synthesis.model_validate(data)
        except (NoModelAvailable, ValueError) as exc:
            log.warning("synthèse LLM impossible (%s) : repli déterministe", exc)
        return self.fallback_synthesis(responses, debate)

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
            confidence=round(sum(confs) / len(confs), 2),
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
            synthesis = self.synthesize(m, mission, responses, debate_info, plan)
            if synthesis.second_consultation and self.limits.second_consultation:
                done = False
                for sc in synthesis.second_consultation[:2]:
                    if sc.agent_id in responses:
                        responses[sc.agent_id] = self.consultation.ask(
                            m, sc.agent_id, f"Seconde consultation du Manager : {sc.question}\n"
                                            f"Contexte : {mission['request']}")
                        done = True
                if done:
                    synthesis = self.synthesize(m, mission, responses, debate_info, plan)
                    synthesis.second_consultation = []
        except BudgetExceeded as exc:
            status = "partial"
            log.info("mission %s close sur limite : %s", mission_id, exc.reason)
            synthesis = self.fallback_synthesis(responses, debate_info)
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
        actions = self.submit_actions(mission_id, responses)
        if any(a["verdict"] == "required" for a in actions) and status == "completed":
            status = "awaiting_approval"
        names = {s.id: s.name for s in self.registry.list()}
        report = render_report(mission, plan, responses, synthesis, debate_info, actions,
                               budget.snapshot(), names)
        try:
            self.memory.add("collective", "mission_report", report, title=truncate(mission["title"], 200, ""),
                            mission_id=mission_id, tags=[plan.mode] + list(responses), validated=False)
        except Exception:  # noqa: BLE001
            log.exception("mémorisation du rapport impossible")
        result = {"synthesis": synthesis.model_dump(), "actions": actions, "debate": debate_info,
                  "participants": list(responses)}
        self._update(mission_id, status=status, report=report, result=result, usage=budget.snapshot())
        self.bus.send(mission_id, "manager", "owner", MessageType.REPORT, truncate(synthesis.summary, 2000))
        self.audit.record("agent:manager", "mission.completed",
                          {"mission_id": mission_id, "status": status, "usage": budget.snapshot()})
        self.events.publish("mission.completed", {"mission_id": mission_id, "status": status,
                                                  "title": mission["title"], "report": report,
                                                  "summary": synthesis.summary,
                                                  "pending_approvals": [a["approval_id"] for a in actions
                                                                        if a["approval_id"]]})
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
