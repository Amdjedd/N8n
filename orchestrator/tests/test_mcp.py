import io
import json

from fastapi.testclient import TestClient

from aiorg.api import create_app
from aiorg.integrations.mcp import TOOLS, McpServer
from tests.conftest import make_container


class ApiAdapter:
    """Adaptateur : relaie les appels MCP vers l'API FastAPI en mémoire."""

    def __init__(self, client):
        self.c = client
        self.h = {"Authorization": "Bearer test-token"}

    def get(self, path):
        r = self.c.get(path, headers=self.h)
        r.raise_for_status()
        return r.json()

    def post(self, path, body):
        r = self.c.post(path, json=body, headers=self.h)
        r.raise_for_status()
        return r.json()


def rpc(server, method, params=None, mid=1):
    return server.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def test_no_approval_or_permission_tools_exposed():
    names = {t["name"] for t in TOOLS}
    for forbidden in ("approve", "reject", "grant", "permission", "delete", "killswitch"):
        assert not any(forbidden in n for n in names)


def test_mcp_protocol_and_tools():
    c = make_container()
    server = McpServer(ApiAdapter(TestClient(create_app(c))))
    init = rpc(server, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "t", "version": "1"}})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = rpc(server, "tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == {t["name"] for t in TOOLS}
    agents = json.loads(rpc(server, "tools/call", {"name": "aiorg_list_agents", "arguments": {}})
                        ["result"]["content"][0]["text"])
    assert any(a["id"] == "network-expert" for a in agents)
    err = rpc(server, "tools/call", {"name": "aiorg_get_mission", "arguments": {"mission_id": "nope"}})
    assert err["result"]["isError"] is True
    assert rpc(server, "tools/call", {"name": "approve_everything"})["error"]["code"] == -32602
    assert rpc(server, "resources/list")["error"]["code"] == -32601


def test_stdio_loop():
    c = make_container()
    server = McpServer(ApiAdapter(TestClient(create_app(c))))
    inp = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\nnot json\n')
    out = io.StringIO()
    server.serve(inp, out)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0]["result"] == {} and lines[1]["error"]["code"] == -32700
