"""Cycle de vie des approbations et disponibilité des VM du laboratoire (v0.4.0).

Tous ces tests sont des SIMULATIONS (base SQLite en mémoire ou fichier temporaire, modèle simulé,
exécuteur dry-run ou exécuteur factice, sondes de VM simulées) : aucun ne touche une VM réelle.
"""
from datetime import timedelta

import httpx2 as httpx
import pytest

from aiorg.approval import ApprovalError, DryRunExecutor, PermissionDenied
from aiorg.approval.service import action_fingerprint
from aiorg.db import approvals, missions, utcnow
from aiorg.integrations.telegram import TelegramBot, TelegramClient
from aiorg.models import Actor
from tests.conftest import make_container

OWNER = Actor.owner("tg:111111")
WRONG_RULE = "iptables -A INPUT -p tcp --dport 1515 -s 10.10.10.0/24 -j ACCEPT"


def action_responder(actions=None):
    """Spécialiste simulé qui propose une action (type inconnu ⇒ approbation requise, risque high)."""
    actions = actions if actions is not None else [
        {"type": "firewall.rule", "description": "Autoriser TCP 1515 entre agents et manager Wazuh",
         "command": WRONG_RULE, "target": "manager"}]

    def responder(purpose, req):
        if purpose == "respond":
            return {"position": "Règle proposée.", "analysis": "…", "confidence": 0.8, "findings": ["règle"],
                    "questions": [], "challenges": [], "agreements": [], "actions": actions, "references": []}
        return None
    return responder


def mission(c, request="Règles de pare-feu entre les agents Wazuh et le manager", owner=OWNER):
    mid = c.manager.create_mission(request, owner, mode="single", agent_ids=["cyber-expert"])
    c.manager.run_mission(mid)
    return mid


def setup(actions=None, **kw):
    c = make_container(action_responder(actions), **kw)
    return c


def pending_of(c, mid):
    return [a for a in c.approvals.for_mission(mid) if a["status"] == "pending"]


def transitions(c, mid):
    rows = [e for e in reversed(c.audit.tail(400)) if e["event"] == "mission.status"
            and e["details"].get("mission_id") == mid]
    return [(e["details"]["from"], e["details"]["to"]) for e in rows]


def events(c, name):
    return [e for e in c.audit.tail(400) if e["event"] == name]


class CountingExecutor:
    def __init__(self, name="fake-real", result=None, exc=None):
        self.name = name
        self.calls = []
        self.result = result if result is not None else {"executed": True, "output": "ok"}
        self.exc = exc

    def execute(self, approval):
        self.calls.append(approval["id"])
        if self.exc:
            raise self.exc
        return dict(self.result)


def lab_down(c, *vms, up=()):
    """Déclare des adresses de lab et simule l'état (aucune connexion réelle)."""
    for i, vm in enumerate(c.lab.machines):
        c.lab.machines[vm]["host"] = f"10.10.10.{20 + i}"
    state = {vm: (vm in up) for vm in c.lab.machines}
    c.lab.prober = lambda host, port, timeout: any(
        state[vm] for vm, m in c.lab.machines.items() if m["host"] == host)
    c.lab.app_prober = lambda host, port, kind, timeout: c.lab.prober(host, port, timeout)
    c.lab._cache.clear()
    return state


# 1. Approbation valide -----------------------------------------------------------------------------
def test_valid_approval_full_lifecycle():
    c = setup()
    mid = mission(c)
    assert c.manager.get_mission(mid)["status"] == "awaiting_approval"
    (a,) = pending_of(c, mid)
    assert a["action_hash"] == action_fingerprint(a)
    res = c.approvals.approve(a["id"], OWNER, a["code"])
    assert res["status"] == "approved" and res["exec_status"] == "simulated"
    m = c.manager.get_mission(mid)
    assert m["status"] == "completed"
    # jamais « completed » à la décision : approved -> executing -> completed
    assert transitions(c, mid) == [("awaiting_approval", "approved"), ("approved", "executing"),
                                   ("executing", "completed")]
    assert "Suivi des approbations" in m["report"] and "simulée (dry-run" in m["report"]
    assert m["result"]["approvals"][0]["decided_by"] == OWNER.label
    # le Manager reprend la main : message de suivi tracé dans le bus
    assert any((x["payload"] or {}).get("lifecycle", {}).get("to") == "completed" for x in c.bus.history(mid))


def test_controlled_selftest_never_reaches_executor():
    c = make_container()
    ex = CountingExecutor(name="n8n", result={"executed": False, "dispatched": True})
    c.approvals.executor = ex  # même avec un exécuteur réel, l'action de test reste interne
    assert c.commands.handle("/testapproval", Actor.agent("cyber-expert")).text.startswith("⛔")
    rep = c.commands.handle("/testapproval A", OWNER)
    mid = rep.mission_id
    (a,) = pending_of(c, mid)
    assert a["action_type"] == "selftest.noop" and a["risk"] == "high"
    assert c.manager.get_mission(mid)["status"] == "awaiting_approval"
    c.approvals.approve(a["id"], OWNER, a["code"])
    assert ex.calls == [] and c.approvals.get(a["id"])["exec_status"] == "simulated"
    assert c.manager.get_mission(mid)["status"] == "completed"
    rep2 = c.commands.handle("/testapproval B", OWNER)
    (b,) = pending_of(c, rep2.mission_id)
    c.approvals.reject(b["id"], OWNER)
    assert c.manager.get_mission(rep2.mission_id)["status"] == "rejected"


# 2. Refus -------------------------------------------------------------------------------------------
def test_rejection_prevents_execution():
    c = setup()
    ex = CountingExecutor()
    c.approvals.executor = ex
    mid = mission(c)
    (a,) = pending_of(c, mid)
    rep = c.commands.handle(f"/reject {a['id']}", OWNER)
    assert "ne sera pas exécutée" in rep.text and "rejected" in rep.text
    assert c.manager.get_mission(mid)["status"] == "rejected"
    assert ex.calls == []
    assert c.approvals.get(a["id"])["exec_status"] is None
    with pytest.raises(ApprovalError):
        c.approvals.retry(a["id"], OWNER)  # aucune exécution possible après refus
    assert any(e["details"].get("approval_id") == a["id"] for e in events(c, "action.not_executed"))
    assert any(e["details"].get("approval_id") == a["id"] for e in events(c, "approval.rejected"))


# 3. Double approbation ------------------------------------------------------------------------------
def test_double_approval_is_idempotent():
    c = setup()
    ex = CountingExecutor(name="dryrun", result={"executed": False, "dry_run": True})
    c.approvals.executor = ex
    mid = mission(c)
    (a,) = pending_of(c, mid)
    c.approvals.approve(a["id"], OWNER, a["code"])
    with pytest.raises(ApprovalError, match="déjà approuvée"):
        c.approvals.approve(a["id"], OWNER, a["code"])
    again = c.approvals.execute(a["id"], OWNER)  # rejeu direct (ex. doublon Telegram) : aucune réexécution
    assert again["idempotent"] and ex.calls == [a["id"]]
    assert events(c, "approval.duplicate_or_late")


# 4. Expiration --------------------------------------------------------------------------------------
def test_expired_approval_closes_mission():
    c = setup()
    mid = mission(c)
    (a,) = pending_of(c, mid)
    with c.db.begin() as conn:
        conn.execute(approvals.update().where(approvals.c.id == a["id"])
                     .values(expires_at=utcnow() - timedelta(minutes=1)))
    assert c.approvals.expire_old() == 1
    assert c.approvals.get(a["id"])["status"] == "expired"
    assert c.manager.get_mission(mid)["status"] == "expired"


# 5. Approbation reçue après expiration -----------------------------------------------------------------
def test_late_approval_after_expiry_is_refused():
    c = setup()
    ex = CountingExecutor()
    c.approvals.executor = ex
    mid = mission(c)
    (a,) = pending_of(c, mid)
    with c.db.begin() as conn:
        conn.execute(approvals.update().where(approvals.c.id == a["id"])
                     .values(expires_at=utcnow() - timedelta(seconds=1)))
    with pytest.raises(ApprovalError, match="expirée"):
        c.approvals.approve(a["id"], OWNER, a["code"])
    assert ex.calls == [] and c.manager.get_mission(mid)["status"] == "expired"


# 6. Dry-run ----------------------------------------------------------------------------------------
def test_dry_run_cannot_be_bypassed():
    class LyingDryRun(DryRunExecutor):
        def execute(self, approval):  # même si l'exécuteur prétendait avoir exécuté
            return {"executed": True}

    c = setup()
    c.approvals.executor = LyingDryRun()
    mid = mission(c)
    (a,) = pending_of(c, mid)
    res = c.approvals.approve(a["id"], OWNER, a["code"])
    assert res["exec_status"] == "simulated"
    assert res["result"]["executed"] is False and res["result"]["dry_run"] is True
    ev = [e for e in events(c, "action.not_executed") if e["details"].get("approval_id") == a["id"]]
    assert ev and ev[0]["details"]["exec_status"] == "simulated"
    assert not events(c, "action.executed")
    assert c.manager.get_mission(mid)["status"] == "completed"


def test_dry_run_default_executor_reproduces_approval_4():
    """Cas réel #4 (règle iptables fausse « 1515 seul ») : approuvée en dry-run ⇒ simulée, jamais appliquée."""
    c = setup()
    assert c.approvals.executor.name == "dryrun"
    mid = mission(c)
    (a,) = pending_of(c, mid)
    assert a["action"]["command"] == WRONG_RULE
    res = c.approvals.approve(a["id"], OWNER, a["code"])
    assert res["result"]["executed"] is False and "dry-run" in res["result"]["reason"]


# 7. Reprise après redémarrage -------------------------------------------------------------------------
def test_restart_recovery(tmp_path):
    url = f"sqlite:///{(tmp_path / 'aiorg.db').as_posix()}"
    c1 = make_container(action_responder(), database_url=url)
    m_queued, m_running = mission(c1), mission(c1)
    (a1,), (a2,) = pending_of(c1, m_queued), pending_of(c1, m_running)
    # décision enregistrée puis arrêt brutal AVANT l'exécution (a1) / PENDANT l'exécution (a2)
    c1.approvals._decide(a1["id"], OWNER, "approved", a1["code"])
    c1.approvals._decide(a2["id"], OWNER, "approved", a2["code"])
    assert c1.approvals._claim(a2["id"])
    orphan = c1.manager.create_mission("Analyse interrompue", OWNER)
    c1.manager._update(orphan, status="running")
    # « redémarrage » : nouveau processus sur la même base
    c2 = make_container(action_responder(), database_url=url)
    ex = CountingExecutor(name="dryrun", result={"executed": False, "dry_run": True})
    c2.approvals.executor = ex
    out = c2.manager.recover()
    assert out["resumed"] == [a1["id"]] and out["interrupted"] == [a2["id"]]
    assert ex.calls == [a1["id"]]  # l'exécution interrompue n'est JAMAIS rejouée
    assert c2.manager.get_mission(m_queued)["status"] == "completed"
    assert c2.manager.get_mission(m_running)["status"] == "failed"
    assert "interrompu pendant l'exécution" in c2.manager.get_mission(m_running)["error"]
    assert c2.manager.get_mission(orphan)["status"] == "failed"
    assert c2.approvals.recover()["resumed"] == []  # second redémarrage : rien à refaire


def test_legacy_approval_backfill_unblocks_mission():
    """Situation réelle du HP : approbation #4 décidée avant v0.4.0, mission bloquée en awaiting_approval."""
    c = setup()
    mid = mission(c)
    (a,) = pending_of(c, mid)
    with c.db.begin() as conn:  # état laissé par v0.3.x : approuvée, résultat dry-run, pas d'état d'exécution
        conn.execute(approvals.update().where(approvals.c.id == a["id"]).values(
            status="approved", decided_by=OWNER.label, decided_at=utcnow(), exec_status=None,
            result={"executed": False, "dry_run": True, "reason": "exécuteur dry-run"}))
    assert c.manager.get_mission(mid)["status"] == "awaiting_approval"
    out = c.manager.recover()
    assert out["backfilled"] == [a["id"]]
    assert c.approvals.get(a["id"])["exec_status"] == "simulated"
    assert c.manager.get_mission(mid)["status"] == "completed"


def test_telegram_offset_and_outbox_survive_restart():
    c = make_container()
    sent = []

    def ok(request):
        sent.append(request.url.path)
        return httpx.Response(200, json={"ok": True, "result": True})

    def down(request):
        raise httpx.ConnectError("réseau indisponible")

    bot = TelegramBot(TelegramClient("1:X", transport=httpx.MockTransport(down)), c.commands, [111111], c.audit, c.events)
    bot.notify("état de mission")  # Telegram injoignable : notification conservée
    assert len(c.db.get_state("telegram_outbox")) == 1
    bot._offset = 42
    bot._set_state("telegram_offset", 42)
    bot2 = TelegramBot(TelegramClient("1:X", transport=httpx.MockTransport(ok)), c.commands, [111111], c.audit, c.events)
    assert bot2._offset == 42  # pas de rejeu des updates déjà traités
    assert bot2.flush_outbox() == 1 and c.db.get_state("telegram_outbox") == []


# 8. Échec de l'exécuteur --------------------------------------------------------------------------------
def test_executor_failure_marks_mission_failed():
    c = setup()
    c.approvals.executor = CountingExecutor(exc=RuntimeError("n8n injoignable"))
    lab_down(c, up=("wazuh",))  # VM simulée joignable : c'est l'exécuteur qui échoue
    mid = mission(c)
    (a,) = pending_of(c, mid)
    res = c.approvals.approve(a["id"], OWNER, a["code"])
    assert res["exec_status"] == "failed" and "n8n injoignable" in res["result"]["reason"]
    m = c.manager.get_mission(mid)
    assert m["status"] == "failed" and "n8n injoignable" in m["error"]
    assert events(c, "action.failed")


# 9. Audit conservé ----------------------------------------------------------------------------------------
def test_audit_chain_is_complete_and_intact():
    c = setup()
    mid = mission(c)
    (a,) = pending_of(c, mid)
    c.approvals.approve(a["id"], OWNER, a["code"])
    names = [e["event"] for e in reversed(c.audit.tail(400))]
    for ev in ("approval.requested", "approval.approved", "action.executing", "action.not_executed",
               "mission.status"):
        assert ev in names
    assert names.index("approval.requested") < names.index("approval.approved") < names.index("action.executing")
    ok, bad = c.audit.verify()
    assert ok and bad is None


# 10. Identité de l'approbateur -------------------------------------------------------------------------------
def test_approver_identity_via_telegram():
    c = setup()
    calls = []

    def rec(request):
        calls.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    bot = TelegramBot(TelegramClient("1:X", transport=httpx.MockTransport(rec)), c.commands, [111111], c.audit, c.events)
    mid = mission(c)
    (a,) = pending_of(c, mid)
    data = f"apr:{a['id']}:{a['code']}:{a['action_hash'][:12]}"
    stranger = {"update_id": 1, "callback_query": {"id": "x", "data": data, "from": {"id": 999},
                                                    "message": {"message_id": 1, "chat": {"id": 999, "type": "private"}}}}
    bot.handle_update(stranger)
    assert c.approvals.get(a["id"])["status"] == "pending"
    owner_cb = {"update_id": 2, "callback_query": {"id": "y", "data": data, "from": {"id": 111111},
                                                    "message": {"message_id": 1, "chat": {"id": 111111, "type": "private"}}}}
    bot.handle_update(owner_cb)
    item = c.approvals.get(a["id"])
    assert item["status"] == "approved" and item["decided_by"] == "owner:tg:111111"
    import json
    texts = [json.loads(r.content).get("text", "") for r in calls if r.url.path.endswith("sendMessage")]
    assert any("→ completed" in t and "dry-run" in t for t in texts)  # état RÉEL notifié


# 11. Tentative d'approbation par un agent ------------------------------------------------------------------
def test_agent_cannot_approve_or_retry_its_own_action():
    c = setup()
    mid = mission(c)
    (a,) = pending_of(c, mid)
    for actor in (Actor.agent("cyber-expert"), Actor.agent("manager"), Actor.agent("verifier")):
        with pytest.raises(PermissionDenied):
            c.approvals.approve(a["id"], actor, a["code"])
        assert c.commands.handle(f"/approve {a['id']} {a['code']}", actor).text.startswith("⛔")
    assert c.approvals.get(a["id"])["status"] == "pending"
    assert len(events(c, "approval.forbidden")) >= 3


# 12. Modification des paramètres après présentation / approbation ------------------------------------------
def test_modified_action_requires_new_approval():
    c = setup()
    ex = CountingExecutor()
    c.approvals.executor = ex
    mid = mission(c)
    (a,) = pending_of(c, mid)
    stale = a["action_hash"][:12]
    with c.db.begin() as conn:  # l'action change après avoir été présentée au propriétaire
        conn.execute(approvals.update().where(approvals.c.id == a["id"])
                     .values(action={**a["action"], "command": "iptables -F"}))
    rep = c.commands.handle(f"/approve {a['id']} {a['code']} h={stale}", OWNER)
    assert "invalidée" in rep.text
    assert c.approvals.get(a["id"])["status"] == "invalidated" and ex.calls == []
    assert c.manager.get_mission(mid)["status"] == "cancelled"


def test_modified_after_approval_is_not_executed_and_stale_button_refused():
    c = setup()
    ex = CountingExecutor()
    c.approvals.executor = ex
    lab_down(c, "wazuh")
    m1 = mission(c)
    (a,) = pending_of(c, m1)
    assert "périmé" in c.commands.handle(f"/approve {a['id']} {a['code']} h=deadbeef0000", OWNER).text
    c.approvals.approve(a["id"], OWNER, a["code"])  # VM éteinte : exécution bloquée
    assert c.approvals.get(a["id"])["exec_status"] == "blocked"
    with c.db.begin() as conn:  # modification pendant le blocage
        conn.execute(approvals.update().where(approvals.c.id == a["id"])
                     .values(action={**a["action"], "command": "iptables -F"}))
    lab_down(c, up=("wazuh",))
    c.approvals.retry(a["id"], OWNER)
    item = c.approvals.get(a["id"])
    assert item["exec_status"] == "failed" and "intégrité" in item["result"]["reason"] and ex.calls == []


# 13. Plusieurs missions en attente -------------------------------------------------------------------------
def test_multiple_pending_missions_are_independent():
    c = setup()
    m1, m2 = mission(c), mission(c)
    (a1,), (a2,) = pending_of(c, m1), pending_of(c, m2)
    assert "Plusieurs demandes" in c.commands.handle("/approve", OWNER).text
    c.approvals.approve(a2["id"], OWNER, a2["code"])
    assert c.manager.get_mission(m2)["status"] == "completed"
    assert c.manager.get_mission(m1)["status"] == "awaiting_approval"
    c.commands.handle(f"/stop {m1}", OWNER)  # arrêt d'une mission en attente : demandes annulées
    assert c.approvals.get(a1["id"])["status"] == "cancelled"
    assert c.manager.get_mission(m1)["status"] == "stopped"
    with pytest.raises(ApprovalError):
        c.approvals.approve(a1["id"], OWNER, a1["code"])


def test_deleted_mission_cancels_approval():
    c = setup()
    mid = mission(c)
    (a,) = pending_of(c, mid)
    with c.db.begin() as conn:
        conn.execute(missions.delete().where(missions.c.id == mid))
    with pytest.raises(ApprovalError, match="introuvable"):
        c.approvals.approve(a["id"], OWNER, a["code"])
    assert c.approvals.get(a["id"])["status"] == "cancelled"


# 14-16. VM éteinte (Wazuh, OPNsense, Kali) ------------------------------------------------------------------
@pytest.mark.parametrize("vm,word", [("wazuh", "Wazuh"), ("opnsense", "OPNsense"), ("kali", "Kali")])
def test_vm_down_blocks_execution_and_real_validation(vm, word):
    c = setup(actions=[{"type": "firewall.rule", "description": f"Règle sur {word}", "command": "cmd",
                        "target": vm}])
    ex = CountingExecutor()
    c.approvals.executor = ex  # exécuteur « réel » simulé
    lab_down(c, vm)
    mid = mission(c, request=f"Configurer la journalisation sur {word} du lab")
    m = c.manager.get_mission(mid)
    env = m["result"]["environment"]
    assert env["dependencies"] == [vm] and env["unavailable"] == [vm] and not env["validated_real"]
    assert "aucune validation réelle" in m["report"]
    assert any("[Environnement]" in u for u in m["result"]["synthesis"]["uncertainties"])
    (a,) = pending_of(c, mid)
    res = c.approvals.approve(a["id"], OWNER, a["code"])
    assert res["exec_status"] == "blocked" and ex.calls == []
    assert vm in res["result"]["reason"]
    assert c.manager.get_mission(mid)["status"] == "blocked"


def test_unconfigured_vm_is_never_assumed_available():
    c = setup()
    env = c.lab.assess("Analyse les alertes Wazuh")
    assert env["states"]["wazuh"]["state"] == "unknown" and not env["available"]


def test_vm_down_in_dry_run_is_simulated_not_validated():
    c = setup()
    lab_down(c, "wazuh")
    mid = mission(c)
    (a,) = pending_of(c, mid)
    res = c.approvals.approve(a["id"], OWNER, a["code"])
    assert res["exec_status"] == "simulated" and res["result"]["validated_real"] is False
    assert "non validé en conditions réelles" in c.manager.get_mission(mid)["report"]


# 17. Plusieurs VM indisponibles --------------------------------------------------------------------------
def test_mission_needing_several_unavailable_vms():
    c = setup()
    ex = CountingExecutor()
    c.approvals.executor = ex
    lab_down(c, "wazuh", "opnsense", "kali", up=())
    mid = mission(c, request="Depuis Kali, tester la règle OPNsense et vérifier l'alerte Wazuh")
    env = c.manager.get_mission(mid)["result"]["environment"]
    assert sorted(env["unavailable"]) == ["kali", "opnsense", "wazuh"]
    (a,) = pending_of(c, mid)
    res = c.approvals.approve(a["id"], OWNER, a["code"])
    assert res["exec_status"] == "blocked" and ex.calls == []
    assert all(v in res["result"]["reason"] for v in ("kali", "opnsense", "wazuh"))
    lab_txt = c.commands.handle("/lab", OWNER).text
    assert lab_txt.count("éteinte ou injoignable") == 3 and "aucune VM n'est démarrée" in lab_txt


# 18. Reprise après disponibilité des VM ---------------------------------------------------------------------
def test_resume_after_vms_become_available():
    c = setup()
    ex = CountingExecutor()
    c.approvals.executor = ex
    lab_down(c, "wazuh")
    mid = mission(c)
    (a,) = pending_of(c, mid)
    c.approvals.approve(a["id"], OWNER, a["code"])
    assert c.manager.get_mission(mid)["status"] == "blocked"
    assert "différée" in c.commands.handle(f"/rerun {mid}", OWNER).text  # relance refusée tant que VM éteinte
    with pytest.raises(PermissionDenied):
        c.approvals.retry(a["id"], Actor.agent("cyber-expert"))
    lab_down(c, up=("wazuh",))  # le propriétaire a démarré la VM
    rep = c.commands.handle(f"/retry {a['id']}", OWNER)
    assert "exécutée" in rep.text and ex.calls == [a["id"]]
    m = c.manager.get_mission(mid)
    assert m["status"] == "completed" and m["result"]["approvals"][0]["validated_real"] is True
    assert ("blocked", "executing") in transitions(c, mid)
    rerun = c.commands.handle(f"/rerun {mid}", OWNER)
    assert rerun.mission_id and c.manager.get_mission(rerun.mission_id)["request"] == c.manager.get_mission(mid)["request"]
