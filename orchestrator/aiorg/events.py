"""Bus d'événements interne (pub/sub synchrone, tolérant aux erreurs).

Découple le cœur (missions, approbations) des canaux de notification
(Telegram, journaux). Un abonné défaillant n'interrompt jamais le cœur.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from typing import Any, Callable

log = logging.getLogger("aiorg.events")
Handler = Callable[[str, dict[str, Any]], None]


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, list[Handler]] = defaultdict(list)
        self._lock = threading.Lock()

    def subscribe(self, topic: str, handler: Handler) -> None:
        """topic exact ou '*' pour tous les événements."""
        with self._lock:
            self._subs[topic].append(handler)

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        with self._lock:
            handlers = list(self._subs.get(topic, [])) + list(self._subs.get("*", []))
        for h in handlers:
            try:
                h(topic, payload)
            except Exception:  # noqa: BLE001 - isolation des abonnés
                log.exception("abonné en échec pour %s", topic)
