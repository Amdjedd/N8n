import json
from types import SimpleNamespace

import httpx2 as httpx
import pytest

from aiorg.budget import BudgetExceeded, MissionBudget, MissionLimits
from aiorg.routing import ModelRouter, NoModelAvailable, estimate_complexity
from aiorg.routing.providers import (ClaudeProvider, LLMRequest, LLMResult, OllamaProvider, ProviderError,
                                     ProviderRefusal)


class FakeProvider:
    def __init__(self, name, paid=False, fail=False, models=None, cost=0.0):
        self.name, self.paid, self.fail, self.models, self.cost = name, paid, fail, models, cost
        self.calls = 0

    def available(self):
        return True

    def has_model(self, m):
        return self.models is None or m in self.models

    def estimate_cost(self, model, chars, max_tokens):
        return self.cost

    def generate(self, model, req):
        self.calls += 1
        if self.fail:
            raise ProviderError("boom")
        return LLMResult(text="{}", provider=self.name, model=model, tokens_in=10, tokens_out=5, cost_usd=self.cost)


CFG = {"profiles": {"p": {"max_tokens": 100, "chain": ["claude/c-model", "ollama/small:1b", "ollama/missing:7b"]},
                    "analysis": {"chain": ["ollama/small:1b"]}},
       "circuit_breaker": {"failure_threshold": 1, "cooldown_s": 60},
       "escalation": {"high_complexity_profile": "p"}}


def req():
    return LLMRequest(system="s", messages=[{"role": "user", "content": "u"}])


def test_fallback_to_next_candidate():
    claude = FakeProvider("claude", paid=True, fail=True)
    ollama = FakeProvider("ollama", models={"small:1b"})
    r = ModelRouter(CFG, {"claude": claude, "ollama": ollama})
    res = r.generate(req(), "p")
    assert res.provider == "ollama" and claude.calls == 1
    # circuit ouvert : claude n'est plus appelé
    r.generate(req(), "p")
    assert claude.calls == 1


def test_local_only_excludes_paid():
    claude = FakeProvider("claude", paid=True)
    ollama = FakeProvider("ollama", models={"small:1b"})
    r = ModelRouter(CFG, {"claude": claude, "ollama": ollama})
    assert r.generate(req(), "p", local_only=True).provider == "ollama"
    assert claude.calls == 0


def test_not_installed_model_skipped_and_none_available():
    ollama = FakeProvider("ollama", models=set())
    r = ModelRouter(CFG, {"ollama": ollama})
    with pytest.raises(NoModelAvailable) as e:
        r.generate(req(), "p")
    assert any("non installé" in a for a in e.value.attempts)


def test_mission_budget_blocks_paid_and_limits_calls():
    claude = FakeProvider("claude", paid=True, cost=1.0)
    ollama = FakeProvider("ollama", models={"small:1b"})
    r = ModelRouter(CFG, {"claude": claude, "ollama": ollama})
    b = MissionBudget(MissionLimits(max_cost_usd=0.5, max_llm_calls=2))
    assert r.generate(req(), "p", budget=b).provider == "ollama"
    r.generate(req(), "p", budget=b)
    with pytest.raises(BudgetExceeded):
        r.generate(req(), "p", budget=b)


def test_daily_spend_guard():
    class Guard:
        def allows(self, est):
            return False

    claude = FakeProvider("claude", paid=True, cost=0.01)
    ollama = FakeProvider("ollama", models={"small:1b"})
    r = ModelRouter(CFG, {"claude": claude, "ollama": ollama}, spend_guard=Guard())
    assert r.generate(req(), "p").provider == "ollama"


def test_escalation():
    r = ModelRouter(CFG, {})
    assert r.resolve_profile("analysis", "high", True) == "p"
    assert r.resolve_profile("analysis", "high", False) == "analysis"
    assert r.resolve_profile("analysis", "medium", True) == "analysis"


def test_complexity():
    assert estimate_complexity("liste les ports") == "low"
    assert estimate_complexity("Réponse à incident ransomware sur Active Directory avec analyse forensique") == "high"


def test_ollama_provider_with_mock_transport():
    seen = {}

    def handler(request: httpx.Request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}, {"name": "nomic-embed-text:latest"}]})
        if request.url.path == "/api/chat":
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"message": {"content": '{"position": "ok"}'},
                                             "prompt_eval_count": 12, "eval_count": 3, "done_reason": "stop"})
        if request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[0.1] * 768]})
        return httpx.Response(404)

    p = OllamaProvider("http://ollama:11434", transport=httpx.MockTransport(handler))
    assert p.has_model("qwen3:8b") and p.has_model("nomic-embed-text") and not p.has_model("llama3:70b")
    r = p.generate("qwen3:8b", LLMRequest(system="sys", messages=[{"role": "user", "content": "hi"}],
                                          json_schema={"type": "object"}, max_tokens=50))
    assert r.text == '{"position": "ok"}' and r.tokens_in == 12 and r.cost_usd == 0
    body = seen["body"]
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["format"] == {"type": "object"} and body["stream"] is False
    assert body["options"]["num_predict"] == 50
    assert len(p.embed("nomic-embed-text", ["x"])[0]) == 768


class FakeAnthropic:
    def __init__(self, stop_reason="end_turn"):
        self.kwargs = None
        msgs = SimpleNamespace(create=self._create)
        self.messages = msgs
        self.beta = SimpleNamespace(messages=msgs)
        self.stop_reason = stop_reason

    def _create(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(
            stop_reason=self.stop_reason, model=kwargs["model"],
            stop_details=SimpleNamespace(category="cyber"),
            content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text='{"a":1}')],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=500, cache_read_input_tokens=0,
                                  cache_creation_input_tokens=0))


def test_claude_provider_request_shape_and_cost():
    fake = FakeAnthropic()
    p = ClaudeProvider({"claude-opus-5-5": {"input": 4.0, "output": 20.0}}, client=fake)
    r = p.generate("claude-opus-5-5", LLMRequest(system="sys", messages=[{"role": "user", "content": "x"}],
                                                 max_tokens=800, json_schema={"type": "object"}, effort="high"))
    k = fake.kwargs
    assert k["model"] == "claude-opus-5-5" and k["max_tokens"] == 800
    assert k["output_config"] == {"effort": "high", "format": {"type": "json_schema", "schema": {"type": "object"}}}
    assert "thinking" not in k  # pensée adaptative par défaut
    assert k["fallbacks"] == "default" and k["betas"] == ["server-side-fallback-2026-07-01"]
    assert r.text == '{"a":1}'
    assert r.cost_usd == pytest.approx((1000 * 4 + 500 * 20) / 1e6)


def test_claude_refusal_raises():
    p = ClaudeProvider({}, client=FakeAnthropic("refusal"), refusal_fallback=False)
    with pytest.raises(ProviderRefusal):
        p.generate("claude-opus-5-5", req())


def test_claude_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert not ClaudeProvider({}).available()
