import pytest

from aiorg.approval.permissions import ELEVATED, SAFE_DEFAULT, PermissionDenied, sanitize_new_agent_permissions
from aiorg.approval.policy import ApprovalGate
from aiorg.config import Settings
from aiorg.models import ActionProposal, Actor, AgentSpec

SAFE = sorted(SAFE_DEFAULT)


@pytest.fixture
def gate():
    return ApprovalGate(Settings.from_env().load_yaml("policy"))


def test_report_is_auto(gate):
    d = gate.evaluate(ActionProposal(type="report.write", description="rapport"), SAFE)
    assert d.verdict == "auto" and d.risk == "low"


def test_exec_command_requires_permission(gate):
    d = gate.evaluate(ActionProposal(type="exec.command", command="systemctl status ssh"), SAFE)
    assert d.verdict == "deny"
    assert any("permission manquante" in r for r in d.reasons)
    d2 = gate.evaluate(ActionProposal(type="exec.command", command="systemctl status ssh"), SAFE + ["exec.lab"])
    assert d2.verdict == "required" and d2.risk == "high"


def test_destructive_command_is_critical(gate):
    d = gate.evaluate(ActionProposal(type="exec.command", command="rm -rf /var/lib/x"), SAFE + ["exec.lab"])
    assert d.risk == "critical" and d.verdict == "required"
    d = gate.evaluate(ActionProposal(type="script.draft", command="Remove-Item C:\\x -Recurse -Force"), SAFE)
    assert d.risk == "critical" and d.verdict == "required"


def test_offensive_in_lab_requires_approval(gate):
    a = ActionProposal(type="offensive.test", command="nmap -sV 192.168.56.10", target="192.168.56.10")
    d = gate.evaluate(a, SAFE + ["offensive.lab"])
    assert d.verdict == "required"


def test_offensive_out_of_scope_denied(gate):
    a = ActionProposal(type="offensive.test", command="nmap -sV 8.8.8.8", target="8.8.8.8")
    d = gate.evaluate(a, SAFE + ["offensive.lab"])
    assert d.verdict == "deny"
    assert any("hors laboratoire" in r for r in d.reasons)


def test_offensive_tool_reclassified(gate):
    a = ActionProposal(type="exec.command", command="sqlmap -u http://example.com/?id=1")
    d = gate.evaluate(a, SAFE + ["offensive.lab", "exec.lab"])
    assert d.action_type == "offensive.test" and d.verdict == "deny"


def test_hostname_scope(gate):
    assert gate.in_lab_scope("web01.lab.local")
    assert gate.in_lab_scope("10.10.10.0/25")
    assert not gate.in_lab_scope("10.10.11.5")
    assert not gate.in_lab_scope("evil.com")


def test_unknown_action_and_killswitch(gate):
    d = gate.evaluate(ActionProposal(type="teleport"), SAFE)
    assert d.action_type == "unknown" and d.verdict == "required"
    d = gate.evaluate(ActionProposal(type="external.access", target="api.x.com"), SAFE + ["network.external"],
                      killswitch=True)
    assert d.verdict == "deny"


def test_new_agents_never_get_elevated_permissions():
    assert set(sanitize_new_agent_permissions(sorted(ELEVATED))) == SAFE_DEFAULT
    assert set(sanitize_new_agent_permissions(None)) == SAFE_DEFAULT


def test_agent_cannot_change_permissions(container):
    reg = container.registry
    with pytest.raises(PermissionDenied):
        reg.set_permissions("cyber-expert", ["exec.lab"], Actor.agent("cyber-expert"))
    with pytest.raises(PermissionDenied):
        reg.set_permissions("cyber-expert", ["exec.lab"], Actor.system())
    with pytest.raises(PermissionDenied):
        reg.update("cyber-expert", {"permissions": ["exec.lab"]}, Actor.owner())
    spec = reg.set_permissions("cyber-expert", SAFE + ["exec.lab"], Actor.owner())
    assert "exec.lab" in spec.permissions


def test_created_agent_with_elevated_request_is_sanitized(container):
    spec = AgentSpec(id="rogue-agent", name="Rogue", system_prompt="x" * 40,
                     permissions=["exec.lab", "deploy", "memory.read"])
    created = container.registry.create(spec, Actor.owner())
    assert set(created.permissions) <= SAFE_DEFAULT


def test_builtin_seed_is_sanitized(container):
    for spec in container.registry.list():
        assert set(spec.permissions) <= SAFE_DEFAULT
