import json

from aiorg.models import Actor
from tests.conftest import make_container


def types_of(c, mid):
    return [m["type"] for m in c.bus.history(mid)]


def test_debate_mission_full_protocol(container, owner):
    r = container.commands.handle("Fais débattre trois spécialistes sur l'exposition SSH du lab", owner)
    mid = r.mission_id
    m = container.manager.get_mission(mid)
    t = types_of(container, mid)
    for needed in ("decision", "task", "response", "question", "answer", "correction", "review",
                   "challenge", "action_proposal", "report"):
        assert needed in t, needed
    assert t.count("task") == 3 and t.count("response") == 3
    debate = m["result"]["debate"]
    assert debate["rounds"] == 2 and debate["consensus"] is True
    assert "Contradictions et arbitrage" in m["report"]
    assert m["usage"]["llm_calls"] > 0


def test_offensive_action_with_permission_creates_pending_approval(owner):
    c = make_container()
    spec = c.registry.get("cyber-expert")
    c.registry.set_permissions("cyber-expert", spec.permissions + ["offensive.lab"], owner)
    r = c.commands.handle("Fais débattre trois spécialistes sur l'exposition SSH du lab", owner)
    m = c.manager.get_mission(r.mission_id)
    assert m["status"] == "awaiting_approval"
    pend = c.approvals.list("pending")
    assert len(pend) == 1 and pend[0]["action_type"] == "offensive.test" and pend[0]["risk"] == "high"
    # « Approuve cette action » sans code -> refus (risque élevé)
    rep = c.commands.handle("Approuve cette action", owner)
    assert "code de confirmation" in rep.text
    rep = c.commands.handle(f"/approve {pend[0]['id']} {pend[0]['code']}", owner)
    assert "accordée" in rep.text and "dry-run" in rep.text
    assert c.approvals.get(pend[0]["id"])["status"] == "approved"


def test_single_consult_skips_planner_and_synthesis_llm(owner):
    c = make_container()
    r = c.commands.handle("Consulte l'expert réseau : faut-il isoler le VLAN Wazuh ?", owner)
    m = c.manager.get_mission(r.mission_id)
    assert m["mode"] == "single" and m["plan"]["planner"] == "explicit"
    purposes = [p for p, _ in c.router.providers["mock"].calls]
    assert "plan" not in purposes and "synthesize" not in purposes
    assert purposes.count("respond") == 1


def test_auto_mission_uses_planner(owner):
    c = make_container()
    r = c.commands.handle("Lance une analyse de sécurité des règles firewall OPNsense", owner)
    m = c.manager.get_mission(r.mission_id)
    assert m["plan"]["planner"] == "llm"
    assert "network-expert" in [s["agent_id"] for s in m["plan"]["subtasks"]]


def test_planner_invalid_ids_fall_back_to_heuristic(owner):
    def responder(purpose, req):
        if purpose == "plan":
            return {"objective": "x", "mode": "consult", "subtasks": [{"agent_id": "ghost", "task": "t"}],
                    "rationale": "", "complexity": "low"}
        return None

    c = make_container(responder)
    r = c.commands.handle("/mission audit du pare-feu OPNsense et des VLAN", owner)
    m = c.manager.get_mission(r.mission_id)
    assert m["plan"]["planner"] == "heuristic"
    assert m["plan"]["subtasks"][0]["agent_id"] == "network-expert"


def test_budget_exhaustion_gives_partial_report(owner):
    c = make_container()
    c.manager.limits.max_llm_calls = 3
    r = c.commands.handle("Fais débattre trois spécialistes sur la segmentation réseau", owner)
    m = c.manager.get_mission(r.mission_id)
    assert m["status"] == "partial"
    assert "limite" in m["report"].lower()


def test_garbage_model_output_does_not_crash(owner):
    c = make_container(lambda purpose, req: "réponse libre sans JSON du tout")
    r = c.commands.handle("Fais débattre deux spécialistes sur le durcissement Linux", owner)
    m = c.manager.get_mission(r.mission_id)
    assert m["status"] in ("completed", "partial")
    assert m["report"]


def test_killswitch_blocks_new_missions(owner):
    c = make_container()
    c.commands.handle("/killswitch", owner)
    rep = c.commands.handle("Lance une analyse", owner)
    assert "arrêt d'urgence" in rep.text.lower()
    c.commands.handle("/resume", owner)
    assert c.commands.handle("Lance une analyse réseau", owner).mission_id


def test_stop_mission_mid_run(owner):
    holder = {}

    def responder(purpose, req):
        if purpose == "respond" and req.meta.get("agent_id") == "network-expert":
            holder["c"].manager.stop_mission(holder["mid"], owner)
        return None

    c = make_container(responder)
    holder["c"] = c
    mid = c.manager.create_mission("analyse réseau et sécurité", owner,
                                   agent_ids=["cyber-expert", "network-expert"])
    holder["mid"] = mid
    res = c.manager.run_mission(mid)
    assert res["status"] == "stopped"
    assert c.manager.get_mission(mid)["status"] == "stopped"


def test_second_consultation(owner):
    state = {"n": 0}

    def responder(purpose, req):
        if purpose == "synthesize":
            state["n"] += 1
            return {"summary": f"s{state['n']}", "consolidated_findings": [], "contradictions": [],
                    "arbitration": "", "recommendations": [], "uncertainties": [], "confidence": 0.7,
                    "second_consultation": [{"agent_id": "network-expert", "question": "MTU ?"}]
                    if state["n"] == 1 else []}
        return None

    c = make_container(responder)
    mid = c.manager.create_mission("analyse", owner, agent_ids=["cyber-expert", "network-expert"], mode="consult")
    res = c.manager.run_mission(mid)
    assert state["n"] == 2 and res["synthesis"]["summary"] == "s2"
    tasks = [m["content"] for m in c.bus.history(mid) if m["type"] == "task"]
    assert any("Seconde consultation" in t for t in tasks)


def test_mission_report_stored_in_collective_memory_and_validation(owner):
    c = make_container()
    r = c.commands.handle("Consulte l'expert réseau : segmentation VLAN du lab", owner)
    rows = [x for x in c.memory.recent(scope="collective") if x["kind"] == "mission_report"]
    assert rows and not rows[0]["validated"]
    rep = c.commands.handle(f"/validate {r.mission_id}", owner)
    assert "1 rapport" in rep.text
    assert c.memory.get(rows[0]["id"])["validated"]


def test_individual_memory_written(owner):
    c = make_container()
    c.commands.handle("Consulte l'expert réseau : segmentation VLAN du lab", owner)
    assert c.memory.recent(scope="individual", agent_id="network-expert")


def test_prompt_does_not_carry_full_history(owner):
    c = make_container()
    for i in range(3):
        c.commands.handle(f"Consulte l'expert réseau : question {i} " + "détail " * 200, owner)
    last = [req for p, req in c.router.providers["mock"].calls if p == "respond"][-1]
    assert len(last.messages) == 1
    assert len(last.messages[0]["content"]) < 9000


def test_no_model_available_marks_mission_failed(owner):
    from tests.test_router_providers import FakeProvider

    c = make_container(providers={"ollama": FakeProvider("ollama", models=set())})
    mid = c.manager.create_mission("analyse firewall", owner, agent_ids=["network-expert"])
    res = c.manager.run_mission(mid)
    assert res["status"] == "failed"
    assert "aucun" in c.manager.get_mission(mid)["error"].lower()
