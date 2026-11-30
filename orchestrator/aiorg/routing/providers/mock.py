"""Fournisseur simulé, déterministe et gratuit.

Usage : tests automatisés et mode démonstration hors-ligne
(AIORG_LLM_MODE=mock). Il exerce volontairement TOUT le protocole :
questions inter-agents, contestations, convergence au 2e tour,
proposition d'action sensible (pour tester l'approbation).

Un `responder` personnalisé peut être injecté par les tests :
    responder(purpose: str, req: LLMRequest) -> str | dict | None
(None = comportement par défaut).
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from .base import LLMRequest, LLMResult

Responder = Callable[[str, LLMRequest], Any]


class MockProvider:
    name = "mock"
    paid = False

    def __init__(self, responder: Responder | None = None):
        self.responder = responder
        self.calls: list[tuple[str, LLMRequest]] = []

    def available(self) -> bool:
        return True

    def has_model(self, model: str) -> bool:
        return True

    def generate(self, model: str, req: LLMRequest) -> LLMResult:
        purpose = req.meta.get("purpose", "respond")
        self.calls.append((purpose, req))
        out: Any = None
        if self.responder:
            out = self.responder(purpose, req)
        if out is None:
            out = getattr(self, f"_{purpose}", self._respond)(req)
        text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
        return LLMResult(text=text, provider=self.name, model=model,
                         tokens_in=req.prompt_chars() // 4, tokens_out=len(text) // 4)

    # --- comportements par défaut ----------------------------------------
    def _plan(self, req: LLMRequest) -> dict:
        cands = req.meta.get("candidates") or []
        mode = req.meta.get("mode_hint") or ("debate" if len(cands) >= 3 else "consult")
        return {
            "objective": req.meta.get("request", "")[:200],
            "mode": mode if len(cands) > 1 else "single",
            "subtasks": [{"agent_id": a, "task": f"Analyse du point de vue {a} : {req.meta.get('request', '')[:150]}"}
                         for a in cands],
            "rationale": "Sélection des spécialistes par compétences (simulation).",
            "complexity": "medium",
        }

    def _respond(self, req: LLMRequest) -> dict:
        agent = req.meta.get("agent_id", "agent")
        peers = [p for p in req.meta.get("peers", []) if p != agent]
        questions = []
        if agent == "network-expert" and peers:
            questions = [{"to": peers[0], "question": "Quels services écoutent sur l'hôte et sur quelles interfaces ?"}]
        actions = []
        if agent == "cyber-expert":
            actions = [{
                "type": "offensive.test",
                "description": "Scan de ports du serveur de laboratoire",
                "command": "nmap -sV -Pn 192.168.56.10",
                "target": "192.168.56.10",
                "justification": "Confirmer l'exposition des services avant recommandation.",
            }]
        return {
            "position": f"[{agent}] Exposition à confirmer ; durcissement recommandé.",
            "analysis": f"Analyse simulée de {agent} pour : {req.meta.get('task', '')[:200]}",
            "confidence": 0.7 if agent != "dev-expert" else 0.6,
            "findings": [f"{agent}: constat principal simulé", f"{agent}: point de vigilance simulé"],
            "questions": questions,
            "challenges": [],
            "agreements": [],
            "actions": actions,
            "references": ["MITRE ATT&CK T1046", "CIS Benchmarks"],
        }

    def _answer(self, req: LLMRequest) -> dict:
        agent = req.meta.get("agent_id", "agent")
        return {
            "position": f"[{agent}] Réponse : SSH (22/tcp) sur toutes les interfaces, HTTP (80/tcp) local.",
            "analysis": "Réponse simulée à la question d'un collègue.",
            "confidence": 0.75, "findings": [], "questions": [], "challenges": [],
            "agreements": [], "actions": [], "references": [],
        }

    def _refine(self, req: LLMRequest) -> dict:
        r = self._respond(req)
        r["questions"] = []
        r["position"] += " (révisée après réponse du collègue)"
        r["confidence"] = 0.8
        return r

    def _review(self, req: LLMRequest) -> dict:
        agent = req.meta.get("agent_id", "agent")
        rnd = int(req.meta.get("round", 1))
        peers = [p for p in req.meta.get("peers", []) if p != agent]
        challenges = []
        if rnd == 1 and agent == "cyber-expert" and peers:
            challenges = [{"target": peers[0], "point": "Le risque est sous-estimé : SSH exposé sans MFA.",
                           "severity": "major"}]
        return {
            "position": f"[{agent}] Position après tour {rnd} : consensus sur la restriction de SSH.",
            "analysis": f"Revue simulée tour {rnd}.",
            "confidence": 0.8, "findings": [], "questions": [], "challenges": challenges,
            "agreements": [f"accord avec {p}" for p in peers] if rnd > 1 else [],
            "actions": [], "references": [],
        }

    @staticmethod
    def claims_in(req: LLMRequest) -> list[tuple[str, str, str]]:
        """(id, analyste, texte) des affirmations présentes dans une demande de vérification."""
        content = req.messages[0]["content"] if req.messages else ""
        return re.findall(r"^(C\d+) \[(Analyste \w+|[\w\-]+)[^\]]*\] (.*)$", content, re.M)

    def _verify(self, req: LLMRequest) -> dict:
        claims = self.claims_in(req)
        return {
            "summary": f"Vérification simulée : {len(claims)} affirmation(s) examinée(s), aucune anomalie.",
            "claims": [{"id": cid, "status": "verified", "kind": "fact",
                        "evidence": "Simulation : cohérent avec les références citées (mode mock).",
                        "correction": ""} for cid, _, _ in claims],
            "contradictions": [], "unverified_assumptions": [], "missing_information": [],
            "correction_requests": [], "confidence": 0.7,
        }

    def _arbitrate(self, req: LLMRequest) -> dict:
        """Par défaut : confirme l'objection du vérificateur (version opposée à l'originale)."""
        orig = req.meta.get("original", {})
        return {"items": [{"id": x, "choice": "B" if o == "A" else "A",
                           "evidence": "Simulation : la correction proposée est exacte."} for x, o in orig.items()]}

    def _correct(self, req: LLMRequest) -> dict:
        r = self._respond(req)
        r["questions"] = []
        r["position"] += " (corrigée après vérification indépendante)"
        r["findings"] = [f + " (corrigé)" for f in r["findings"]]
        return r

    def _synthesize(self, req: LLMRequest) -> dict:
        parts = req.meta.get("participants", [])
        challenged = bool(req.meta.get("had_challenges"))
        return {
            "summary": f"Synthèse simulée des analyses de {', '.join(parts)}.",
            "consolidated_findings": [f"Constat consolidé issu de {p}" for p in parts],
            "contradictions": ["Divergence sur la criticité de l'exposition SSH"] if challenged else [],
            "arbitration": "Criticité retenue : élevée (preuve : exposition sur toutes les interfaces)."
            if challenged else "Pas de désaccord significatif.",
            "recommendations": ["Restreindre SSH au réseau d'administration", "Activer l'authentification par clé"],
            "uncertainties": ["Résultats simulés (mode mock)"],
            "confidence": 0.75,
            "second_consultation": [],
            "verification_disposition": [{"claim_id": cid, "decision": "accepted",
                                          "justification": "Verdict du vérificateur retenu (simulation)."}
                                         for cid in req.meta.get("unverified_claims", [])],
        }

    def _create_agent(self, req: LLMRequest) -> dict:
        desc = req.meta.get("description", "spécialiste")
        from ...utils.text import slugify

        slug = slugify(desc, 40)
        return {
            "id": f"{slug}-expert" if not slug.endswith("expert") else slug,
            "name": f"Expert {desc[:60]}",
            "department": "cybersecurity" if re.search(r"sécu|secu|active directory|ad\b", desc, re.I) else "development",
            "role": f"Spécialiste : {desc}",
            "aliases": [desc.split()[0].lower()] if desc.split() else [],
            "skills": [desc],
            "model_profile": "analysis",
            "system_prompt": f"Tu es un spécialiste en {desc}. Réponds de façon factuelle et structurée, "
                             "cite tes sources, signale les incertitudes, propose sans exécuter.",
        }
