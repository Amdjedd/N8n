import json
import time

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from aiorg.api import create_app
from aiorg.approval.executor import sign_payload
from aiorg.integrations.telegram import TelegramBot, TelegramClient, split_text
from tests.conftest import make_container

OWNER_ID = 111111
STRANGER = 999999


class TgRecorder:
    def __init__(self):
        self.calls = []

    def __call__(self, request):
        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content) if request.headers.get("content-type", "").startswith("application/json") else {}
        self.calls.append((method, body))
        return httpx.Response(200, json={"ok": True, "result": True})

    def sent(self):
        return [b for m, b in self.calls if m == "sendMessage"]


def make_bot(c, rec):
    client = TelegramClient("123:FAKE", transport=httpx.MockTransport(rec))
    return TelegramBot(client, c.commands, [OWNER_ID], c.audit, c.events)


def msg(uid, text, chat_type="private"):
    return {"update_id": 1, "message": {"message_id": 5, "from": {"id": uid}, "chat": {"id": uid, "type": chat_type},
                                        "text": text}}


def test_unauthorized_users_ignored():
    c = make_container()
    rec = TgRecorder()
    bot = make_bot(c, rec)
    bot.handle_update(msg(STRANGER, "/agents"))
    bot.handle_update(msg(OWNER_ID, "/agents", chat_type="group"))
    assert rec.sent() == []
    assert any(e["event"] == "telegram.unauthorized" for e in c.audit.tail(5))


def test_owner_commands_and_approval_flow():
    c = make_container()
    rec = TgRecorder()
    bot = make_bot(c, rec)
    spec = c.registry.get("cyber-expert")
    from aiorg.models import Actor

    c.registry.set_permissions("cyber-expert", spec.permissions + ["offensive.lab"], Actor.owner())
    bot.handle_update(msg(OWNER_ID, "Fais débattre trois spécialistes sur l'exposition SSH"))
    texts = [b["text"] for b in rec.sent()]
    assert any("Approbation requise" in t for t in texts)          # notification
    assert any("Mission" in t and "terminée" in t for t in texts)  # rapport
    approval_msg = next(b for b in rec.sent() if "reply_markup" in b)
    data = approval_msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert data.startswith("apr:")
    # Clic sur le bouton par un inconnu : ignoré
    cq = {"update_id": 2, "callback_query": {"id": "cb1", "data": data, "from": {"id": STRANGER},
                                              "message": {"message_id": 9, "chat": {"id": STRANGER, "type": "private"}}}}
    bot.handle_update(cq)
    assert c.approvals.list("pending")
    cq["callback_query"]["from"]["id"] = OWNER_ID
    cq["callback_query"]["message"]["chat"]["id"] = OWNER_ID
    bot.handle_update(cq)
    assert not c.approvals.list("pending")
    assert any(m == "answerCallbackQuery" for m, _ in rec.calls)


def test_split_text():
    parts = split_text("ligne\n" * 2000, limit=1000)
    assert all(len(p) <= 1000 for p in parts) and "".join(parts) == "ligne\n" * 2000
    assert split_text("x" * 2500, limit=1000) == ["x" * 1000, "x" * 1000, "x" * 500]


@pytest.fixture
def api():
    c = make_container(n8n_hmac_secret="hmac-secret-test", telegram_webhook_secret="wh-secret")
    return c, TestClient(create_app(c))


H = {"Authorization": "Bearer test-token"}


def test_api_auth_and_health(api):
    c, client = api
    assert client.get("/health").status_code == 200
    assert client.get("/agents").status_code == 401
    assert client.get("/agents", headers={"Authorization": "Bearer nope"}).status_code == 401
    r = client.get("/agents", headers=H)
    assert r.status_code == 200 and "system_prompt" not in r.json()[0]


def test_api_mission_and_command(api):
    c, client = api
    r = client.post("/missions", json={"request": "audit firewall OPNsense", "agents": ["network-expert"],
                                       "wait": True}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "completed"
    mid = r.json()["mission_id"]
    assert client.get(f"/missions/{mid}/messages", headers=H).json()
    r = client.post("/command", json={"text": "/agents"}, headers=H)
    assert "network-expert" in r.json()["text"]


def test_api_permissions_endpoint_and_errors(api):
    c, client = api
    r = client.put("/agents/cyber-expert/permissions", json=["bogus.perm"], headers=H)
    assert r.status_code == 409
    r = client.delete("/agents/manager", headers=H)
    assert r.status_code == 409


def test_api_action_result_hmac(api):
    c, client = api
    payload = json.dumps({"approval_id": 1, "result": {"ok": True}})
    ts = int(time.time())
    bad = client.post("/actions/1/result", json={"payload": payload, "ts": ts, "signature": "00"})
    assert bad.status_code == 401
    old = client.post("/actions/1/result", json={"payload": payload, "ts": ts - 1000,
                                                  "signature": sign_payload("hmac-secret-test", payload, ts - 1000)})
    assert old.status_code == 401
    good = {"payload": payload, "ts": ts, "signature": sign_payload("hmac-secret-test", payload, ts)}
    assert client.post("/actions/1/result", json=good).status_code == 409  # demande inexistante
    from aiorg.models import ActionProposal, Actor
    perms = c.registry.get("cyber-expert").permissions + ["network.external"]
    _, aid = c.approvals.submit(ActionProposal(type="external.access", target="api.x.com"), "cyber-expert", perms)
    c.approvals.approve(aid, Actor.owner())
    payload = json.dumps({"approval_id": aid, "result": {"ok": True}})
    good = {"payload": payload, "ts": ts, "signature": sign_payload("hmac-secret-test", payload, ts)}
    assert client.post(f"/actions/{aid}/result", json=good).status_code == 200
    stored = c.approvals.get(aid)["result"]
    assert stored["callback"] == {"ok": True} and stored["dry_run"]


def test_telegram_webhook_secret(api):
    c, client = api
    assert client.post("/telegram/webhook", json={}).status_code == 404  # pas de bot attaché
    rec = TgRecorder()
    client.app.state.telegram_bot = make_bot(c, rec)
    assert client.post("/telegram/webhook", json=msg(OWNER_ID, "/help"),
                       headers={"X-Telegram-Bot-Api-Secret-Token": "bad"}).status_code == 401
    r = client.post("/telegram/webhook", json=msg(OWNER_ID, "/help"),
                    headers={"X-Telegram-Bot-Api-Secret-Token": "wh-secret"})
    assert r.status_code == 200 and rec.sent()


def test_api_token_placeholder_refused():
    c = make_container(api_token="CHANGE_ME")
    client = TestClient(create_app(c))
    assert client.get("/agents", headers={"Authorization": "Bearer CHANGE_ME"}).status_code == 503


def test_get_updates_long_polling_params():
    """Régression HP 2026-11-30 : le paramètre API `timeout` de getUpdates entrait en conflit
    avec le délai HTTP de _call (TypeError à chaque cycle : le bot ne recevait rien)."""
    seen = []

    def handler(request):
        seen.append((request.url.path.rsplit("/", 1)[-1], json.loads(request.content),
                     request.extensions.get("timeout", {})))
        result = [] if seen[-1][0] == "getUpdates" else {"id": 1, "username": "test_bot"}
        return httpx.Response(200, json={"ok": True, "result": result})

    client = TelegramClient("123:FAKE", transport=httpx.MockTransport(handler), timeout_s=40.0)
    assert client.get_updates(offset=7, timeout=30) == []
    method, body, tmo = seen[-1]
    assert method == "getUpdates" and body["timeout"] == 30 and body["offset"] == 7
    assert tmo.get("read") == 40  # délai HTTP = long polling + 10 s
    client.get_me()
    assert seen[-1][2].get("read") == 40.0  # délai par défaut du client conservé (jamais None)
