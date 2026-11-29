"""Mémoire à deux niveaux.

Individuelle (scope=individual, agent_id renseigné) : historique,
missions, analyses, compétences, décisions de l'agent.
Collective (scope=collective) : documentation, résultats VALIDÉS,
historique des projets, procédures, décisions communes.

Règle d'économie : on n'injecte jamais l'historique complet dans un
prompt ; `context_for()` sélectionne les k souvenirs les plus pertinents
sous un budget de caractères.
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import Float, and_, select, text

from ..audit import AuditLog
from ..db import Database, memories, utcnow
from ..models import Actor, new_id
from ..utils.text import truncate
from .embeddings import Embedder, cosine

log = logging.getLogger("aiorg.memory")

INDIVIDUAL_KINDS = {"history", "mission", "analysis", "skill", "decision"}
COLLECTIVE_KINDS = {"documentation", "validated_result", "project", "procedure", "decision",
                    "knowledge", "mission_report"}


class MemoryStore:
    def __init__(self, db: Database, embedder: Embedder, audit: AuditLog | None = None,
                 scan_limit: int = 2000):
        self.db = db
        self.embedder = embedder
        self.audit = audit
        self.scan_limit = scan_limit

    # -- écriture ------------------------------------------------------------------
    def add(self, scope: str, kind: str, content: str, agent_id: str | None = None,
            title: str = "", tags: list[str] | None = None, mission_id: str | None = None,
            validated: bool = False) -> str:
        if scope not in ("individual", "collective"):
            raise ValueError("scope invalide")
        if scope == "individual" and not agent_id:
            raise ValueError("une mémoire individuelle exige agent_id")
        content = truncate(content, 20000)
        vec = self.embedder.embed([f"{title}\n{content}"])[0]
        mid = new_id("m")
        with self.db.begin() as conn:
            conn.execute(memories.insert().values(
                id=mid, scope=scope, agent_id=agent_id if scope == "individual" else agent_id,
                kind=kind, title=truncate(title, 290, ""), content=content, tags=tags or [],
                mission_id=mission_id, validated=validated, embedding=vec,
                embedding_model=self.embedder.model_name, created_at=utcnow(),
            ))
        return mid

    def validate(self, memory_id: str, actor: Actor) -> None:
        """Validation d'un résultat collectif : propriétaire uniquement."""
        if actor.kind != "owner":
            raise PermissionError("seul le propriétaire valide la mémoire collective")
        with self.db.begin() as conn:
            conn.execute(memories.update().where(memories.c.id == memory_id).values(validated=True))
        if self.audit:
            self.audit.record(actor.label, "memory.validated", {"memory_id": memory_id})

    def forget(self, memory_id: str, actor: Actor) -> None:
        if actor.kind != "owner":
            raise PermissionError("seul le propriétaire supprime des souvenirs")
        with self.db.begin() as conn:
            conn.execute(memories.delete().where(memories.c.id == memory_id))
        if self.audit:
            self.audit.record(actor.label, "memory.deleted", {"memory_id": memory_id})

    # -- lecture -------------------------------------------------------------------
    def get(self, memory_id: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute(select(memories).where(memories.c.id == memory_id)).mappings().first()
        return dict(row) if row else None

    def search(self, query: str, scope: str | None = None, agent_id: str | None = None, k: int = 5,
               kinds: set[str] | None = None, validated_only: bool = False) -> list[dict[str, Any]]:
        qvec = self.embedder.embed([query])[0]
        conds = [memories.c.embedding_model == self.embedder.model_name]
        if scope:
            conds.append(memories.c.scope == scope)
        if agent_id:
            conds.append(memories.c.agent_id == agent_id)
        if kinds:
            conds.append(memories.c.kind.in_(sorted(kinds)))
        if validated_only:
            conds.append(memories.c.validated.is_(True))
        cols = [memories.c.id, memories.c.scope, memories.c.agent_id, memories.c.kind, memories.c.title,
                memories.c.content, memories.c.validated, memories.c.mission_id, memories.c.created_at]
        if self.db.is_postgres:
            dist = memories.c.embedding.op("<=>", return_type=Float)(qvec)  # distance cosinus pgvector
            q = select(*cols, (1 - dist).label("score")).where(and_(*conds)).order_by(dist).limit(k)
            with self.db.connect() as conn:
                return [dict(r) for r in conn.execute(q).mappings().all()]
        q = (select(*cols, memories.c.embedding).where(and_(*conds))
             .order_by(memories.c.created_at.desc()).limit(self.scan_limit))
        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute(q).mappings().all()]
        for r in rows:
            r["score"] = cosine(qvec, r.pop("embedding") or [])
        rows.sort(key=lambda r: r["score"], reverse=True)
        return rows[:k]

    def recent(self, scope: str | None = None, agent_id: str | None = None, limit: int = 20):
        q = select(memories.c.id, memories.c.scope, memories.c.agent_id, memories.c.kind,
                   memories.c.title, memories.c.validated, memories.c.created_at)
        if scope:
            q = q.where(memories.c.scope == scope)
        if agent_id:
            q = q.where(memories.c.agent_id == agent_id)
        q = q.order_by(memories.c.created_at.desc()).limit(limit)
        with self.db.connect() as conn:
            return [dict(r) for r in conn.execute(q).mappings().all()]

    def stats(self) -> dict[str, int]:
        with self.db.connect() as conn:
            rows = conn.execute(text(
                "SELECT scope, COUNT(*) AS n FROM memories GROUP BY scope")).mappings().all()
        return {r["scope"]: int(r["n"]) for r in rows}

    # -- contexte pour prompt -------------------------------------------------------
    def context_for(self, agent_id: str, query: str, k_individual: int = 3, k_collective: int = 3,
                    chars_budget: int = 3000, min_score: float = 0.15) -> str:
        items: list[str] = []
        try:
            ind = self.search(query, scope="individual", agent_id=agent_id, k=k_individual)
            col = self.search(query, scope="collective", k=k_collective * 2)
        except Exception:  # noqa: BLE001 - la mémoire ne doit jamais bloquer
            log.exception("recherche mémoire impossible")
            return ""
        # Les résultats validés passent en premier dans la mémoire collective
        col.sort(key=lambda r: (not r["validated"], -r["score"]))
        col = col[:k_collective]
        for r in ind:
            if r["score"] >= min_score:
                items.append(f"[mémoire perso · {r['kind']}] {r['title']}: {truncate(r['content'], 600)}")
        for r in col:
            if r["score"] >= min_score:
                tag = "validé" if r["validated"] else "non validé"
                items.append(f"[mémoire collective · {r['kind']} · {tag}] {r['title']}: "
                             f"{truncate(r['content'], 600)}")
        out, used = [], 0
        for it in items:
            if used + len(it) > chars_budget:
                break
            out.append(it)
            used += len(it)
        return "\n".join(out)
