"""Modèles de domaine (Pydantic) partagés par tous les modules."""
from __future__ import annotations

import secrets
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def new_id(prefix: str = "") -> str:
    return f"{prefix}{secrets.token_hex(6)}"


# --------------------------------------------------------------------------
# Acteurs
# --------------------------------------------------------------------------
class Actor(BaseModel):
    """Auteur d'une opération. Seul kind='owner' peut administrer."""

    kind: Literal["owner", "agent", "system"]
    id: str

    @property
    def label(self) -> str:
        return f"{self.kind}:{self.id}"

    @classmethod
    def owner(cls, ident: str = "owner") -> "Actor":
        return cls(kind="owner", id=ident)

    @classmethod
    def agent(cls, agent_id: str) -> "Actor":
        return cls(kind="agent", id=agent_id)

    @classmethod
    def system(cls) -> "Actor":
        return cls(kind="system", id="system")


# --------------------------------------------------------------------------
# Agents
# --------------------------------------------------------------------------
class AgentSpec(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{1,63}$")
    name: str = Field(min_length=2, max_length=200)
    department: str = "general"
    role: str = ""
    system_prompt: str = Field(min_length=20)
    aliases: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    model_profile: str = "analysis"
    allow_escalation: bool = True
    permissions: list[str] = Field(default_factory=list)
    enabled: bool = True
    builtin: bool = False
    version: int = 1
    created_by: str = "system"

    @field_validator("aliases", "skills", mode="before")
    @classmethod
    def _listify(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return [s.strip() for s in v.split(",") if s.strip()]
        return [str(x) for x in v]

    def roster_line(self) -> str:
        skills = ", ".join(self.skills[:6])
        return f"- {self.id} | {self.name} | {self.department} | {skills}"


# --------------------------------------------------------------------------
# Protocole de communication
# --------------------------------------------------------------------------
class MessageType(str, Enum):
    TASK = "task"                # Manager -> spécialiste : sous-tâche
    RESPONSE = "response"        # spécialiste -> Manager : analyse
    QUESTION = "question"        # agent -> agent : demande de précision
    ANSWER = "answer"            # réponse à une question
    CHALLENGE = "challenge"      # contestation d'une analyse
    REVIEW = "review"            # position révisée lors d'un débat
    VERIFY = "verify"            # demande de vérification indépendante
    VERIFICATION = "verification"  # résultat de vérification
    CORRECTION = "correction"    # correction de conclusion
    CORRECTION_REQUEST = "correction_request"  # Manager -> auteur : objection du vérificateur
    DECISION = "decision"        # arbitrage du Manager
    REPORT = "report"            # rapport final
    ACTION_PROPOSAL = "action_proposal"
    SYSTEM = "system"            # événements (budget, arrêt…)


class Question(BaseModel):
    to: str
    question: str


class Challenge(BaseModel):
    target: str
    point: str
    severity: Literal["minor", "major"] = "major"


class ActionProposal(BaseModel):
    type: str = "unknown"
    description: str = ""
    command: str | None = None
    target: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    justification: str = ""


class AgentResponse(BaseModel):
    """Sortie structurée attendue de chaque spécialiste."""

    position: str = ""                 # résumé de la conclusion (1-3 phrases)
    analysis: str = ""                 # analyse détaillée
    confidence: float = 0.5
    findings: list[str] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)
    challenges: list[Challenge] = Field(default_factory=list)
    agreements: list[str] = Field(default_factory=list)
    actions: list[ActionProposal] = Field(default_factory=list)
    references: list[str] = Field(default_factory=list)

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp(cls, v: Any) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return 0.5
        if f > 1.0:  # 0-100 -> 0-1
            f = f / 100.0
        return max(0.0, min(1.0, f))

    def short(self, limit: int = 900) -> str:
        txt = self.position or self.analysis
        if self.findings:
            txt += "\nConstats: " + " | ".join(self.findings[:5])
        return txt[:limit]


AGENT_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "position": {"type": "string"},
        "analysis": {"type": "string"},
        "confidence": {"type": "number"},
        "findings": {"type": "array", "items": {"type": "string"}},
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"to": {"type": "string"}, "question": {"type": "string"}},
                "required": ["to", "question"],
                "additionalProperties": False,
            },
        },
        "challenges": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                    "point": {"type": "string"},
                    "severity": {"type": "string", "enum": ["minor", "major"]},
                },
                "required": ["target", "point", "severity"],
                "additionalProperties": False,
            },
        },
        "agreements": {"type": "array", "items": {"type": "string"}},
        "actions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string"},
                    "description": {"type": "string"},
                    "command": {"type": "string"},
                    "target": {"type": "string"},
                    "justification": {"type": "string"},
                },
                "required": ["type", "description", "command", "target", "justification"],
                "additionalProperties": False,
            },
        },
        "references": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "position", "analysis", "confidence", "findings", "questions",
        "challenges", "agreements", "actions", "references",
    ],
    "additionalProperties": False,
}


# --------------------------------------------------------------------------
# Missions
# --------------------------------------------------------------------------
class Subtask(BaseModel):
    agent_id: str
    task: str


class MissionPlan(BaseModel):
    objective: str = ""
    mode: Literal["single", "consult", "debate"] = "consult"
    subtasks: list[Subtask] = Field(default_factory=list)
    rationale: str = ""
    complexity: Literal["low", "medium", "high"] = "medium"
    planner: str = "llm"  # llm | heuristic | explicit


MISSION_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "objective": {"type": "string"},
        "mode": {"type": "string", "enum": ["single", "consult", "debate"]},
        "subtasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"agent_id": {"type": "string"}, "task": {"type": "string"}},
                "required": ["agent_id", "task"],
                "additionalProperties": False,
            },
        },
        "rationale": {"type": "string"},
        "complexity": {"type": "string", "enum": ["low", "medium", "high"]},
    },
    "required": ["objective", "mode", "subtasks", "rationale", "complexity"],
    "additionalProperties": False,
}


class SecondConsultation(BaseModel):
    agent_id: str
    question: str


class VerificationDisposition(BaseModel):
    """Prise de position du Manager sur un constat du vérificateur."""

    claim_id: str
    decision: Literal["accepted", "corrected", "rejected", "uncertain"] = "uncertain"
    justification: str = ""

    @field_validator("decision", mode="before")
    @classmethod
    def _norm(cls, v: Any) -> str:
        v = str(v or "").strip().lower()
        return v if v in ("accepted", "corrected", "rejected", "uncertain") else "uncertain"


class Synthesis(BaseModel):
    summary: str = ""
    consolidated_findings: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    arbitration: str = ""
    recommendations: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    confidence: float = 0.5
    second_consultation: list[SecondConsultation] = Field(default_factory=list)
    verification_disposition: list[VerificationDisposition] = Field(default_factory=list)

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp(cls, v: Any) -> float:
        return AgentResponse._clamp(v)


SYNTHESIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "consolidated_findings": {"type": "array", "items": {"type": "string"}},
        "contradictions": {"type": "array", "items": {"type": "string"}},
        "arbitration": {"type": "string"},
        "recommendations": {"type": "array", "items": {"type": "string"}},
        "uncertainties": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
        "second_consultation": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"agent_id": {"type": "string"}, "question": {"type": "string"}},
                "required": ["agent_id", "question"],
                "additionalProperties": False,
            },
        },
        "verification_disposition": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim_id": {"type": "string"},
                    "decision": {"type": "string", "enum": ["accepted", "corrected", "rejected", "uncertain"]},
                    "justification": {"type": "string"},
                },
                "required": ["claim_id", "decision", "justification"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "summary", "consolidated_findings", "contradictions", "arbitration",
        "recommendations", "uncertainties", "confidence", "second_consultation",
        "verification_disposition",
    ],
    "additionalProperties": False,
}


# --------------------------------------------------------------------------
# Vérification indépendante
# --------------------------------------------------------------------------
CLAIM_STATUSES = ("verified", "contested", "incorrect", "unverifiable")
CLAIM_KINDS = ("fact", "assumption", "recommendation")

VERIFICATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "status": {"type": "string", "enum": list(CLAIM_STATUSES)},
                    "kind": {"type": "string", "enum": list(CLAIM_KINDS)},
                    "evidence": {"type": "string"},
                    "correction": {"type": "string"},
                },
                "required": ["id", "status", "kind", "evidence", "correction"],
                "additionalProperties": False,
            },
        },
        "contradictions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"claims": {"type": "array", "items": {"type": "string"}},
                               "explanation": {"type": "string"}},
                "required": ["claims", "explanation"],
                "additionalProperties": False,
            },
        },
        "unverified_assumptions": {"type": "array", "items": {"type": "string"}},
        "missing_information": {"type": "array", "items": {"type": "string"}},
        "correction_requests": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"analyst": {"type": "string"}, "claim_id": {"type": "string"},
                               "request": {"type": "string"}},
                "required": ["analyst", "claim_id", "request"],
                "additionalProperties": False,
            },
        },
        "confidence": {"type": "number"},
    },
    "required": ["summary", "claims", "contradictions", "unverified_assumptions", "missing_information",
                 "correction_requests", "confidence"],
    "additionalProperties": False,
}


AGENT_SPEC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "name": {"type": "string"},
        "department": {"type": "string"},
        "role": {"type": "string"},
        "aliases": {"type": "array", "items": {"type": "string"}},
        "skills": {"type": "array", "items": {"type": "string"}},
        "model_profile": {"type": "string"},
        "system_prompt": {"type": "string"},
    },
    "required": ["id", "name", "department", "role", "aliases", "skills", "model_profile", "system_prompt"],
    "additionalProperties": False,
}
