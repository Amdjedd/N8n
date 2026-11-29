"""Bus de messages inter-agents (persisté, borné, traçable).

Chaque message est une enveloppe typée (MessageType) enregistrée en base :
la conversation complète d'une mission est rejouable et auditable.
Le bus applique la limite de messages de la mission et vérifie l'arrêt
(mission stoppée, arrêt d'urgence) avant chaque envoi.
"""
from __future__ import annotations

import itertools
import threading
import time
from typing import Any, Callable

from sqlalchemy import select

from ..budget import MissionBudget, MissionStopped
from ..db import Database, messages, utcnow
from ..models import MessageType
from ..utils.text import truncate

Listener = Callable[[dict[str, Any]], None]
_SEQ = itertools.count()
_SEQ_LOCK = threading.Lock()


def ordered_id() -> str:
    """Identifiant ordonné dans le temps (tri lexicographique = ordre d'envoi)."""
    with _SEQ_LOCK:
        return f"msg{time.time_ns():016x}{next(_SEQ) % 65536:04x}"


class MessageBus:
    def __init__(self, db: Database):
        self.db = db
        self._listeners: list[Listener] = []
        self._stopped: set[str] = set()
        self._lock = threading.Lock()

    # -- contrôle ---------------------------------------------------------------
    def stop(self, mission_id: str) -> None:
        with self._lock:
            self._stopped.add(mission_id)

    def is_stopped(self, mission_id: str) -> bool:
        with self._lock:
            if mission_id in self._stopped:
                return True
        return bool(self.db.get_state("killswitch", False))

    def ensure_active(self, mission_id: str) -> None:
        if self.is_stopped(mission_id):
            raise MissionStopped(mission_id)

    def on_message(self, listener: Listener) -> None:
        self._listeners.append(listener)

    # -- envoi ------------------------------------------------------------------
    def send(self, mission_id: str, sender: str, recipient: str, mtype: MessageType, content: str,
             payload: dict[str, Any] | None = None, in_reply_to: str | None = None,
             thread_id: str | None = None, round_no: int = 0, budget: MissionBudget | None = None,
             model: str | None = None, tokens_in: int = 0, tokens_out: int = 0,
             cost_usd: float = 0.0) -> dict[str, Any]:
        self.ensure_active(mission_id)
        if budget:
            budget.check("message")
            budget.record_message()
        msg = {
            "id": ordered_id(),
            "mission_id": mission_id,
            "thread_id": thread_id,
            "round": round_no,
            "sender": sender,
            "recipient": recipient,
            "type": mtype.value,
            "content": truncate(content, 20000),
            "payload": payload,
            "in_reply_to": in_reply_to,
            "model": model,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost_usd": cost_usd,
            "created_at": utcnow(),
        }
        with self.db.begin() as conn:
            conn.execute(messages.insert().values(**msg))
        for listener in list(self._listeners):
            try:
                listener(msg)
            except Exception:  # noqa: BLE001
                pass
        return msg

    # -- lecture ----------------------------------------------------------------
    def history(self, mission_id: str, limit: int | None = None, types: list[str] | None = None,
                participant: str | None = None) -> list[dict[str, Any]]:
        q = select(messages).where(messages.c.mission_id == mission_id)
        if types:
            q = q.where(messages.c.type.in_(types))
        if participant:
            q = q.where((messages.c.sender == participant) | (messages.c.recipient == participant))
        q = q.order_by(messages.c.id)
        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute(q).mappings().all()]
        return rows[-limit:] if limit else rows

    def thread_digest(self, mission_id: str, participant: str, limit: int = 6,
                      chars_budget: int = 4000) -> str:
        """Extrait compact des derniers échanges impliquant un agent."""
        rows = self.history(mission_id, limit=limit, participant=participant)
        out, used = [], 0
        for r in reversed(rows):
            line = f"[{r['type']}] {r['sender']} -> {r['recipient']}: {truncate(r['content'], 700)}"
            if used + len(line) > chars_budget:
                break
            out.append(line)
            used += len(line)
        return "\n".join(reversed(out))
