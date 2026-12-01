"""Schéma de persistance (SQLAlchemy Core) — PostgreSQL+pgvector ou SQLite.

PostgreSQL + pgvector est la cible de production (HP). SQLite sert aux
tests et au mode démonstration ; la recherche vectorielle y est calculée
en Python (même API, performances moindres).
"""
from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event,
    text,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool
from sqlalchemy.types import TypeDecorator

EMBEDDING_DIM = 768
log = logging.getLogger("aiorg.db")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EmbeddingType(TypeDecorator):
    """Vecteur pgvector sous PostgreSQL, JSON (liste de floats) ailleurs."""

    impl = JSON
    cache_ok = True

    def __init__(self, dim: int = EMBEDDING_DIM):
        super().__init__()
        self.dim = dim

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(self.dim))
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return [float(x) for x in value]

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, str):
            return json.loads(value)
        return [float(x) for x in value]


class UTCDateTime(TypeDecorator):
    """Datetime toujours restitué avec fuseau UTC (SQLite perd le tzinfo)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


metadata = MetaData()

agents = Table(
    "agents", metadata,
    Column("id", String(64), primary_key=True),
    Column("name", String(200), nullable=False),
    Column("department", String(64), nullable=False, default="general"),
    Column("role", Text, nullable=False, default=""),
    Column("system_prompt", Text, nullable=False),
    Column("aliases", JSON, nullable=False, default=list),
    Column("skills", JSON, nullable=False, default=list),
    Column("model_profile", String(64), nullable=False, default="analysis"),
    Column("allow_escalation", Boolean, nullable=False, default=True),
    Column("permissions", JSON, nullable=False, default=list),
    Column("enabled", Boolean, nullable=False, default=True),
    Column("builtin", Boolean, nullable=False, default=False),
    Column("version", Integer, nullable=False, default=1),
    Column("created_by", String(64), nullable=False, default="system"),
    Column("created_at", UTCDateTime, nullable=False, default=utcnow),
    Column("updated_at", UTCDateTime, nullable=False, default=utcnow),
)

missions = Table(
    "missions", metadata,
    Column("id", String(32), primary_key=True),
    Column("title", String(300), nullable=False),
    Column("request", Text, nullable=False),
    Column("status", String(32), nullable=False, default="pending"),
    Column("mode", String(32), nullable=False, default="auto"),
    Column("local_only", Boolean, nullable=False, default=False),
    Column("plan", JSON, nullable=True),
    Column("report", Text, nullable=True),
    Column("result", JSON, nullable=True),
    Column("usage", JSON, nullable=True),
    Column("error", Text, nullable=True),
    Column("created_by", String(64), nullable=False, default="owner"),
    Column("created_at", UTCDateTime, nullable=False, default=utcnow),
    Column("updated_at", UTCDateTime, nullable=False, default=utcnow),
)

messages = Table(
    "messages", metadata,
    Column("id", String(40), primary_key=True),
    Column("mission_id", String(32), nullable=False, index=True),
    Column("thread_id", String(40), nullable=True, index=True),
    Column("round", Integer, nullable=False, default=0),
    Column("sender", String(64), nullable=False),
    Column("recipient", String(64), nullable=False),
    Column("type", String(32), nullable=False),
    Column("content", Text, nullable=False),
    Column("payload", JSON, nullable=True),
    Column("in_reply_to", String(40), nullable=True),
    Column("model", String(120), nullable=True),
    Column("tokens_in", Integer, nullable=False, default=0),
    Column("tokens_out", Integer, nullable=False, default=0),
    Column("cost_usd", Float, nullable=False, default=0.0),
    Column("created_at", UTCDateTime, nullable=False, default=utcnow),
)

memories = Table(
    "memories", metadata,
    Column("id", String(32), primary_key=True),
    Column("scope", String(16), nullable=False, index=True),  # individual | collective
    Column("agent_id", String(64), nullable=True, index=True),
    Column("kind", String(32), nullable=False),
    Column("title", String(300), nullable=False, default=""),
    Column("content", Text, nullable=False),
    Column("tags", JSON, nullable=False, default=list),
    Column("mission_id", String(32), nullable=True),
    Column("validated", Boolean, nullable=False, default=False),
    Column("embedding", EmbeddingType(EMBEDDING_DIM), nullable=True),
    Column("embedding_model", String(120), nullable=True),
    Column("created_at", UTCDateTime, nullable=False, default=utcnow),
)

approvals = Table(
    "approvals", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("mission_id", String(32), nullable=True, index=True),
    Column("agent_id", String(64), nullable=False),
    Column("action_type", String(64), nullable=False),
    Column("action", JSON, nullable=False),
    Column("risk", String(16), nullable=False),
    Column("reasons", JSON, nullable=False, default=list),
    Column("status", String(16), nullable=False, default="pending", index=True),
    Column("code", String(32), nullable=False),
    Column("requested_at", UTCDateTime, nullable=False, default=utcnow),
    Column("expires_at", UTCDateTime, nullable=False),
    Column("decided_at", UTCDateTime, nullable=True),
    Column("decided_by", String(64), nullable=True),
    Column("result", JSON, nullable=True),
    # Cycle d'exécution (v0.4.0) : empreinte de l'action présentée et état d'exécution idempotent.
    Column("action_hash", String(64), nullable=True),
    Column("exec_status", String(16), nullable=True, index=True),
    Column("exec_attempts", Integer, nullable=False, default=0),
    Column("exec_started_at", UTCDateTime, nullable=True),
    Column("exec_finished_at", UTCDateTime, nullable=True),
)

usage = Table(
    "usage", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", UTCDateTime, nullable=False, default=utcnow, index=True),
    Column("mission_id", String(32), nullable=True),
    Column("agent_id", String(64), nullable=True),
    Column("provider", String(32), nullable=False),
    Column("model", String(120), nullable=False),
    Column("tokens_in", Integer, nullable=False, default=0),
    Column("tokens_out", Integer, nullable=False, default=0),
    Column("cost_usd", Float, nullable=False, default=0.0),
)

audit_log = Table(
    "audit_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", UTCDateTime, nullable=False, default=utcnow),
    Column("actor", String(80), nullable=False),
    Column("event", String(80), nullable=False),
    Column("details", JSON, nullable=False, default=dict),
    Column("prev_hash", String(64), nullable=False),
    Column("hash", String(64), nullable=False),
)

system_state = Table(
    "system_state", metadata,
    Column("key", String(64), primary_key=True),
    Column("value", JSON, nullable=True),
    Column("updated_at", UTCDateTime, nullable=False, default=utcnow),
)


class Database:
    """Accès base de données thread-safe (moteur SQLAlchemy partagé)."""

    def __init__(self, url: str):
        self.url = url
        self.write_lock = threading.RLock()
        kwargs: dict[str, Any] = {"future": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if url in ("sqlite://", "sqlite:///:memory:"):
                kwargs["poolclass"] = StaticPool
            else:
                path = url.split("sqlite:///", 1)[-1]
                Path(path).parent.mkdir(parents=True, exist_ok=True)
        else:
            kwargs["pool_pre_ping"] = True
            kwargs["pool_size"] = 5
        self.engine: Engine = create_engine(url, **kwargs)
        if self.is_sqlite:
            @event.listens_for(self.engine, "connect")
            def _sqlite_pragmas(dbapi_conn, _):  # pragma: no cover - trivial
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()

    # --- accès sérialisé ------------------------------------------------------
    # SQLite (fichier ou mémoire) n'accepte qu'un écrivain et, en mémoire,
    # partage une connexion unique : tout accès y est sérialisé. PostgreSQL
    # gère la concurrence nativement (verrou uniquement sur les écritures).
    @contextmanager
    def connect(self):
        if self.is_sqlite:
            with self.write_lock, self.engine.connect() as conn:
                yield conn
        else:
            with self.engine.connect() as conn:
                yield conn

    @contextmanager
    def begin(self):
        with self.write_lock, self.engine.begin() as conn:
            yield conn

    @property
    def is_postgres(self) -> bool:
        return self.engine.dialect.name == "postgresql"

    @property
    def is_sqlite(self) -> bool:
        return self.engine.dialect.name == "sqlite"

    def init_schema(self) -> None:
        with self.engine.begin() as conn:
            if self.is_postgres:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            metadata.create_all(conn)
            self._add_missing_columns(conn)
            if self.is_postgres:
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_memories_embedding_hnsw "
                    "ON memories USING hnsw (embedding vector_cosine_ops)"
                ))

    @staticmethod
    def _add_missing_columns(conn) -> None:
        """Migration additive : ajoute les colonnes nullables/par défaut absentes d'une base existante
        (create_all ne modifie pas une table existante). Jamais de suppression ni de réécriture."""
        insp = sa_inspect(conn)
        for table in metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            present = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in present:
                    continue
                ddl = f"ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(dialect=conn.dialect)}"
                if not col.nullable and col.default is not None and not callable(col.default.arg):
                    ddl += f" NOT NULL DEFAULT {col.default.arg!r}"
                conn.execute(text(ddl))
                log.info("migration : colonne %s.%s ajoutée", table.name, col.name)

    def ping(self) -> bool:
        try:
            with self.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    # --- Etat système (killswitch, etc.) --------------------------------
    def get_state(self, key: str, default: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute(
                system_state.select().where(system_state.c.key == key)
            ).mappings().first()
        return default if row is None else row["value"]

    def set_state(self, key: str, value: Any) -> None:
        with self.begin() as conn:
            exists = conn.execute(
                system_state.select().where(system_state.c.key == key)
            ).first()
            if exists:
                conn.execute(
                    system_state.update().where(system_state.c.key == key)
                    .values(value=value, updated_at=utcnow())
                )
            else:
                conn.execute(system_state.insert().values(key=key, value=value, updated_at=utcnow()))
