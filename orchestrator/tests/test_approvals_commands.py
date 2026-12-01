import json
from datetime import timedelta

import httpx2 as httpx
import pytest

from aiorg.approval import ApprovalError, N8nWebhookExecutor, PermissionDenied, sign_payload
from aiorg.db import approvals, utcnow
from aiorg.models import ActionProposal, Actor


def submit(c, perms_extra=(), **kw):
    a = ActionProposal(**({"type": "exec.command", "command": "systemctl restart wazuh-agent",
                           "target": "192.168.56.20", "description": "redémarrage"} | kw))
    perms = sorted(set(c.registry.get("cyber-expert").permissions) | set(perms_extra))
    # depuis v0.4.0 une approbation doit viser une mission existante (sinon : annulée)
    mid = c.manager.create_mission("Test d'approbation", Actor.owner("test"))
    return c.approvals.submit(a, "cyber-expert", perms, mid)


def test_owner_only_with_code(container, owner):
    d, aid = submit(container, ["exec.lab"])
    assert d.verdict == "required"
    with pytest.raises(PermissionDenied):
        container.approvals.approve(aid, Actor.agent("cyber-expert"), "x")
    with pytest.raises(ApprovalError):
        container.approvals.approve(aid, owner)  # risque high : code requis
    with pytest.raises(ApprovalError):
        container.approvals.approve(aid, owner, "WRONG1")
    code = container.approvals.get(aid)["code"]
    res = container.approvals.approve(aid, owner, code)
    assert res["status"] == "approved" and res["result"]["dry_run"]
    with pytest.raises(ApprovalError):
        container.approvals.approve(aid, owner, code)  # déjà décidée


def test_medium_risk_without_code(container, owner):
    d, aid = submit(container, ["network.external"], type="external.access", command=None,
                    target="api.abuseipdb.com", description="enrichissement IoC")
    assert d.risk == "medium"
    assert container.approvals.approve(aid, owner)["status"] == "approved"


def test_expiry(container, owner):
    _, aid = submit(container, ["exec.lab"])
    with container.db.begin() as conn:
        conn.execute(approvals.update().where(approvals.c.id == aid)
                     .values(expires_at=utcnow() - timedelta(minutes=1)))
    with pytest.raises(ApprovalError):
        container.approvals.approve(aid, owner, container.approvals.get(aid)["code"])
    assert container.approvals.get(aid)["status"] == "expired"


def test_killswitch_blocks_execution(container, owner):
    _, aid = submit(container, ["exec.lab"])
    code = container.approvals.get(aid)["code"]
    container.db.set_state("killswitch", True)
    res = container.approvals.approve(aid, owner, code)
    assert res["result"]["executed"] is False and "urgence" in res["result"]["reason"]


def test_reject(container, owner):
    _, aid = submit(container, ["exec.lab"])
    assert container.commands.handle(f"/reject {aid}", owner).text.startswith("❌")
    assert container.approvals.get(aid)["status"] == "rejected"


def test_n8n_executor_signs_payload():
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"accepted": True})

    ex = N8nWebhookExecutor("http://n8n:5678/webhook/x", "s3cret-value", transport=httpx.MockTransport(handler))
    res = ex.execute({"id": 7, "mission_id": "M1", "agent_id": "a", "action_type": "exec.command",
                      "action": {"command": "ls"}, "risk": "high"})
    b = captured["body"]
    assert res["dispatched"] and not res["executed"] and b["signature"] == sign_payload("s3cret-value", b["payload"], b["ts"])
    assert json.loads(b["payload"])["approval_id"] == 7
    with pytest.raises(ValueError):
        N8nWebhookExecutor("http://x", "CHANGE_ME")


@pytest.mark.parametrize("text,cmd", [
    ("Lance une analyse de sécurité.", "mission"),
    ("Consulte l'expert réseau.", "consult"),
    ("Fais débattre trois spécialistes.", "debate"),
    ("Crée un nouvel expert Python.", "create"),
    ("Crée-moi un spécialiste en sécurité Active Directory.", "create"),
    ("Montre-moi les agents disponibles.", "agents"),
    ("Quel est l'état des projets ?", "status"),
    ("Arrête la mission.", "stop"),
    ("Approuve cette action.", "approve"),
    ("Arrêt d'urgence", "killswitch"),
    ("/pending", "pending"),
    ("/approve@MonBot 3", "approve"),
    ("Analyse ce log Wazuh", "mission"),
])
def test_intent_parsing(container, text, cmd):
    assert container.commands.parse(text)[0] == cmd


def test_natural_language_end_to_end(container, owner):
    c = container.commands
    rep = c.handle("Crée-moi un spécialiste en sécurité Active Directory.", owner)
    assert "Spécialiste créé" in rep.text
    assert "agents" in c.handle("Montre-moi les agents disponibles.", owner).text.lower()
    rep = c.handle("Consulte l'expert réseau : faut-il bloquer le port 445 ?", owner)
    assert rep.mission_id
    assert "Missions récentes" in c.handle("Quel est l'état des projets ?", owner).text
    assert "Aucune mission en cours" in c.handle("Arrête la mission.", owner).text
    assert "Aucune approbation" in c.handle("Approuve cette action.", owner).text
    rep = c.handle("Fais débattre deux spécialistes sur la journalisation Sysmon", owner)
    m = container.manager.get_mission(rep.mission_id)
    assert len(m["plan"]["subtasks"]) == 2 and m["mode"] == "debate"


def test_delete_requires_confirmation(container, owner):
    c = container.commands
    assert "confirmez" in c.handle("/delete dev-expert", owner).text
    assert container.registry.get("dev-expert")
    c.handle("/delete dev-expert confirmer", owner)
    assert container.registry.get("dev-expert") is None


def test_grant_elevated_requires_confirmation(container, owner):
    c = container.commands
    assert "ÉLEVÉE" in c.handle("/grant network-expert exec.lab", owner).text
    assert "exec.lab" not in container.registry.get("network-expert").permissions
    c.handle("/grant network-expert exec.lab confirmer", owner)
    assert "exec.lab" in container.registry.get("network-expert").permissions
    c.handle("/revoke network-expert exec.lab", owner)
    assert "exec.lab" not in container.registry.get("network-expert").permissions


def test_edit_command(container, owner):
    rep = container.commands.handle("/edit network-expert profile reasoning", owner)
    assert "mis à jour" in rep.text
    assert container.registry.get("network-expert").model_profile == "reasoning"


def test_agent_actor_cannot_killswitch(container):
    rep = container.commands.handle("/killswitch", Actor.agent("cyber-expert"))
    assert rep.text.startswith("⛔")


def test_show_and_report_default_to_latest_mission(container, owner):
    """Régression HP 2026-11-30 : « /show » sans identifiant répondait « Mission introuvable »."""
    c = container.commands
    assert c.handle("/show", owner).text == "Aucune mission."
    rep = c.handle("Consulte l'expert réseau : faut-il bloquer le port 445 ?", owner)
    shown = c.handle("/show", owner).text
    assert shown.startswith(f"Mission {rep.mission_id}")
    assert "Mission introuvable" in c.handle("/show M000000000000", owner).text


def test_agent_commands_without_id_and_reactivation(container, owner):
    """Régressions HP 2026-11-30 : « /enable » seul → « agent '' introuvable » ;
    « /activate <agent dynamique désactivé> » → « absent du catalogue »."""
    c = container.commands
    assert c.handle("/enable", owner).text.startswith("Usage : /enable <id>")
    assert "cyber-expert" in c.handle("/disable", owner).text
    assert c.handle("/agent", owner).text.startswith("Usage : /agent <id>")
    assert "Agents existants" in c.handle("/delete", owner).text
    assert c.handle("/activate", owner).text.startswith("Usage : /activate")
    spec = container.factory.create_from_request("sécurité Wi-Fi", owner)
    perms = list(spec.permissions)
    c.handle(f"/disable {spec.id}", owner)
    assert spec.id in c.handle("/enable", owner).text          # listé parmi les désactivés
    rep = c.handle(f"/activate {spec.id}", owner).text
    assert "réactivé" in rep and container.registry.get(spec.id).enabled
    assert container.registry.get(spec.id).permissions == perms  # permissions inchangées
    assert "déjà actif" in c.handle(f"/activate {spec.id}", owner).text
