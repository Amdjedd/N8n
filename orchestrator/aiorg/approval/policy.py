"""Passerelle de politique : classe chaque action proposée.

Résultats possibles :
  auto     : sans effet externe, autorisée (ex. rédiger un rapport)
  required : demande d'approbation explicite au propriétaire
  deny     : refusée (hors périmètre lab, permission manquante, killswitch)
"""
from __future__ import annotations

import fnmatch
import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from ..models import ActionProposal

RISK_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}
Verdict = Literal["auto", "required", "deny"]

_TARGET_RE = re.compile(
    r"\b((?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?|[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?(?:\.[a-z0-9\-]{1,63})+)\b",
    re.IGNORECASE,
)


@dataclass
class GateDecision:
    verdict: Verdict
    risk: str
    action_type: str
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "risk": self.risk, "action_type": self.action_type,
                "reasons": self.reasons}


def _max_risk(a: str, b: str) -> str:
    return a if RISK_ORDER.get(a, 2) >= RISK_ORDER.get(b, 2) else b


class ApprovalGate:
    def __init__(self, policy: dict[str, Any]):
        self.policy = policy or {}
        self.actions: dict[str, dict[str, Any]] = self.policy.get("actions", {})
        self.destructive = [re.compile(p, re.IGNORECASE) for p in self.policy.get("destructive_patterns", [])]
        self.offensive_kw = [k.lower() for k in self.policy.get("offensive_keywords", [])]
        scope = self.policy.get("lab_scope", {})
        self.lab_networks = []
        for n in scope.get("networks", []):
            try:
                self.lab_networks.append(ipaddress.ip_network(n, strict=False))
            except ValueError:
                continue
        self.lab_hostnames = [h.lower() for h in scope.get("hostnames", [])]

    # -- périmètre lab ----------------------------------------------------------
    def in_lab_scope(self, target: str) -> bool:
        target = (target or "").strip().lower()
        if not target:
            return False
        try:
            net = ipaddress.ip_network(target, strict=False)
            return any(net.subnet_of(lab) for lab in self.lab_networks if lab.version == net.version)
        except ValueError:
            pass
        return any(fnmatch.fnmatch(target, pat) for pat in self.lab_hostnames)

    def _targets(self, action: ActionProposal) -> list[str]:
        targets = []
        if action.target:
            targets += [t.strip() for t in re.split(r"[,\s]+", action.target) if t.strip()]
        if action.command:
            targets += [m.group(1) for m in _TARGET_RE.finditer(action.command)
                        if not m.group(1).lower().endswith((".sh", ".py", ".ps1", ".txt", ".xml", ".json"))]
        return list(dict.fromkeys(targets))

    def is_destructive(self, command: str | None) -> bool:
        return bool(command) and any(p.search(command) for p in self.destructive)

    def looks_offensive(self, action: ActionProposal) -> bool:
        blob = f"{action.command or ''} {action.description}".lower()
        return any(re.search(rf"\b{re.escape(k)}\b", blob) for k in self.offensive_kw)

    # -- évaluation ---------------------------------------------------------------
    def evaluate(self, action: ActionProposal, agent_permissions: list[str],
                 killswitch: bool = False) -> GateDecision:
        a_type = action.type if action.type in self.actions else "unknown"
        # Un exec.command contenant un outil offensif est requalifié.
        if a_type in ("exec.command", "unknown") and self.looks_offensive(action):
            a_type = "offensive.test"
        rule = self.actions.get(a_type, {"risk": "high", "approval": "required"})
        risk = rule.get("risk", "high")
        verdict: Verdict = "auto" if rule.get("approval") == "auto" else "required"
        if rule.get("approval") == "deny":
            verdict = "deny"
        reasons: list[str] = [f"type={a_type}", f"règle={rule.get('approval', 'required')}"]

        if action.command and self.is_destructive(action.command):
            risk = "critical"
            reasons.append("commande destructrice détectée")
            if verdict == "auto":
                verdict = "required"

        # Une action "auto" ne doit porter aucune commande exécutable
        if verdict == "auto" and action.command and a_type not in ("script.draft", "workflow.draft"):
            verdict = "required"
            reasons.append("commande présente : approbation requise")

        needed = rule.get("permission")
        if needed and needed not in agent_permissions:
            verdict = "deny"
            reasons.append(f"permission manquante '{needed}' (octroi propriétaire uniquement)")

        if rule.get("scope") == "lab_only":
            targets = self._targets(action)
            if not targets:
                verdict = "deny"
                reasons.append("test offensif sans cible explicite")
            else:
                outside = [t for t in targets if not self.in_lab_scope(t)]
                if outside:
                    verdict = "deny"
                    reasons.append(f"cible(s) hors laboratoire autorisé : {', '.join(outside)}")
                else:
                    reasons.append("cible(s) dans le périmètre lab")

        if killswitch and verdict != "deny":
            verdict = "deny"
            reasons.append("arrêt d'urgence actif")
        return GateDecision(verdict=verdict, risk=risk, action_type=a_type, reasons=reasons)
