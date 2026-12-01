"""Bot Telegram : interface principale du propriétaire.

Sécurité :
  - seuls les identifiants listés dans TELEGRAM_ALLOWED_USER_IDS sont
    servis, et uniquement en conversation privée ; tout autre message est
    ignoré silencieusement et journalisé (audit) ;
  - mode polling (défaut) : connexions SORTANTES HTTPS uniquement, aucun
    port entrant à exposer ;
  - mode webhook : le secret X-Telegram-Bot-Api-Secret-Token est vérifié
    (comparaison à temps constant) par l'API ;
  - boutons d'approbation liés à l'empreinte de l'action présentée : un bouton
    périmé (action modifiée, demande déjà décidée ou expirée) est refusé ;
  - redémarrage : le dernier update traité est persisté (pas de rejeu), les
    notifications non remises (Telegram injoignable) sont conservées et
    renvoyées à la reconnexion.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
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
    ("retry", "Reprendre une exécution bloquée"), ("lab", "État des VM du laboratoire"),
    ("observe", "Relevé Wazuh / OPNsense en lecture seule"),
    ("rerun", "Relancer une mission"), ("testapproval", "Test contrôlé du cycle d'approbation"),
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
        self.db = getattr(commands, "db", None)
        self._offset: int | None = self._state("telegram_offset", None)
        self._outbox_lock = threading.Lock()
        if events:
            events.subscribe("approval.requested", self._on_approval)
            events.subscribe("mission.completed", self._on_mission_completed)
            events.subscribe("mission.updated", self._on_mission_updated)
            events.subscribe("mission.failed", self._on_mission_failed)
            events.subscribe("action.result", self._on_action_result)
            events.subscribe("owner.notify", self._on_owner_notify)

    # -- autorisation -------------------------------------------------------------
    def authorized(self, user_id: int | None, chat: dict[str, Any] | None) -> bool:
        return bool(user_id in self.allowed and chat and chat.get("type") == "private")

    # -- état persistant (offset, file d'envoi) ----------------------------------------
    def _state(self, key: str, default: Any) -> Any:
        try:
            return self.db.get_state(key, default) if self.db else default
        except Exception:  # noqa: BLE001
            return default

    def _set_state(self, key: str, value: Any) -> None:
        try:
            if self.db:
                self.db.set_state(key, value)
        except Exception:  # noqa: BLE001
            log.warning("état Telegram %s non persisté", key)

    # -- envoi ----------------------------------------------------------------------
    def notify(self, text: str, buttons=None) -> None:
        for uid in self.allowed:  # chat privé : chat_id == user_id
            try:
                self.client.send_message(uid, text, buttons)
            except Exception as exc:  # noqa: BLE001
                log.warning("notification Telegram impossible (mise en file) : %s", exc)
                self._enqueue(uid, text, buttons)

    def _enqueue(self, uid: int, text: str, buttons) -> None:
        with self._outbox_lock:
            box = list(self._state("telegram_outbox", []) or [])
            box.append({"uid": uid, "text": text, "buttons": buttons,
                        "ts": datetime.now(timezone.utc).isoformat()})
            self._set_state("telegram_outbox", box[-50:])

    def flush_outbox(self) -> int:
        """Renvoie les notifications non remises (perte de connexion, redémarrage)."""
        with self._outbox_lock:
            box = list(self._state("telegram_outbox", []) or [])
            if not box:
                return 0
            keep, sent = [], 0
            limit = datetime.now(timezone.utc) - timedelta(hours=24)
            for i, n in enumerate(box):
                try:
                    if datetime.fromisoformat(n["ts"]) < limit:
                        continue  # trop ancienne : l'état courant se consulte par /status et /pending
                    self.client.send_message(n["uid"], "⏳ (notification différée) " + n["text"], n.get("buttons"))
                    sent += 1
                except Exception:  # noqa: BLE001
                    keep = box[i:]
                    break
            self._set_state("telegram_outbox", keep)
            return sent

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
        ok_id = len(parts) > 1 and parts[1].isdigit()
        if parts[0] == "apr" and len(parts) == 4 and ok_id and parts[3]:
            reply = self.commands.handle(f"/approve {parts[1]} {parts[2]} h={parts[3]}", actor)
        elif parts[0] == "rej" and len(parts) == 3 and ok_id and parts[2]:
            reply = self.commands.handle(f"/reject {parts[1]} h={parts[2]}", actor)
        elif parts[0] in ("apr", "rej") and ok_id:
            # ancien bouton (sans empreinte d'action) : refusé, la décision doit porter sur l'action exacte
            self.audit.record(actor.label, "approval.stale_button", {"data": data[:64]})
            reply = Reply(f"⚠ Bouton périmé pour la demande #{parts[1]} : utilisez /pending {parts[1]} "
                          "pour afficher l'action actuelle.")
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
        if p.get("status") == "awaiting_approval":
            head = (f"{icon} Mission {p['mission_id']} : analyse terminée, en attente d'approbation "
                    f"({', '.join('#' + str(a) for a in p.get('pending_approvals') or [])}) — la mission n'est "
                    "pas terminée tant que les actions ne sont pas décidées et exécutées")
        else:
            head = f"{icon} Mission {p['mission_id']} terminée ({p.get('status')})"
        env = p.get("environment") or {}
        envline = ""
        if env.get("dependencies") and not env.get("available"):
            envline = ("\n⚠ VM indisponible(s) : " + ", ".join(env.get("unavailable", []))
                       + " — aucune validation réelle (/lab, /rerun " + p["mission_id"] + ")")
        text = (f"{head}\n{truncate(p.get('title', ''), 120)}{envline}\n\n"
                f"{truncate(p.get('summary', ''), 1500)}\n\nRapport complet : /report {p['mission_id']}")
        self.notify(text)

    def _on_mission_updated(self, topic: str, p: dict[str, Any]) -> None:
        """État réel de la mission après décision et exécution (pas avant)."""
        if not p.get("terminal"):
            return
        icon = {"completed": "✅", "partial": "⚠", "failed": "❌", "rejected": "🚫", "expired": "⌛",
                "cancelled": "⏹", "blocked": "⏸"}.get(p.get("to"), "•")
        lines = [f"{icon} Mission {p['mission_id']} : {p.get('from')} → {p.get('to')} ({p.get('reason', '')})"]
        for a in p.get("actions") or []:
            line = f"• #{a['approval_id']} {a['decision']}"
            if a["decision"] == "approved":
                line += f" · {a['exec_status']}"
                if a.get("dry_run"):
                    line += " (dry-run : simulée, AUCUNE commande exécutée)"
            if a.get("reason"):
                line += f" — {truncate(a['reason'], 200)}"
            lines.append(line)
            if a.get("environment"):
                lines.append(f"  environnement : {truncate(a['environment'], 200)}")
        if p.get("to") == "blocked":
            lines.append("Reprise : /lab pour l'état, puis /retry <id> quand l'environnement est disponible.")
        self.notify("\n".join(lines))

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
                self.flush_outbox()
                for u in updates:
                    self._offset = int(u["update_id"]) + 1
                    self._set_state("telegram_offset", self._offset)  # pas de rejeu après redémarrage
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
