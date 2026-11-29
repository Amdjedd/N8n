"""Journal d'audit à chaînage de hachés (détection d'altération).

Chaque entrée contient hash = SHA-256(prev_hash | ts | actor | event | details).
`verify()` recalcule la chaîne : toute modification ou suppression d'une
entrée intermédiaire est détectée. Les secrets sont masqués avant écriture.
Une copie JSONL est écrite dans data/logs/audit.jsonl (si possible).
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import text

from .db import Database, audit_log, utcnow
from .utils.text import redact

log = logging.getLogger("aiorg.audit")
GENESIS = "0" * 64


def _canonical(details: Any) -> str:
    return json.dumps(details, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def compute_hash(prev_hash: str, ts_iso: str, actor: str, event: str, details: Any) -> str:
    payload = "|".join([prev_hash, ts_iso, actor, event, _canonical(details)])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, db: Database, jsonl_path: Path | None = None):
        self.db = db
        self.jsonl_path = jsonl_path

    def record(self, actor: str, event: str, details: dict[str, Any] | None = None) -> str:
        details = redact(details or {})
        with self.db.begin() as conn:
            if self.db.is_postgres:
                # Verrou transactionnel : chaîne cohérente même avec plusieurs processus
                conn.execute(text("SELECT pg_advisory_xact_lock(424242)"))
            last = conn.execute(
                audit_log.select().order_by(audit_log.c.id.desc()).limit(1)
            ).mappings().first()
            prev = last["hash"] if last else GENESIS
            ts = utcnow().replace(microsecond=0)
            h = compute_hash(prev, ts.isoformat(), actor, event, details)
            conn.execute(audit_log.insert().values(
                ts=ts, actor=actor, event=event, details=details, prev_hash=prev, hash=h,
            ))
        if self.jsonl_path:
            try:
                self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
                with self.jsonl_path.open("a", encoding="utf-8") as fh:
                    fh.write(_canonical({"ts": ts.isoformat(), "actor": actor, "event": event,
                                         "details": details, "hash": h}) + "\n")
            except OSError as exc:  # pragma: no cover - dépend du FS
                log.warning("audit jsonl indisponible: %s", exc)
        return h

    def verify(self) -> tuple[bool, int | None]:
        """Retourne (True, None) si la chaîne est intègre, sinon (False, id fautif)."""
        prev = GENESIS
        with self.db.connect() as conn:
            rows = conn.execute(audit_log.select().order_by(audit_log.c.id)).mappings()
            for row in rows:
                ts = row["ts"].replace(microsecond=0)
                expected = compute_hash(prev, ts.isoformat(), row["actor"], row["event"], row["details"])
                if row["prev_hash"] != prev or row["hash"] != expected:
                    return False, row["id"]
                prev = row["hash"]
        return True, None

    def tail(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                audit_log.select().order_by(audit_log.c.id.desc()).limit(limit)
            ).mappings().all()
        return [dict(r) for r in rows]
