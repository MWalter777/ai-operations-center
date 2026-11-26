"""Async execution lifecycle, plan drafts, cancellation, persistence, stats and workspace files."""

import asyncio
import json
import os
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from core.model_gateway import ModelGateway, ProviderRegistry
from core.model_gateway.providers import MockProvider
from core.orchestrator import (
    Execution,
    ExecutionEngine,
    ExecutionManager,
    ExecutionRegistry,
    ExecutionStatus,
    ExecutionStore,
    Orchestrator,
    TaskStatus,
    mark_interrupted,
)
from core.orchestrator.execution import ExecutionRequest
from main import _recover_interrupted, app
from routers.models import get_model_gateway
from routers.orchestrator import get_workspace_root

from .test_execution import OBJECTIVE, AgentStub, make_execution, task

BASE = "/api/v1/orchestrator"
TERMINAL = {"completed", "completed_with_errors", "failed", "cancelled", "interrupted"}


def gateway_with(*providers):
    registry = ProviderRegistry()
    for p in providers:
        registry.register(p)
    return ModelGateway(registry)


def wait_until(client, execution_id, statuses=TERMINAL, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"{BASE}/executions/{execution_id}").json()
        if data["status"] in statuses:
            return data
        time.sleep(0.02)
    raise AssertionError(f"execution stayed {data['status']}")


@pytest.fixture
def stub():
    return AgentStub([task("a", agent="researcher"), task("b", ["a"]), task("c", ["b"], agent="reviewer")])


@pytest.fixture
def client(stub, tmp_path):
    original = (app.state.execution_registry, app.state.execution_manager)
    store = ExecutionStore(tmp_path / "history.db")
    app.state.execution_registry = ExecutionRegistry(store=store)
    app.state.execution_manager = ExecutionManager(app.state.execution_registry)
    app.dependency_overrides[get_model_gateway] = lambda: gateway_with(stub, MockProvider())
    app.dependency_overrides[get_workspace_root] = lambda: tmp_path / "ws"
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    app.state.execution_registry, app.state.execution_manager = original


START = {"objective": OBJECTIVE, "provider": "stub", "model": "stub-1"}


# --- async start --------------------------------------------------------------------


def test_async_start_returns_immediately_then_completes(client, stub):
    stub.delays = {"a": 0.2}
    response = client.post(f"{BASE}/executions", json=START)

    assert response.status_code == 202
    started = response.json()
    assert started["status"] in {"planning", "pending", "running"}
    assert started["error"] is None
    final = wait_until(client, started["execution_id"])
    assert final["status"] == "completed"
    assert final["progress"] == 100.0
    assert final["planning"]["source"] == "generated"
    assert [t["status"] for t in final["tasks"]] == ["completed"] * 3
    assert final["report"]


def test_progress_is_visible_while_running(client, stub):
    stub.delays = {"a": 0.4}
    execution_id = client.post(f"{BASE}/executions", json=START).json()["execution_id"]
    live = wait_until(client, execution_id, {"running"})

    assert live["counts"]["running"] == 1
    assert live["tasks"][0]["status"] == "running" and live["tasks"][0]["started_at"]
    assert 0 <= live["progress"] < 100
    wait_until(client, execution_id)


def test_async_with_mock_provider(client):
    data = client.post(f"{BASE}/executions", json={**START, "provider": "mock", "model": "mock-model"}).json()
    final = wait_until(client, data["execution_id"])

    assert final["status"] == "completed"
    assert len(final["tasks"]) == 5


def test_background_planning_failure_is_recorded(client, stub):
    stub.plan = "not json at all"
    execution_id = client.post(f"{BASE}/executions", json=START).json()["execution_id"]
    final = wait_until(client, execution_id)

    assert final["status"] == "failed"
    assert final["error"]["code"] == "invalid_model_response"
    assert final["tasks"] == []


def test_start_validation(client):
    assert client.post(f"{BASE}/executions", json={"objective": OBJECTIVE}).status_code == 422
    assert client.post(f"{BASE}/executions", json={"plan_id": "x", **START}).status_code == 422
    assert client.post(f"{BASE}/executions", json={**START, "max_concurrency": 11}).status_code == 422
    unknown = client.post(f"{BASE}/executions", json={**START, "provider": "nope"})
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "provider_not_found"


# --- plan review then approve -----------------------------------------------------------


def test_plan_draft_review_and_approve(client, stub):
    draft = client.post(f"{BASE}/plans", json={**START, "max_concurrency": 2})
    assert draft.status_code == 201
    body = draft.json()
    assert [t["id"] for t in body["plan"]["tasks"]] == ["a", "b", "c"]
    assert body["plan_id"] and body["expires_at"] and body["attempts"] == 1
    assert stub.calls == []  # planning only, no agent ran

    started = client.post(f"{BASE}/executions", json={"plan_id": body["plan_id"]})
    assert started.status_code == 202
    final = wait_until(client, started.json()["execution_id"])
    assert final["status"] == "completed"
    assert final["planning"]["source"] == "approved_draft"
    assert final["planning"]["usage"] == {"input_tokens": 50, "output_tokens": 20}  # server-side numbers
    assert final["max_concurrency"] == 2
    assert [t["id"] for t in final["tasks"]] == ["a", "b", "c"]

    reused = client.post(f"{BASE}/executions", json={"plan_id": body["plan_id"]})
    assert reused.status_code == 404 and reused.json()["error"]["code"] == "plan_not_found"


def test_plan_draft_errors_match_plan_endpoint(client, stub):
    stub.plan = '{"summary": "x", "tasks": [{"id": "a", "title": "A", "description": "d", "agent_type": "qa", "dependencies": ["a"]}]}'
    response = client.post(f"{BASE}/plans", json=START)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "invalid_plan"


# --- cancellation and limits --------------------------------------------------------


def test_cancel_running_execution(client, stub):
    stub.delays = {"a": 5}
    execution_id = client.post(f"{BASE}/executions", json=START).json()["execution_id"]
    wait_until(client, execution_id, {"running"})

    assert client.post(f"{BASE}/executions/{execution_id}/cancel").status_code == 202
    final = wait_until(client, execution_id)
    assert final["status"] == "cancelled"
    assert final["error"]["code"] == "cancelled"
    assert [t["status"] for t in final["tasks"]] == ["cancelled"] * 3
    assert final["counts"]["cancelled"] == 3
    assert "Cancelled by request" in final["report"]

    again = client.post(f"{BASE}/executions/{execution_id}/cancel")
    assert again.status_code == 409 and again.json()["error"]["code"] == "execution_not_active"
    assert client.post(f"{BASE}/executions/{uuid.uuid4().hex}/cancel").status_code == 404


def test_cancel_keeps_finished_tasks(client, stub):
    stub.delays = {"b": 5}
    execution_id = client.post(f"{BASE}/executions", json=START).json()["execution_id"]
    deadline = time.monotonic() + 5
    while client.get(f"{BASE}/executions/{execution_id}").json()["tasks"][1:2] and \
            client.get(f"{BASE}/executions/{execution_id}").json()["tasks"][1]["status"] != "running":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    client.post(f"{BASE}/executions/{execution_id}/cancel")
    final = wait_until(client, execution_id)

    assert [t["status"] for t in final["tasks"]] == ["completed", "cancelled", "cancelled"]
    assert final["tasks"][0]["output"] == "output of a"


async def test_execution_timeout_cancels_the_run():
    stub = AgentStub(delays={"a": 5})
    registry = ExecutionRegistry()
    manager = ExecutionManager(registry, execution_timeout=0.2)
    gateway = gateway_with(stub)
    execution = make_execution([task("a"), task("b", ["a"])])
    manager.start(execution, orchestrator=Orchestrator(gateway), engine=ExecutionEngine(gateway))
    await asyncio.sleep(0.6)

    assert execution.status == ExecutionStatus.CANCELLED
    assert execution.error.code == "execution_timeout"
    assert {t.status for t in execution.tasks} == {TaskStatus.CANCELLED}


async def test_cancel_during_planning():
    class SlowPlanner(AgentStub):
        async def generate(self, request):
            if "planning component" in request.messages[0].content:
                await asyncio.sleep(5)
            return await super().generate(request)

    gateway = gateway_with(SlowPlanner())
    manager = ExecutionManager(ExecutionRegistry())
    request = ExecutionRequest(objective=OBJECTIVE, provider="stub", model="m")
    execution = Execution.planning_for(request, 3)
    manager.start(execution, orchestrator=Orchestrator(gateway), engine=ExecutionEngine(gateway), plan_request=request)
    await asyncio.sleep(0.05)
    assert execution.status == ExecutionStatus.PLANNING

    manager.request_cancel(execution.execution_id)
    await asyncio.sleep(0.05)
    assert execution.status == ExecutionStatus.CANCELLED
    assert execution.tasks == []


async def test_shutdown_marks_running_executions_interrupted():
    stub = AgentStub(delays={"a": 5})
    gateway = gateway_with(stub)
    manager = ExecutionManager(ExecutionRegistry())
    execution = make_execution([task("a")])
    manager.start(execution, orchestrator=Orchestrator(gateway), engine=ExecutionEngine(gateway))
    await asyncio.sleep(0.05)
    await manager.shutdown()

    assert execution.status == ExecutionStatus.INTERRUPTED
    assert execution.tasks[0].error.code == "interrupted"


# --- persistence -----------------------------------------------------------------


def test_history_survives_a_restart(client, tmp_path):
    execution_id = client.post(f"{BASE}/execute", json=START).json()["execution_id"]
    before = client.get(f"{BASE}/executions/{execution_id}").json()

    # A new process: fresh registry and store over the same database file.
    app.state.execution_registry = ExecutionRegistry(store=ExecutionStore(tmp_path / "history.db"))
    after = client.get(f"{BASE}/executions/{execution_id}")
    assert after.status_code == 200
    assert after.json() == before
    page = client.get(f"{BASE}/executions").json()
    assert page["total"] == 1 and page["items"][0]["execution_id"] == execution_id


def test_store_roundtrip_and_recovery(tmp_path):
    store = ExecutionStore(tmp_path / "s.db")
    done = make_execution([task("a")])
    done.status = ExecutionStatus.COMPLETED
    live = make_execution([task("a"), task("b", ["a"])])
    live.status = ExecutionStatus.RUNNING
    live.tasks[0].status = TaskStatus.RUNNING
    store.save(done)
    store.save(live)

    restarted = ExecutionStore(tmp_path / "s.db")
    assert restarted.load(done.execution_id).model_dump() == done.model_dump()
    assert _recover_interrupted(restarted) == 1
    recovered = restarted.load(live.execution_id)
    assert recovered.status == ExecutionStatus.INTERRUPTED
    assert [t.status for t in recovered.tasks] == [TaskStatus.CANCELLED, TaskStatus.CANCELLED]
    assert recovered.error.code == "interrupted"
    assert "Interrupted" in recovered.report
    assert _recover_interrupted(restarted) == 0
    assert restarted.load(uuid.uuid4().hex) is None


def test_mark_interrupted_keeps_completed_tasks():
    execution = make_execution([task("a"), task("b", ["a"])])
    execution.status = ExecutionStatus.RUNNING
    execution.tasks[0].status = TaskStatus.COMPLETED
    mark_interrupted(execution)
    assert [t.status for t in execution.tasks] == [TaskStatus.COMPLETED, TaskStatus.CANCELLED]


def test_list_filter_and_pagination(client, stub):
    ids = [client.post(f"{BASE}/execute", json=START).json()["execution_id"] for _ in range(3)]
    stub.replies = {"a": json.dumps({"status": "failed", "summary": "no", "output": "no"})}
    failed_id = client.post(f"{BASE}/execute", json=START).json()["execution_id"]

    page = client.get(f"{BASE}/executions", params={"limit": 2}).json()
    assert page["total"] == 4 and len(page["items"]) == 2
    assert page["items"][0]["execution_id"] == failed_id  # newest first
    assert set(page["items"][0]) >= {"status", "objective", "counts", "usage", "progress", "agents", "tool_calls"}
    assert "tasks" not in page["items"][0]
    rest = client.get(f"{BASE}/executions", params={"limit": 2, "offset": 2}).json()
    assert [i["execution_id"] for i in rest["items"]] == list(reversed(ids))[1:]

    failed = client.get(f"{BASE}/executions", params={"status": "failed,cancelled"}).json()
    assert [i["execution_id"] for i in failed["items"]] == [failed_id]
    bad = client.get(f"{BASE}/executions", params={"status": "bogus"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_status"


def test_stats_are_computed_from_recorded_executions(client, stub):
    client.post(f"{BASE}/execute", json=START)
    stub.replies = {"b": json.dumps({"status": "failed", "summary": "no", "output": "missing data"})}
    client.post(f"{BASE}/execute", json=START)
    stats = client.get(f"{BASE}/stats").json()

    assert stats["executions_total"] == 2
    assert stats["by_status"] == {"completed": 1, "completed_with_errors": 1}
    assert stats["active"] == 0
    developer = next(a for a in stats["agents"] if a["agent_type"] == "developer")
    assert (developer["total"], developer["completed"], developer["failed"]) == (2, 1, 1)
    assert stats["recent_failures"][0]["code"] == "agent_reported_failure"
    assert stats["usage"]["input_tokens"] == 2 * 50 + 5 * 100


def test_stats_empty(client):
    stats = client.get(f"{BASE}/stats").json()
    assert stats["executions_total"] == 0 and stats["agents"] == [] and stats["recent_failures"] == []


# --- workspace preview and download -----------------------------------------------


@pytest.fixture
def files(client, tmp_path):
    execution_id = client.post(f"{BASE}/execute", json=START).json()["execution_id"]
    base = tmp_path / "ws" / execution_id
    (base / "src").mkdir(parents=True)
    (base / "src" / "app.py").write_text("print('hi')\n")
    (base / "page.html").write_text("<script>alert(1)</script>")
    (base / "blob.bin").write_bytes(b"\x00\x01\x02")
    (tmp_path / "secret.txt").write_text("host secret")
    os.symlink(tmp_path / "secret.txt", base / "link.txt")
    return execution_id


def test_preview_text_and_binary(client, files):
    ok = client.get(f"{BASE}/executions/{files}/files/content", params={"path": "src/app.py"}).json()
    assert ok == {"execution_id": files, "path": "src/app.py", "size_bytes": 12, "binary": False,
                  "content": "print('hi')\n", "truncated": False}
    binary = client.get(f"{BASE}/executions/{files}/files/content", params={"path": "blob.bin"}).json()
    assert binary["binary"] is True and binary["content"] is None


def test_download_is_an_attachment(client, files):
    response = client.get(f"{BASE}/executions/{files}/files/download", params={"path": "page.html"})
    assert response.status_code == 200
    assert response.content == b"<script>alert(1)</script>"
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [
        ("../../secret.txt", 400, "path_traversal"),
        ("/etc/passwd", 400, "absolute_path"),
        ("link.txt", 400, "path_outside_workspace"),
        ("src", 400, "not_a_file"),
        ("missing.txt", 404, "file_not_found"),
        ("C:/Windows/win.ini", 400, "invalid_path"),
    ],
)
def test_file_access_is_confined(client, files, tmp_path, path, status, code):
    for endpoint in ("content", "download"):
        response = client.get(f"{BASE}/executions/{files}/files/{endpoint}", params={"path": path})
        assert response.status_code == status, (endpoint, response.text)
        assert response.json()["error"]["code"] == code
        assert "host secret" not in response.text and str(tmp_path) not in response.text


def test_file_endpoints_need_a_known_execution(client):
    for endpoint in ("content", "download"):
        for bad in (uuid.uuid4().hex, "nope"):
            response = client.get(f"{BASE}/executions/{bad}/files/{endpoint}", params={"path": "a.txt"})
            assert response.status_code == 404


# --- provider and settings endpoints never leak secrets ----------------------------


def test_providers_endpoint(monkeypatch):
    monkeypatch.setattr(app.state.model_gateway.registry.get("ollama"), "base_url", "http://127.0.0.1:9")
    secret = "sk-ant-test-SECRET-xyz"
    monkeypatch.setattr(app.state.model_gateway.registry.get("anthropic"), "_api_key", secret)
    with TestClient(app) as client:
        response = client.get("/api/v1/models/providers")
    assert response.status_code == 200
    assert secret not in response.text
    providers = {p["name"]: p for p in response.json()}
    assert set(providers) == {"anthropic", "mock", "ollama", "openai"}
    assert providers["mock"]["kind"] == "demo" and providers["mock"]["supports_tools"] is False
    assert "No reasoning" in providers["mock"]["notes"]
    assert providers["anthropic"]["configured"] is True and providers["anthropic"]["supports_tools"] is True
    assert providers["ollama"]["reachable"] is False and providers["ollama"]["configured"] is False
    assert providers["openai"]["supports_tools"] is True


def test_settings_endpoint(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-very-secret")
    monkeypatch.setenv("ORCHESTRATOR_MAX_CONCURRENCY", "4")
    with TestClient(app) as client:
        response = client.get("/api/v1/system/settings")
    assert response.status_code == 200
    assert "sk-ant-very-secret" not in response.text
    data = response.json()
    assert data["execution"]["default_max_concurrency"] == 4
    assert data["persistence"]["backend"] == "sqlite"
    env = {e["name"]: e for e in data["environment"]}
    assert env["ANTHROPIC_API_KEY"] == {"name": "ANTHROPIC_API_KEY", "purpose": env["ANTHROPIC_API_KEY"]["purpose"],
                                        "secret": True, "is_set": True}
    agents = {a["agent_type"]: a for a in data["agents"]}
    assert agents["researcher"]["tools"] == [] and agents["researcher"]["write_scope"] is None
    assert agents["qa"]["write_scope"] == "tests/"
    assert data["runner"]["configured"] is False  # RUNNER_URL unset in tests
