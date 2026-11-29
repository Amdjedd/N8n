"""Permissions des agents.

Principe : un agent ne détient que des permissions "sûres" (aucun effet
hors de l'orchestrateur) sauf octroi EXPLICITE par le propriétaire.
Aucune API exposée aux agents ne permet de modifier des permissions.
"""
from __future__ import annotations

from enum import Enum


class Permission(str, Enum):
    # Sûres (défaut)
    MEMORY_READ = "memory.read"
    MEMORY_WRITE_INDIVIDUAL = "memory.write.individual"
    MEMORY_PROPOSE_COLLECTIVE = "memory.propose.collective"
    AGENTS_CONSULT = "agents.consult"
    ACTIONS_PROPOSE = "actions.propose"
    SCRIPTS_DRAFT = "scripts.draft"
    # Élevées (octroi propriétaire uniquement, et l'action reste soumise
    # à approbation au cas par cas)
    EXEC_LAB = "exec.lab"
    OFFENSIVE_LAB = "offensive.lab"
    NETWORK_EXTERNAL = "network.external"
    COMMS_EXTERNAL = "comms.external"
    DEPLOY = "deploy"
    SPEND = "spend"


SAFE_DEFAULT: frozenset[str] = frozenset({
    Permission.MEMORY_READ.value,
    Permission.MEMORY_WRITE_INDIVIDUAL.value,
    Permission.MEMORY_PROPOSE_COLLECTIVE.value,
    Permission.AGENTS_CONSULT.value,
    Permission.ACTIONS_PROPOSE.value,
    Permission.SCRIPTS_DRAFT.value,
})

ELEVATED: frozenset[str] = frozenset(p.value for p in Permission) - SAFE_DEFAULT
ALL_PERMISSIONS: frozenset[str] = frozenset(p.value for p in Permission)


def sanitize_new_agent_permissions(requested: list[str] | None) -> list[str]:
    """Un nouvel agent ne reçoit JAMAIS de permission élevée automatiquement."""
    if not requested:
        return sorted(SAFE_DEFAULT)
    return sorted(set(requested) & SAFE_DEFAULT) or sorted(SAFE_DEFAULT)


class PermissionDenied(PermissionError):
    pass
