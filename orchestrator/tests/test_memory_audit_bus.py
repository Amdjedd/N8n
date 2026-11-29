import pytest
from sqlalchemy import update

from aiorg.audit import AuditLog
from aiorg.budget import MissionStopped
from aiorg.communication.bus import MessageBus
from aiorg.db import Database, audit_log
from aiorg.memory import HashingEmbedder, MemoryStore
from aiorg.models import Actor, MessageType
from aiorg.utils import extract_json, redact


def mem():
    db = Database("sqlite://")
    db.init_schema()
    return MemoryStore(db, HashingEmbedder(768), AuditLog(db))


def test_memory_search_ranks_relevant_first():
    m = mem()
    m.add("collective", "procedure", "Durcissement SSH : désactiver PasswordAuthentication, clés ed25519",
          title="SSH hardening")
    m.add("collective", "procedure", "Sauvegarde PostgreSQL avec pg_dump quotidien", title="Backup DB")
    m.add("individual", "analysis", "Règles OPNsense pour isoler le VLAN lab", agent_id="network-expert",
          title="OPNsense")
    hits = m.search("comment durcir SSH avec des clés", scope="collective", k=2)
    assert hits[0]["title"] == "SSH hardening"
    ind = m.search("OPNsense VLAN", scope="individual", agent_id="network-expert")
    assert ind and ind[0]["agent_id"] == "network-expert"
    assert m.search("OPNsense", scope="individual", agent_id="dev-expert") == []


def test_context_budget_and_validation_priority():
    m = mem()
    for i in range(10):
        m.add("collective", "knowledge", f"SSH note {i} " + "x" * 500, title=f"n{i}")
    ctx = m.context_for("cyber-expert", "SSH note", chars_budget=1200)
    assert 0 < len(ctx) <= 1200
    with pytest.raises(PermissionError):
        m.validate("m1", Actor.agent("cyber-expert"))


def test_individual_requires_agent():
    with pytest.raises(ValueError):
        mem().add("individual", "analysis", "x")


def test_audit_chain_detects_tampering():
    db = Database("sqlite://")
    db.init_schema()
    a = AuditLog(db)
    for i in range(5):
        a.record("owner:x", "evt", {"i": i, "api_key": "sk-ant-abcdefghijklmnop"})
    assert a.verify() == (True, None)
    assert a.tail(1)[0]["details"]["api_key"] == "[REDACTED]"
    with db.begin() as conn:
        conn.execute(update(audit_log).where(audit_log.c.id == 3).values(details={"i": 99}))
    ok, bad = a.verify()
    assert not ok and bad == 3


def test_bus_ordering_and_stop():
    db = Database("sqlite://")
    db.init_schema()
    bus = MessageBus(db)
    for i in range(20):
        bus.send("M1", "a", "b", MessageType.TASK, f"m{i}")
    assert [r["content"] for r in bus.history("M1")] == [f"m{i}" for i in range(20)]
    bus.stop("M1")
    with pytest.raises(MissionStopped):
        bus.send("M1", "a", "b", MessageType.TASK, "x")
    db.set_state("killswitch", True)
    with pytest.raises(MissionStopped):
        bus.send("M2", "a", "b", MessageType.TASK, "x")


def test_extract_json_variants():
    assert extract_json('<think>hmm {"no": 1}</think>Voici : ```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('blabla {"a": {"b": "}"}} fin') == {"a": {"b": "}"}}
    assert extract_json("pas de json") is None


def test_redaction_patterns():
    fake = "1" * 9 + ":" + "AA" + "x" * 33  # jeton fictif construit à l'exécution
    s = redact({"note": f"token {fake} here", "nested": [{"password": "hunter2"}]})
    assert fake not in s["note"] and s["nested"][0]["password"] == "[REDACTED]"
