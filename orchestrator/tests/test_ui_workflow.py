"""Grand workflow global : fidélité au code réel, API, trace d'exécution, sécurité de la page."""
import importlib
import re
from pathlib import Path

from fastapi.testclient import TestClient

from aiorg.api import create_app
from aiorg.ui.topology import EDGES, MODEL_NODES, NODES, ZONES
from tests.conftest import ROOT, make_container
from tests.test_verification import wazuh_responder

AUTH = {"Authorization": "Bearer test-token"}
STATIC = Path(__file__).resolve().parents[1] / "aiorg" / "ui" / "static"


def _resolve(ref: str) -> bool:
    kind, _, target = ref.partition(":")
    if kind == "file":
        return (ROOT / target).exists()
    module, _, attr = target.partition(":")
    obj = importlib.import_module(module)
    for part in filter(None, attr.split(".")):
        obj = getattr(obj, part)
    return True


def test_every_component_maps_to_real_code_or_file():
    missing = []
    for n in NODES:
        for ref in n["code"]:
            try:
                ok = _resolve(ref)
            except (ImportError, AttributeError):
                ok = False
            if not ok:
                missing.append((n["id"], ref))
        # un bloc « implémenté » doit pointer vers du code ou un fichier réel
        if n["impl"] == "implemented" and n["kind"] not in ("external",):
            assert n["code"], f"{n['id']} : bloc implémenté sans référence de code"
    assert not missing, missing


def test_graph_is_one_connected_global_workflow():
    ids = {n["id"] for n in NODES} | {"model:" + m[0] for m in MODEL_NODES}
    assert len(ids) == len(NODES) + len(MODEL_NODES), "identifiants dupliqués"
    for e in EDGES:
        assert e["source"] in ids and e["target"] in ids, e["id"]
    assert len({e["id"] for e in EDGES}) == len(EDGES)
    zones = {z["id"] for z in ZONES}
    assert {"A", "B", "C", "D", "E", "F", "G", "H1", "H2", "I"} <= zones
    assert {n["zone"] for n in NODES} <= zones
    # graphe connexe (non orienté) : un seul grand workflow, pas de sous-graphes isolés
    adj = {i: set() for i in ids}
    for e in EDGES:
        adj[e["source"]].add(e["target"])
        adj[e["target"]].add(e["source"])
    for model, parent in (("model:qwen3:30b-a3b", "ollama"), ("model:qwen3:8b", "ollama"),
                          ("model:nomic-embed-text", "embeddings"), ("model:gemma3:12b", "ollama")):
        adj[model].add(parent)
        adj[parent].add(model)
    seen, todo = set(), ["telegram_bot"]
    while todo:
        x = todo.pop()
        if x not in seen:
            seen.add(x)
            todo += list(adj[x] - seen)
    assert seen == ids, sorted(ids - seen)
    # éléments exigés
    for required in ("telegram_bot", "tg_approval", "manager_plan", "manager_run", "manager_synth", "registry",
                     "consult", "questions", "debate", "router", "ollama", "postgres", "pgvector", "memory",
                     "verify_engine", "verifier", "corrections", "vreport", "gate", "denied", "approvals",
                     "n8n_exec", "n8n_wazuh", "audit", "backups", "rotation", "restore_test"):
        assert required in ids, required
    # embranchements conditionnels et boucles présents
    assert any(e["cond"] for e in EDGES) and any(e["kind"] == "loop" for e in EDGES)
    assert any(e["kind"] == "error" for e in EDGES)


def test_ui_page_and_static_are_served_with_strict_csp():
    c = make_container()
    client = TestClient(create_app(c))
    r = client.get("/ui")
    assert r.status_code == 200 and "Workflow global" in r.text
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    for name in ("app.js", "app.css", "favicon.svg"):
        assert client.get(f"/ui/static/{name}").status_code == 200
    assert client.get("/ui/static/../../config.py").status_code == 404
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"(src|href)=\"https?://", html), "aucune ressource externe (CDN)"
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "eval(" not in js and "localStorage.setItem(\"aiorg.token\"" not in js


def test_ui_api_requires_token_and_returns_live_topology(owner):
    c = make_container()
    client = TestClient(create_app(c))
    assert client.get("/ui/api/topology").status_code == 401
    t = client.get("/ui/api/topology", headers=AUTH).json()
    nodes = {n["id"]: n for n in t["nodes"]}
    # agents dynamiques issus du registre réel ; vérificateur et Manager traités à part
    assert "agent:network-expert" in nodes and "agent:verifier" not in nodes
    assert nodes["verifier"]["status"] == "active" and "memory.read" in nodes["verifier"]["detail"]
    # en mode simulé, rien n'est présenté comme un modèle réel actif
    assert t["llm_mode"] == "mock"
    assert nodes["model:qwen3:30b-a3b"]["status"] == "inactive" and "simulé" in nodes["model:qwen3:30b-a3b"]["detail"]
    assert nodes["claude"]["status"] == "inactive"
    assert nodes["resume"]["status"] == "planned" and nodes["lab"]["status"] == "planned"
    assert nodes["backups"]["status"] == "unknown"  # aucun signal : jamais présenté comme actif
    for e in t["edges"]:
        assert e["source"] in nodes and e["target"] in nodes
    # arrêt d'urgence visible comme erreur
    c.commands.handle("/killswitch", owner)
    t = client.get("/ui/api/topology?force=true", headers=AUTH).json()
    assert {n["id"]: n for n in t["nodes"]}["killswitch"]["status"] == "error"


def test_heartbeat_from_backup_scripts_updates_supervision():
    c = make_container()
    client = TestClient(create_app(c))
    assert client.post("/supervision/heartbeat", json={"component": "backup", "ok": True}).status_code == 401
    r = client.post("/supervision/heartbeat", headers=AUTH,
                    json={"component": "backup", "ok": True, "detail": "aiorg-x.zip vérifiée"})
    assert r.status_code == 200
    assert client.post("/supervision/heartbeat", headers=AUTH,
                       json={"component": "rm -rf", "ok": True}).status_code == 422
    t = client.get("/ui/api/topology?force=true", headers=AUTH).json()
    b = {n["id"]: n for n in t["nodes"]}["backups"]
    assert b["status"] == "active" and "aiorg-x.zip" in b["detail"]
    assert any(e["event"] == "supervision.heartbeat" for e in c.audit.tail(3))


def test_trace_reflects_real_mission_events_and_maps_to_graph(owner):
    c = make_container(wazuh_responder())
    client = TestClient(create_app(c))
    mid = c.manager.create_mission("Audit de l'exposition Wazuh du lab", owner, mode="consult",
                                   agent_ids=["network-expert", "cyber-expert"])
    c.manager.run_mission(mid)
    assert client.get(f"/ui/api/missions/{mid}/trace").status_code == 401
    tr = client.get(f"/ui/api/missions/{mid}/trace", headers=AUTH).json()
    types = [e["type"] for e in tr["events"]]
    for needed in ("mission.created", "plan", "task", "response", "llm", "verify", "verification",
                   "arbitration", "arbitration.result",
                   "verification.decision", "correction_request", "correction", "verification.completed",
                   "verification.disposition", "report", "mission.completed"):
        assert needed in types, needed
    # ordre réel : réponses -> vérification -> correction -> synthèse/rapport
    assert types.index("verify") > types.index("response")
    assert types.index("correction_request") > types.index("verify")
    assert types.index("report") > types.index("correction")
    assert tr["mission"]["verification"]["status"] == "completed"
    # quel modèle, quel agent : depuis la table usage
    llm = [e for e in tr["events"] if e["type"] == "llm"]
    assert {e["agent"] for e in llm} >= {"manager", "network-expert", "cyber-expert", "verifier"}
    assert all(e["model"] == "mock/mock-model" for e in llm)
    # chaque bloc/connexion animé existe dans le graphe affiché (le graphe reflète le système réel)
    topo = client.get("/ui/api/topology", headers=AUTH).json()
    nodes = {n["id"] for n in topo["nodes"]}
    edges = {e["id"] for e in topo["edges"]}
    mock_models = {"model:mock-model"}  # modèle simulé : pas de bloc de modèle réel
    for e in tr["events"]:
        assert set(e["nodes"]) - mock_models <= nodes, (e["type"], set(e["nodes"]) - nodes)
        for x in e["edges"]:
            assert x["id"] in edges or x["id"].endswith(">model:mock-model"), (e["type"], x["id"])
        for d in e["dyn"]:
            assert d["source"] in nodes and d["target"] in nodes
    assert [e["seq"] for e in tr["events"]] == list(range(len(tr["events"])))
    missions = client.get("/ui/api/missions", headers=AUTH).json()
    assert missions[0]["id"] == mid


def test_trace_shows_inter_agent_dialogue_and_approvals(owner):
    c = make_container()
    spec = c.registry.get("cyber-expert")
    c.registry.set_permissions("cyber-expert", spec.permissions + ["offensive.lab"], owner)
    r = c.commands.handle("Fais débattre trois spécialistes sur l'exposition SSH du lab", owner)
    client = TestClient(create_app(c))
    tr = client.get(f"/ui/api/missions/{r.mission_id}/trace", headers=AUTH).json()
    types = [e["type"] for e in tr["events"]]
    assert "question" in types and "answer" in types and "challenge" in types and "review" in types
    q = next(e for e in tr["events"] if e["type"] == "question")
    assert q["dyn"] and q["dyn"][0]["source"].startswith("agent:") and q["dyn"][0]["target"].startswith("agent:")
    assert "approval.requested" in types and "action_proposal" in types
    assert client.get("/ui/api/missions/inconnue/trace", headers=AUTH).status_code == 404
