"""Client minimal de l'API Bot Telegram (HTTPS sortant vers api.telegram.org)."""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx2 as httpx

log = logging.getLogger("aiorg.telegram")
API = "https://api.telegram.org"
MAX_LEN = 4000  # limite API : 4096 caractères


def split_text(text: str, limit: int = MAX_LEN) -> list[str]:
    chunks, buf = [], ""
    for line in (text or "").splitlines(keepends=True):
        while len(line) > limit:
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(buf) + len(line) > limit:
            chunks.append(buf)
            buf = ""
        buf += line
    if buf:
        chunks.append(buf)
    return chunks or [""]


class TelegramClient:
    def __init__(self, token: str, transport: Any = None, timeout_s: float = 40.0):
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN manquant")
        self._base = f"{API}/bot{token}"
        self._file_base = f"{API}/bot{token}"
        self.client = httpx.Client(timeout=httpx.Timeout(timeout_s, connect=10.0), transport=transport)

    def _call(self, method: str, http_timeout: float | None = None, **params: Any) -> Any:
        # `http_timeout` (délai HTTP) ne doit pas s'appeler `timeout` : getUpdates a son propre
        # paramètre API `timeout` (durée du long polling), transmis dans **params.
        # Sans délai explicite, on garde celui du client : passer timeout=None à httpx le DÉSACTIVERAIT.
        kwargs: dict[str, Any] = {"timeout": http_timeout} if http_timeout is not None else {}
        r = self.client.post(f"{self._base}/{method}", json=params, **kwargs)
        data = r.json() if r.content else {}
        if not data.get("ok"):
            # Ne jamais journaliser l'URL (elle contient le jeton)
            raise RuntimeError(f"Telegram {method} : {data.get('description', r.status_code)}")
        return data.get("result")

    def get_me(self) -> dict[str, Any]:
        return self._call("getMe")

    def get_updates(self, offset: int | None, timeout: int = 30) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            params["offset"] = offset
        return self._call("getUpdates", http_timeout=timeout + 10, **params) or []

    def send_message(self, chat_id: int, text: str, buttons: list[list[dict[str, str]]] | None = None) -> None:
        chunks = split_text(text)
        for i, chunk in enumerate(chunks):
            params: dict[str, Any] = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}
            if buttons and i == len(chunks) - 1:
                params["reply_markup"] = {"inline_keyboard": [
                    [{"text": b["text"], "callback_data": b["data"]} for b in row] for row in buttons]}
            self._call("sendMessage", **params)

    def send_document(self, chat_id: int, filename: str, content: str, caption: str = "") -> None:
        files = {"document": (filename, content.encode("utf-8"), "text/markdown")}
        data = {"chat_id": str(chat_id), "caption": caption[:1000]}
        r = self.client.post(f"{self._file_base}/sendDocument", data=data, files=files)
        if not (r.json() if r.content else {}).get("ok"):
            raise RuntimeError("Telegram sendDocument en échec")

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self._call("answerCallbackQuery", callback_query_id=callback_id, text=text[:180])

    def edit_reply_markup(self, chat_id: int, message_id: int) -> None:
        try:
            self._call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                       reply_markup={"inline_keyboard": []})
        except RuntimeError:
            pass

    def set_webhook(self, url: str, secret_token: str) -> None:
        self._call("setWebhook", url=url, secret_token=secret_token,
                   allowed_updates=["message", "callback_query"], drop_pending_updates=True)

    def delete_webhook(self) -> None:
        self._call("deleteWebhook", drop_pending_updates=False)

    def set_commands(self, commands: list[tuple[str, str]]) -> None:
        self._call("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands])


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
