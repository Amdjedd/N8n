"""Bot Telegram : interface principale du propriétaire.

Sécurité :
  - seuls les identifiants listés dans TELEGRAM_ALLOWED_USER_IDS sont
    servis, et uniquement en conversation privée ; tout autre message est
    ignoré silencieusement et journalisé (audit) ;
  - mode polling (défaut) : connexions SORTANTES HTTPS uniquement, aucun
    port entrant à exposer ;
  - mode webhook : le secret X-Telegram-Bot-Api-Secret-Token est vérifié
    (comparaison à temps constant) par l'API.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from ...commands import CommandService, Reply, approval_buttons, format_approval
from ...events import EventBus
from ...models import Actor
from ...audit import AuditLog
from ...utils.text import truncate
from .client import TelegramClient

log = logging.getLogger("aiorg.telegram")

BOT_COMMANDS = [
    ("mission", "Lancer une mission"), ("consult", "Consulter un spécialiste"),
    ("debate", "Faire débattre des spécialistes"), ("agents", "Agents disponibles"),
    ("create", "Créer un spécialiste"), ("status", "État des missions"),
    ("pending", "Approbations en attente"), ("approve", "Approuver"), ("reject", "Rejeter"),
    ("stop", "Arrêter une mission"), ("killswitch", "ARRÊT D'URGENCE"), ("resume", "Reprise"),
    ("budget", "Coûts"), ("reference", "Référentiel validé du vérificateur"),
    ("health", "État des services"), ("help", "Aide"),
]


class TelegramBot:
    def __init__(self, client: TelegramClient, commands: CommandService, allowed_ids: list[int],
                 audit: AuditLog, events: EventBus | None = None):
        self.client = client
        self.commands = commands
        self.allowed = set(allowed_ids)
        self.audit = audit
        self._stop = threading.Event()
        self._offset: int | None = None
        if events:
            events.subscribe("approval.requested", self._on_approval)
            events.subscribe("mission.completed", self._on_mission_completed)
            events.subscribe("mission.failed", self._on_mission_failed)
            events.subscribe("action.result", self._on_action_result)
            events.subscribe("owner.notify", self._on_owner_notify)

    # -- autorisation -------------------------------------------------------------
    def authorized(self, user_id: int | None, chat: dict[str, Any] | None) -> bool:
        return bool(user_id in self.allowed and chat and chat.get("type") == "private")

    # -- envoi ----------------------------------------------------------------------
    def notify(self, text: str, buttons=None) -> None:
        for uid in self.allowed:  # chat privé : chat_id == user_id
            try:
                self.client.send_message(uid, text, buttons)
            except Exception as exc:  # noqa: BLE001
                log.warning("notification Telegram impossible: %s", exc)

    def _send_reply(self, chat_id: int, reply: Reply) -> None:
        self.client.send_message(chat_id, reply.text, reply.buttons or None)
        if reply.document:
            try:
                self.client.send_document(chat_id, reply.document[0], reply.document[1])
            except Exception as exc:  # noqa: BLE001
                log.warning("envoi document impossible: %s", exc)

    # -- traitement des mises à jour ----------------------------------------------------
    def handle_update(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            return self._handle_callback(update["callback_query"])
        msg = update.get("message") or {}
        user = msg.get("from") or {}
        chat = msg.get("chat") or {}
        text = msg.get("text")
        if not self.authorized(user.get("id"), chat):
            self.audit.record("telegram", "telegram.unauthorized",
                              {"user_id": user.get("id"), "chat_type": chat.get("type")})
            return
        if not text:
            self.client.send_message(chat["id"], "Seuls les messages texte sont pris en charge.")
            return
        actor = Actor.owner(f"tg:{user['id']}")
        reply = self.commands.handle(text, actor)
        self._send_reply(chat["id"], reply)

    def _handle_callback(self, cq: dict[str, Any]) -> None:
        user = cq.get("from") or {}
        message = cq.get("message") or {}
        chat = message.get("chat") or {}
        if not self.authorized(user.get("id"), chat):
            self.audit.record("telegram", "telegram.unauthorized_callback", {"user_id": user.get("id")})
            return
        data = cq.get("data", "")
        actor = Actor.owner(f"tg:{user['id']}")
        parts = data.split(":")
        if parts[0] == "apr" and len(parts) == 3:
            reply = self.commands.handle(f"/approve {parts[1]} {parts[2]}", actor)
        elif parts[0] == "rej" and len(parts) == 2:
            reply = self.commands.handle(f"/reject {parts[1]}", actor)
        else:
            reply = Reply("Action inconnue.")
        self.client.answer_callback(cq.get("id", ""), truncate(reply.text, 150))
        if message.get("message_id"):
            self.client.edit_reply_markup(chat["id"], message["message_id"])
        self._send_reply(chat["id"], reply)

    # -- notifications d'événements ----------------------------------------------------------
    def _on_approval(self, topic: str, item: dict[str, Any]) -> None:
        self.notify(format_approval(item), approval_buttons(item))

    def _on_mission_completed(self, topic: str, p: dict[str, Any]) -> None:
        icon = {"completed": "✅", "awaiting_approval": "🔐", "partial": "⚠"}.get(p.get("status"), "•")
        text = (f"{icon} Mission {p['mission_id']} terminée ({p.get('status')})\n{truncate(p.get('title', ''), 120)}\n\n"
                f"{truncate(p.get('summary', ''), 1500)}\n\nRapport complet : /report {p['mission_id']}")
        self.notify(text)

    def _on_mission_failed(self, topic: str, p: dict[str, Any]) -> None:
        self.notify(f"❌ Mission {p['mission_id']} en échec : {truncate(p.get('error', ''), 300)}")

    def _on_action_result(self, topic: str, p: dict[str, Any]) -> None:
        self.notify(f"⚙ Résultat de l'action #{p['approval_id']} : {truncate(str(p.get('result')), 800)}")

    def _on_owner_notify(self, topic: str, p: dict[str, Any]) -> None:
        self.notify(f"📣 [{p.get('source', 'n8n')}] {p.get('text', '')}")

    # -- boucle de polling ---------------------------------------------------------------------
    def setup(self) -> None:
        try:
            self.client.delete_webhook()  # polling et webhook sont exclusifs
            self.client.set_commands(BOT_COMMANDS)
        except Exception as exc:  # noqa: BLE001
            log.warning("initialisation Telegram partielle: %s", exc)

    def poll_forever(self) -> None:
        self.setup()
        backoff = 1.0
        log.info("Telegram : long polling démarré")
        while not self._stop.is_set():
            try:
                updates = self.client.get_updates(self._offset, timeout=30)
                backoff = 1.0
                for u in updates:
                    self._offset = int(u["update_id"]) + 1
                    try:
                        self.handle_update(u)
                    except Exception:  # noqa: BLE001
                        log.exception("traitement de mise à jour en échec")
            except Exception as exc:  # noqa: BLE001
                log.warning("polling Telegram : %s (nouvel essai dans %.0fs)", exc, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60)

    def start_background(self) -> threading.Thread:
        t = threading.Thread(target=self.poll_forever, name="telegram-poll", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()


def wait_forever() -> None:  # pragma: no cover
    while True:
        time.sleep(3600)
