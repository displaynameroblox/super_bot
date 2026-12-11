import asyncio
import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from Ai import phone_model
from Ai.universal import contracts as c
from Ai.universal.host import Host, ProtocolError
from Ai.universal.http import create_app
from Ai.universal.runtime import OpenRouterToolProvider, Runtime
from Ai.universal.security import Principal, digest
from Ai.universal.store import Store
from Ai.universal.tool_turns import TransientToolProviderError


def call(name, number, arguments='{"limit":1}'):
    return {"id": f"call_{number}", "type": "function",
            "function": {"name": name, "arguments": arguments}}


class ScriptedProvider:
    def __init__(self, *turns):
        self.turns = iter(turns)
        self.requests = []

    async def generate_tools(self, messages, tools):
        self.requests.append((list(messages), tools))
        turn = next(self.turns)
        if isinstance(turn, Exception):
            raise turn
        return turn


@pytest.fixture
def setup(tmp_path):
    principal = Principal("owner", digest("test-bootstrap"), "controller",
                          permissions=frozenset({"tool.read_knowledge", "tool.read_events"}),
                          models=frozenset({"tools"}))
    store = Store(tmp_path / "sbp.db")
    host = Host(store, [principal])
    token = host.start_session("test-bootstrap", c.SessionRequest())["access_token"]
    host.invoke(token, "register_agent", req=c.AgentRequest(id="worker", name="Worker"))
    try:
        yield host, token, Runtime(host)
    finally:
        store.close()


def test_multi_step_tool_run_recovers_and_persists_progress(setup):
    host, token, runtime = setup
    host.invoke(token, "put_knowledge", agent_id="worker",
                req=c.KnowledgeRequest(source="memory", content="Bring a torch", provenance="test"))
    provider = ScriptedProvider(
        {"tool_calls": [call("read_knowledge", 1, '{"limit":0}')]},
        TransientToolProviderError(0),
        {"tool_calls": [call("read_knowledge", 2), call("read_events", 3)]},
        {"content": "Bring a torch."},
    )
    runtime.register_tool_model("tools", provider, permissions=frozenset({"read_knowledge", "read_events"}))
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(host, runtime), base_url="https://localhost") as client:
        prefix = "/sbp/v0.1"
        assert client.get(f"{prefix}/models", headers=headers).json() == {"routes": ["tools"]}
        response = client.post(f"{prefix}/agents/worker/tasks", headers=headers,
                               json={"goal": "Check my notes and recent events", "model": "tools"})
        assert response.status_code == 200, response.text
        task = response.json()
        assert task["state"] == "completed"
        assert task["response"] == "Bring a torch."
        assert client.get(f"{prefix}/agents/worker/tasks", headers=headers).json() == [task]

    assert json.loads(provider.requests[1][0][-1]["content"])["error"] == "invalid_arguments"
    assert "Bring a torch" in provider.requests[-1][0][-2]["content"]
    assert provider.requests[-1][0][-1]["content"] == '{"items": []}'
    assert host.store.get("task_tool_progress", task["id"]) == {"attempts": 4, "tool_calls": 3, "retries": 1}


def test_undeclared_tools_cannot_read_context_or_files(setup):
    host, token, runtime = setup
    host.principals["owner"] = replace(host.principals["owner"], permissions=frozenset({"tool.read_events"}))
    provider = ScriptedProvider(
        {"tool_calls": [call("read_knowledge", 1), call("read_file", 2, '{"path":"../.env"}')]},
        {"content": "Permission denied."},
    )
    runtime.register_tool_model("tools", provider, permissions=frozenset({"read_events", "read_knowledge"}))
    result = asyncio.run(runtime.run(token, "worker", c.TaskRequest(goal="Read", model="tools")))
    assert result["state"] == "completed"
    assert [t["function"]["name"] for t in provider.requests[0][1]] == ["read_events"]
    assert [json.loads(m["content"])["error"] for m in provider.requests[-1][0][-2:]] == ["tool_not_permitted"] * 2


def test_cancelled_tool_run_fails_and_releases_slot(setup):
    host, token, runtime = setup

    async def scenario():
        started = asyncio.Event()

        class BlockingProvider:
            async def generate_tools(self, messages, tools):
                started.set()
                await asyncio.Future()

        runtime.register_tool_model("tools", BlockingProvider(), permissions=frozenset({"read_events"}))
        work = asyncio.create_task(runtime.run(token, "worker", c.TaskRequest(goal="Wait", model="tools")))
        await asyncio.wait_for(started.wait(), 2)
        task = host.invoke(token, "tasks", agent_id="worker")[0]
        assert runtime.cancel_tool_run(token, "worker", task["id"])
        with pytest.raises(asyncio.CancelledError):
            await work
        result = host.invoke(token, "tasks", agent_id="worker")[0]
        assert result["error"]["code"] == "task_interrupted"
        assert not runtime.active and not runtime.running_tools

    asyncio.run(scenario())


def test_tool_retry_budget_is_bounded(setup):
    host, token, runtime = setup
    provider = ScriptedProvider(TransientToolProviderError(0), TransientToolProviderError(0))
    runtime.register_tool_model("tools", provider, permissions=frozenset({"read_events"}))
    with pytest.raises(ProtocolError) as exc:
        asyncio.run(runtime.run(token, "worker", c.TaskRequest(goal="Retry", model="tools")))
    assert exc.value.body["error"]["code"] == "model_failed"
    result = host.invoke(token, "tasks", agent_id="worker")[0]
    assert result["state"] == "failed"
    assert len(provider.requests) == 2


def test_openrouter_tool_request_uses_free_model_and_no_paid_fallback(monkeypatch):
    client_type = httpx.AsyncClient
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        assert request.url == "https://openrouter.ai/api/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer mocked-key"
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call("read_events", 1)]}}]})

    monkeypatch.setenv("OPENROUTER_API_KEY", "mocked-key")
    monkeypatch.setenv("OPENROUTER_MODEL_NAME", "openai/gpt-oss-120b:free")
    monkeypatch.setattr(phone_model.httpx, "AsyncClient",
                        lambda **kwargs: client_type(transport=httpx.MockTransport(respond), **kwargs))
    provider = OpenRouterToolProvider()
    tools = [{"type": "function", "function": {"name": "read_events"}}]
    result = asyncio.run(provider.generate_tools([{"role": "user", "content": "Read events"}], tools))
    assert result["tool_calls"] == [call("read_events", 1)]
    assert requests[0]["model"] == "openai/gpt-oss-120b:free"
    assert requests[0]["tools"] == tools and requests[0]["provider"] == {"require_parameters": True}
    assert "models" not in requests[0]
    monkeypatch.setenv("OPENROUTER_MODEL_NAME", "openai/gpt-oss-120b")
    with pytest.raises(phone_model.PhoneModelError, match="explicit :free"):
        asyncio.run(provider.generate_tools([], tools))
    assert len(requests) == 1


def test_restart_keeps_tool_checkpoint_without_replaying(tmp_path):
    path = tmp_path / "sbp.db"
    principal = Principal("owner", digest("test-bootstrap"), "controller", models=frozenset({"tools"}))
    store = Store(path)
    host = Host(store, [principal])
    token = host.start_session("test-bootstrap", c.SessionRequest())["access_token"]
    host.invoke(token, "register_agent", req=c.AgentRequest(id="worker", name="Worker"))
    task = host.invoke(token, "create_task", agent_id="worker", req=c.TaskRequest(goal="Wait", model="tools"))
    Runtime(host)._checkpoint(task["id"], 1, 1, 0)
    store.close()

    store = Store(path)
    try:
        restarted = Host(store, [principal])
        result = restarted.invoke(token, "tasks", agent_id="worker")[0]
        assert result["error"]["code"] == "host_restarted"
        assert store.get("task_tool_progress", task["id"]) == {"attempts": 1, "tool_calls": 1, "retries": 0}
    finally:
        store.close()


def test_tool_budget_denies_oversized_batch(setup):
    host, token, runtime = setup
    provider = ScriptedProvider({"tool_calls": [call("read_events", i) for i in range(9)]})
    runtime.register_tool_model("tools", provider, permissions=frozenset({"read_events"}))
    with pytest.raises(ProtocolError) as exc:
        asyncio.run(runtime.run(token, "worker", c.TaskRequest(goal="Read", model="tools")))
    assert exc.value.body["error"]["code"] == "quota_exceeded"
    result = host.invoke(token, "tasks", agent_id="worker")[0]
    assert host.store.get("task_tool_progress", result["id"])["tool_calls"] == 0
