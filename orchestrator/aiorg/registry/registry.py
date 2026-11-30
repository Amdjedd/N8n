"""Registre des agents (source de vérité : base de données).

- Les agents "builtin" sont chargés depuis agents/*.yaml (seed idempotent :
  mise à jour uniquement si la version YAML est supérieure).
- Les agents dynamiques sont créés via la fabrique (factory.py) ou
  l'activation du catalogue.
- Toute modification de permissions exige un acteur 'owner' : un agent ne
  peut jamais s'octroyer (ni octroyer) de permission.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select

from ..approval.permissions import (ALL_PERMISSIONS, ELEVATED, PermissionDenied,
                                    sanitize_new_agent_permissions)
from ..audit import AuditLog
from ..db import Database, agents, utcnow
from ..events import EventBus
from ..models import Actor, AgentSpec

log = logging.getLogger("aiorg.registry")
PROTECTED = {"manager", "verifier"}
# Agents système : jamais planifiés comme spécialistes ni consultables par les autres agents.
SYSTEM_AGENTS = frozenset({"manager", "verifier"})
# Agents d'analyse pure : AUCUNE permission élevée, même sur demande du propriétaire (ADR-018).
ANALYSIS_ONLY = frozenset({"verifier"})
EDITABLE_FIELDS = {"name", "department", "role", "system_prompt", "aliases", "skills",
                   "model_profile", "allow_escalation"}


class RegistryError(Exception):
    pass


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


class AgentRegistry:
    def __init__(self, db: Database, audit: AuditLog, events: EventBus | None = None,
                 valid_profiles: set[str] | None = None):
        self.db = db
        self.audit = audit
        self.events = events
        self.valid_profiles = valid_profiles or set()

    # -- lecture -------------------------------------------------------------------
    def _row_to_spec(self, row: Any) -> AgentSpec:
        d = dict(row)
        d.pop("created_at", None)
        d.pop("updated_at", None)
        return AgentSpec(**d)

    def get(self, agent_id: str) -> AgentSpec | None:
        with self.db.connect() as conn:
            row = conn.execute(select(agents).where(agents.c.id == agent_id)).mappings().first()
        return self._row_to_spec(row) if row else None

    def list(self, enabled_only: bool = False, department: str | None = None,
             include_manager: bool = True) -> list[AgentSpec]:
        q = select(agents).order_by(agents.c.department, agents.c.id)
        if enabled_only:
            q = q.where(agents.c.enabled.is_(True))
        if department:
            q = q.where(agents.c.department == department)
        with self.db.connect() as conn:
            specs = [self._row_to_spec(r) for r in conn.execute(q).mappings().all()]
        if not include_manager:
            specs = [s for s in specs if s.id != "manager"]
        return specs

    def specialists(self) -> list[AgentSpec]:
        """Spécialistes planifiables : agents actifs hors agents système (Manager, vérificateur)."""
        return [s for s in self.list(enabled_only=True) if s.id not in SYSTEM_AGENTS]

    def resolve(self, name: str) -> AgentSpec | None:
        """Résout un identifiant, un nom ou un alias ("réseau" -> network-expert)."""
        key = _fold(name)
        if not key:
            return None
        specs = self.list(enabled_only=True)
        for s in specs:
            if key == s.id or key == _fold(s.name):
                return s
        for s in specs:
            if key in {_fold(a) for a in s.aliases}:
                return s
        for s in specs:
            if any(key == w for w in _fold(s.name).split()) or key in s.id.split("-"):
                return s
        return None

    def score(self, spec: AgentSpec, text: str) -> int:
        t = _fold(text)
        score = 0
        for alias in spec.aliases:
            a = _fold(alias)
            if a and re.search(rf"\b{re.escape(a)}\b", t):
                score += 3
        for skill in spec.skills:
            for word in re.findall(r"[a-z0-9/\.]{4,}", _fold(skill)):
                if word in t:
                    score += 1
        return score

    def find_by_text(self, text: str, limit: int = 4) -> list[AgentSpec]:
        scored = [(self.score(s, text), s) for s in self.specialists()]
        scored = [x for x in scored if x[0] > 0]
        scored.sort(key=lambda x: (-x[0], x[1].id))
        return [s for _, s in scored[:limit]]

    # -- écriture ----------------------------------------------------------------------
    def _validate_profile(self, profile: str) -> str:
        if self.valid_profiles and profile not in self.valid_profiles:
            return "analysis"
        return profile

    def create(self, spec: AgentSpec, actor: Actor) -> AgentSpec:
        if self.get(spec.id):
            raise RegistryError(f"l'agent '{spec.id}' existe déjà")
        spec = spec.model_copy(update={
            "permissions": sanitize_new_agent_permissions(spec.permissions),
            "model_profile": self._validate_profile(spec.model_profile),
            "builtin": False,
            "created_by": actor.label,
        })
        self._insert(spec)
        self.audit.record(actor.label, "agent.created", {"agent_id": spec.id, "permissions": spec.permissions})
        self._emit("agent.created", spec)
        return spec

    def _insert(self, spec: AgentSpec) -> None:
        now = utcnow()
        with self.db.begin() as conn:
            conn.execute(agents.insert().values(**spec.model_dump(), created_at=now, updated_at=now))

    def update(self, agent_id: str, changes: dict[str, Any], actor: Actor) -> AgentSpec:
        if actor.kind == "agent":
            raise PermissionDenied("un agent ne peut pas modifier le registre")
        spec = self.get(agent_id)
        if not spec:
            raise RegistryError(f"agent '{agent_id}' introuvable")
        if "permissions" in changes:
            raise PermissionDenied("utiliser set_permissions() (propriétaire uniquement)")
        unknown = set(changes) - EDITABLE_FIELDS
        if unknown:
            raise RegistryError(f"champs non modifiables : {sorted(unknown)}")
        if "model_profile" in changes:
            changes["model_profile"] = self._validate_profile(changes["model_profile"])
        new = spec.model_copy(update={**changes, "version": spec.version + 1})
        AgentSpec.model_validate(new.model_dump())
        with self.db.begin() as conn:
            conn.execute(agents.update().where(agents.c.id == agent_id).values(
                **{k: getattr(new, k) for k in changes}, version=new.version, updated_at=utcnow()))
        self.audit.record(actor.label, "agent.updated", {"agent_id": agent_id, "fields": sorted(changes)})
        self._emit("agent.updated", new)
        return new

    def set_permissions(self, agent_id: str, permissions: list[str], actor: Actor) -> AgentSpec:
        """Octroi/retrait de permissions : PROPRIÉTAIRE UNIQUEMENT."""
        if actor.kind != "owner":
            self.audit.record(actor.label, "agent.permissions.forbidden", {"agent_id": agent_id})
            raise PermissionDenied("seul le propriétaire peut modifier des permissions")
        unknown = set(permissions) - ALL_PERMISSIONS
        if unknown:
            raise RegistryError(f"permissions inconnues : {sorted(unknown)}")
        if agent_id in ANALYSIS_ONLY and set(permissions) & ELEVATED:
            self.audit.record(actor.label, "agent.permissions.forbidden",
                              {"agent_id": agent_id, "reason": "agent d'analyse uniquement",
                               "requested": sorted(set(permissions) & ELEVATED)})
            raise PermissionDenied(f"'{agent_id}' est un agent d'analyse : aucune permission élevée possible")
        spec = self.get(agent_id)
        if not spec:
            raise RegistryError(f"agent '{agent_id}' introuvable")
        with self.db.begin() as conn:
            conn.execute(agents.update().where(agents.c.id == agent_id).values(
                permissions=sorted(set(permissions)), version=spec.version + 1, updated_at=utcnow()))
        self.audit.record(actor.label, "agent.permissions.changed",
                          {"agent_id": agent_id, "before": spec.permissions, "after": sorted(set(permissions))})
        return self.get(agent_id)  # type: ignore[return-value]

    def set_enabled(self, agent_id: str, enabled: bool, actor: Actor) -> AgentSpec:
        if actor.kind == "agent":
            raise PermissionDenied("un agent ne peut pas activer/désactiver un agent")
        if agent_id in PROTECTED and not enabled:
            raise RegistryError(f"l'agent système '{agent_id}' ne peut pas être désactivé"
                                + (" (vérification : config/limits.yaml → verification.enabled)"
                                   if agent_id == "verifier" else ""))
        if not self.get(agent_id):
            raise RegistryError(f"agent '{agent_id}' introuvable")
        with self.db.begin() as conn:
            conn.execute(agents.update().where(agents.c.id == agent_id).values(
                enabled=enabled, updated_at=utcnow()))
        self.audit.record(actor.label, "agent.enabled" if enabled else "agent.disabled", {"agent_id": agent_id})
        return self.get(agent_id)  # type: ignore[return-value]

    def delete(self, agent_id: str, actor: Actor) -> None:
        if actor.kind != "owner":
            raise PermissionDenied("seul le propriétaire peut supprimer un agent")
        if agent_id in PROTECTED:
            raise RegistryError(f"l'agent système '{agent_id}' ne peut pas être supprimé")
        if not self.get(agent_id):
            raise RegistryError(f"agent '{agent_id}' introuvable")
        with self.db.begin() as conn:
            conn.execute(agents.delete().where(agents.c.id == agent_id))
        self.audit.record(actor.label, "agent.deleted", {"agent_id": agent_id})

    # -- seed YAML -------------------------------------------------------------------------
    def seed_from_dir(self, agents_dir: Path) -> list[str]:
        """Charge les agents builtin (*.yaml hors catalog/templates). Idempotent."""
        loaded: list[str] = []
        for path in sorted(agents_dir.rglob("*.yaml")):
            if path.name == "catalog.yaml" or "templates" in path.parts:
                continue
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if "id" not in data:
                continue
            data.setdefault("permissions", [])
            spec = AgentSpec(**{**data, "builtin": True, "created_by": "system"})
            # Les permissions YAML builtin sont elles aussi bornées au jeu sûr :
            # tout octroi élevé passe par set_permissions() (propriétaire).
            spec = spec.model_copy(update={"permissions": sanitize_new_agent_permissions(spec.permissions),
                                           "model_profile": self._validate_profile(spec.model_profile)})
            existing = self.get(spec.id)
            if existing is None:
                self._insert(spec)
                self.audit.record("system", "agent.seeded", {"agent_id": spec.id, "version": spec.version})
                loaded.append(spec.id)
            elif existing.builtin and spec.version > existing.version:
                fields = EDITABLE_FIELDS
                with self.db.begin() as conn:
                    conn.execute(agents.update().where(agents.c.id == spec.id).values(
                        **{k: getattr(spec, k) for k in fields}, version=spec.version, updated_at=utcnow()))
                self.audit.record("system", "agent.upgraded", {"agent_id": spec.id, "version": spec.version})
                loaded.append(spec.id)
        return loaded

    # -- export ---------------------------------------------------------------------------
    def export_yaml(self, agent_id: str) -> str:
        spec = self.get(agent_id)
        if not spec:
            raise RegistryError(f"agent '{agent_id}' introuvable")
        return yaml.safe_dump(spec.model_dump(), allow_unicode=True, sort_keys=False)

    def _emit(self, topic: str, spec: AgentSpec) -> None:
        if self.events:
            self.events.publish(topic, {"agent_id": spec.id, "name": spec.name})
