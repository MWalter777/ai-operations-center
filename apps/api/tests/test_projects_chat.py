"""Projects (continuing work in a shared workspace) and chat."""

import sqlite3
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from core.chat import ChatStore
from core.model_gateway import GenerateResponse, Usage
from core.model_gateway.providers import MockProvider
from core.orchestrator import ExecutionEngine, ExecutionRegistry, ExecutionManager, ExecutionStore
from core.orchestrator.execution import Execution
from main import app
from routers.models import get_model_gateway
from routers.orchestrator import get_workspace_root

from .conftest import ExplodingProvider
from .test_agent_tools import ToolStub, write
from .test_agent_tools import gateway_with as tool_gateway
from .test_execution import OBJECTIVE, AgentStub, make_execution, task
from .test_lifecycle import gateway_with, wait_until

BASE = "/api/v1/orchestrator"
START = {"objective": OBJECTIVE, "provider": "stub", "model": "stub-1"}


class RecordingStub(AgentStub):
    """AgentStub that also records planner requests."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plan_requests = []

    async def generate(self, request):
        if "planning component" in request.messages[0].content:
            self.plan_requests.append(request)
        return await super().generate(request)


class ChatStub(MockProvider):
    name = "chatstub"

    def __init__(self):
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        return GenerateResponse(provider=self.name, model=request.model, content=f"reply {len(self.requests)}",
                                usage=Usage(input_tokens=7, output_tokens=3))


@pytest.fixture
def stub():
    return RecordingStub([task("a", agent="researcher"), task("b", ["a"])])


@pytest.fixture
def chat_stub():
    return ChatStub()


@pytest.fixture
def client(stub, chat_stub, tmp_path):
    saved = (app.state.execution_registry, app.state.execution_manager, app.state.chat_store)
    app.state.execution_registry = ExecutionRegistry(store=ExecutionStore(tmp_path / "h.db"))
    app.state.execution_manager = ExecutionManager(app.state.execution_registry)
    app.state.chat_store = ChatStore(tmp_path / "h.db")
    app.dependency_overrides[get_model_gateway] = lambda: gateway_with(stub, chat_stub, MockProvider(), ExplodingProvider())
    app.dependency_overrides[get_workspace_root] = lambda: tmp_path / "ws"
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    app.state.execution_registry, app.state.execution_manager, app.state.chat_store = saved


def first_run(client, tmp_path):
    run = client.post(f"{BASE}/execute", json=START).json()
    ws = tmp_path / "ws" / run["project_id"]
    ws.mkdir(parents=True)
    (ws / "app.py").write_text("def add(a, b):\n    return a + b\n")
    return run


# --- projects ------------------------------------------------------------------------


def test_every_new_execution_is_a_new_project(client, tmp_path):
    run = first_run(client, tmp_path)
    assert run["project_id"] == run["execution_id"]

    page = client.get("/api/v1/projects").json()
    assert page["total"] == 1
    project = page["items"][0]
    assert project["project_id"] == run["project_id"]
    assert project["name"] == OBJECTIVE[:79] + "…" if len(OBJECTIVE) > 80 else OBJECTIVE
    assert (project["executions"], project["active"], project["last_status"]) == (1, False, "completed")

    detail = client.get(f"/api/v1/projects/{run['project_id']}").json()
    assert [e["execution_id"] for e in detail["executions"]] == [run["execution_id"]]
    assert (detail["total_files"], detail["total_bytes"]) == (1, 32)


def test_continue_a_project_with_review(client, stub, tmp_path):
    run = first_run(client, tmp_path)
    pid = run["project_id"]

    draft = client.post(f"{BASE}/plans", json={**START, "objective": "Add a subtract function", "project_id": pid})
    assert draft.status_code == 201
    prompt = stub.plan_requests[-1].messages[-1].content
    assert prompt.startswith("Objective: Add a subtract function")
    assert "<project_context>" in prompt and OBJECTIVE in prompt
    assert "app.py (32 bytes)" in prompt and "def add(a, b):" in prompt

    started = client.post(f"{BASE}/executions", json={"plan_id": draft.json()["plan_id"]}).json()
    final = wait_until(client, started["execution_id"])
    assert final["status"] == "completed" and final["project_id"] == pid

    # Agents of the follow-up run also get the project context.
    agent_prompt = stub.calls[-1][2].messages[-1].content
    assert "continues an existing project" in agent_prompt and "def add(a, b):" in agent_prompt

    detail = client.get(f"/api/v1/projects/{pid}").json()
    assert [e["execution_id"] for e in detail["executions"]] == [final["execution_id"], run["execution_id"]]
    assert detail["project"]["executions"] == 2
    # The follow-up run sees (and lists) the project's files.
    files = client.get(f"{BASE}/executions/{final['execution_id']}/files").json()
    assert [f["path"] for f in files["files"]] == ["app.py"]


def test_continue_without_review_and_sync(client, stub, tmp_path):
    pid = first_run(client, tmp_path)["project_id"]
    started = client.post(f"{BASE}/executions", json={**START, "objective": "Second step", "project_id": pid}).json()
    assert started["project_id"] == pid
    wait_until(client, started["execution_id"])
    assert "<project_context>" in stub.plan_requests[-1].messages[-1].content

    sync = client.post(f"{BASE}/execute", json={**START, "objective": "Third step", "project_id": pid}).json()
    assert sync["project_id"] == pid
    assert "Run 2 (completed" in stub.plan_requests[-1].messages[-1].content
    assert client.get(f"/api/v1/projects/{pid}").json()["project"]["executions"] == 3


def test_a_project_runs_one_execution_at_a_time(client, stub, tmp_path):
    pid = first_run(client, tmp_path)["project_id"]
    stub.delays = {"a": 5}
    live = client.post(f"{BASE}/executions", json={**START, "project_id": pid}).json()
    wait_until(client, live["execution_id"], {"running"})

    for path, body in [("/executions", {**START, "project_id": pid}), ("/plans", {**START, "project_id": pid})]:
        busy = client.post(f"{BASE}{path}", json=body)
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "project_busy"
    assert client.get("/api/v1/projects").json()["items"][0]["active"] is True
    client.post(f"{BASE}/executions/{live['execution_id']}/cancel")
    wait_until(client, live["execution_id"])
    assert client.post(f"{BASE}/plans", json={**START, "project_id": pid}).status_code == 201


def test_project_errors(client):
    unknown = uuid.uuid4().hex
    for method, path, body in [
        ("post", f"{BASE}/plans", {**START, "project_id": unknown}),
        ("post", f"{BASE}/executions", {**START, "project_id": unknown}),
        ("get", f"/api/v1/projects/{unknown}", None),
        ("patch", f"/api/v1/projects/{unknown}", {"name": "x"}),
        ("get", f"/api/v1/projects/{unknown}/files", None),
    ]:
        response = getattr(client, method)(path, **({"json": body} if body else {}))
        assert response.status_code == 404, path
        assert response.json()["error"]["code"] == "project_not_found"
    assert client.post(f"{BASE}/plans", json={**START, "project_id": "../etc"}).status_code == 422
    assert client.get("/api/v1/projects/not-an-id").status_code == 404
    assert client.post(f"{BASE}/executions", json={"plan_id": "x", "project_id": unknown}).status_code == 422


def test_rename_and_project_files(client, tmp_path):
    pid = first_run(client, tmp_path)["project_id"]
    renamed = client.patch(f"/api/v1/projects/{pid}", json={"name": "  Calculator  "})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Calculator"
    assert client.get("/api/v1/projects").json()["items"][0]["name"] == "Calculator"
    assert client.patch(f"/api/v1/projects/{pid}", json={"name": ""}).status_code == 422

    preview = client.get(f"/api/v1/projects/{pid}/files/content", params={"path": "app.py"}).json()
    assert preview["content"].startswith("def add")
    download = client.get(f"/api/v1/projects/{pid}/files/download", params={"path": "app.py"})
    assert download.headers["content-disposition"].startswith("attachment;")
    traversal = client.get(f"/api/v1/projects/{pid}/files/content", params={"path": "../../h.db"})
    assert traversal.status_code == 400 and traversal.json()["error"]["code"] == "path_traversal"


async def test_tools_write_into_the_project_workspace(tmp_path):
    project_id = uuid.uuid4().hex
    (tmp_path / project_id).mkdir()
    (tmp_path / project_id / "old.txt").write_text("from run 1")
    stub = ToolStub(scripts={"d": [[write("new.txt", "from run 2")], '{"summary": "ok", "output": "ok"}']})
    execution = make_execution([task("d")])
    execution.provider, execution.project_id = stub.name, project_id
    await ExecutionEngine(tool_gateway(stub), workspace_root=tmp_path).run(execution)

    assert execution.status.value == "completed"
    assert sorted(p.name for p in (tmp_path / project_id).iterdir()) == ["new.txt", "old.txt"]
    assert not (tmp_path / execution.execution_id).exists()


def test_old_databases_are_migrated(tmp_path):
    path = tmp_path / "old.db"
    legacy = make_execution([task("a")])
    data = legacy.model_dump_json(exclude={"project_id"})
    conn = sqlite3.connect(path)
    conn.executescript("""CREATE TABLE executions (execution_id TEXT PRIMARY KEY, status TEXT NOT NULL,
        objective TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, created_at TEXT NOT NULL,
        finished_at TEXT, data TEXT NOT NULL);""")
    conn.execute("INSERT INTO executions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (legacy.execution_id, "completed", "o", "p", "m", legacy.created_at.isoformat(), None, data))
    conn.commit()
    conn.close()

    registry = ExecutionRegistry(store=ExecutionStore(path))
    assert registry.get(legacy.execution_id).project_id == legacy.execution_id
    assert [e.execution_id for e in registry.project_history(legacy.execution_id)] == [legacy.execution_id]
    assert registry.projects().total == 1


def test_project_id_defaults_to_execution_id():
    execution = Execution(execution_id="a" * 32, objective="o", provider="p", model="m", max_concurrency=1)
    assert execution.project_id == "a" * 32
    assert "project_context" not in execution.model_dump()


# --- chat -----------------------------------------------------------------------------


def new_chat(client, **extra):
    response = client.post("/api/v1/chat/conversations", json={"provider": "chatstub", "model": "m", **extra})
    assert response.status_code == 201, response.text
    return response.json()


def test_chat_roundtrip_and_persistence(client, chat_stub, tmp_path):
    conv = new_chat(client)
    assert conv["messages"] == [] and conv["project_id"] is None

    first = client.post(f"/api/v1/chat/conversations/{conv['conversation_id']}/messages", json={"content": "Hello there"})
    assert first.status_code == 200
    body = first.json()
    assert [(m["role"], m["content"]) for m in body["messages"]] == [("user", "Hello there"), ("assistant", "reply 1")]
    assert body["title"] == "Hello there"
    assert body["messages"][1]["provider"] == "chatstub" and body["usage"] == {"input_tokens": 7, "output_tokens": 3}

    client.post(f"/api/v1/chat/conversations/{conv['conversation_id']}/messages", json={"content": "Again"})
    sent = chat_stub.requests[-1].messages
    assert sent[0].role == "system" and "You have no tools" in sent[0].content
    assert [(m.role, m.content) for m in sent[1:]] == [("user", "Hello there"), ("assistant", "reply 1"), ("user", "Again")]

    # Stored in SQLite: a fresh store over the same file sees it.
    reloaded = ChatStore(tmp_path / "h.db").load(conv["conversation_id"])
    assert len(reloaded.messages) == 4
    listing = client.get("/api/v1/chat/conversations").json()
    assert listing["total"] == 1 and listing["items"][0]["message_count"] == 4
    assert listing["items"][0]["last_message"] == "reply 2"


def test_chat_with_project_context(client, chat_stub, tmp_path):
    pid = first_run(client, tmp_path)["project_id"]
    conv = new_chat(client, project_id=pid)
    client.post(f"/api/v1/chat/conversations/{conv['conversation_id']}/messages", json={"content": "What is in it?"})
    system = chat_stub.requests[-1].messages[0].content
    assert "<project_context>" in system and "def add(a, b):" in system and OBJECTIVE in system

    detached = client.patch(f"/api/v1/chat/conversations/{conv['conversation_id']}", json={"project_id": None})
    assert detached.json()["project_id"] is None
    client.post(f"/api/v1/chat/conversations/{conv['conversation_id']}/messages", json={"content": "And now?"})
    assert "<project_context>" not in chat_stub.requests[-1].messages[0].content


def test_chat_model_error_stores_nothing(client):
    conv = new_chat(client)
    client.patch(f"/api/v1/chat/conversations/{conv['conversation_id']}", json={"provider": "exploding"})
    failed = client.post(f"/api/v1/chat/conversations/{conv['conversation_id']}/messages", json={"content": "hi"})
    assert failed.status_code == 502
    assert client.get(f"/api/v1/chat/conversations/{conv['conversation_id']}").json()["messages"] == []


def test_chat_validation_and_lifecycle(client):
    assert client.post("/api/v1/chat/conversations", json={"provider": "nope", "model": "m"}).status_code == 404
    bad_project = client.post("/api/v1/chat/conversations",
                              json={"provider": "chatstub", "model": "m", "project_id": uuid.uuid4().hex})
    assert bad_project.status_code == 404 and bad_project.json()["error"]["code"] == "project_not_found"

    conv = new_chat(client)
    cid = conv["conversation_id"]
    assert client.post(f"/api/v1/chat/conversations/{cid}/messages", json={"content": ""}).status_code == 422
    renamed = client.patch(f"/api/v1/chat/conversations/{cid}", json={"title": "Ideas", "model": "m2"}).json()
    assert (renamed["title"], renamed["model"]) == ("Ideas", "m2")

    app.state.chat_service._busy.add(cid)
    try:
        busy = client.post(f"/api/v1/chat/conversations/{cid}/messages", json={"content": "x"})
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "conversation_busy"
    finally:
        app.state.chat_service._busy.discard(cid)

    assert client.delete(f"/api/v1/chat/conversations/{cid}").status_code == 204
    missing = client.get(f"/api/v1/chat/conversations/{cid}")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "conversation_not_found"
    assert client.delete(f"/api/v1/chat/conversations/{cid}").status_code == 404


def test_chat_with_mock_is_an_echo(client):
    conv = client.post("/api/v1/chat/conversations", json={"provider": "mock", "model": "mock-model"}).json()
    reply = client.post(f"/api/v1/chat/conversations/{conv['conversation_id']}/messages", json={"content": "ping"})
    assert reply.status_code == 200
    assert reply.json()["messages"][1]["content"]  # demo provider: canned/echo text, no reasoning


def test_chat_instructions(client, chat_stub, tmp_path):
    conv = new_chat(client, instructions="Answer like a pirate.")
    cid = conv["conversation_id"]
    assert conv["instructions"] == "Answer like a pirate."
    client.post(f"/api/v1/chat/conversations/{cid}/messages", json={"content": "Hi"})
    system = chat_stub.requests[-1].messages[0].content
    assert system.index("You have no tools") < system.index("Answer like a pirate.")
    assert "must never claim to have acted" in system

    updated = client.patch(f"/api/v1/chat/conversations/{cid}", json={"instructions": "Be brief."}).json()
    assert updated["instructions"] == "Be brief." and updated["title"] == "Hi"  # other fields untouched
    client.post(f"/api/v1/chat/conversations/{cid}/messages", json={"content": "Again"})
    system = chat_stub.requests[-1].messages[0].content
    assert "Be brief." in system and "pirate" not in system

    assert client.patch(f"/api/v1/chat/conversations/{cid}", json={"instructions": ""}).json()["instructions"] == ""
    client.post(f"/api/v1/chat/conversations/{cid}/messages", json={"content": "Third"})
    assert "The user set these instructions" not in chat_stub.requests[-1].messages[0].content

    too_long = client.patch(f"/api/v1/chat/conversations/{cid}", json={"instructions": "x" * 8001})
    assert too_long.status_code == 422


def test_conversations_saved_before_instructions_still_load(tmp_path):
    store = ChatStore(tmp_path / "old.db")
    from core.chat import Conversation
    legacy = Conversation(provider="mock", model="m")
    raw = legacy.model_dump(mode="json")
    raw.pop("instructions")
    store.save(legacy)
    with sqlite3.connect(tmp_path / "old.db") as db:
        cols = [r[1] for r in db.execute("PRAGMA table_info(conversations)")]
        data_col = next(c for c in cols if c not in ("conversation_id", "updated_at"))
        db.execute(f"UPDATE conversations SET {data_col} = ?", (__import__("json").dumps(raw),))
    assert store.load(legacy.conversation_id).instructions == ""


def test_chat_history_fits_the_model_window(client, chat_stub):
    async def window(model):
        return 1000  # tokens -> reply 256 (minimum), prompt (1000 - 256) * 3 = 2232 characters
    chat_stub.context_window = window
    conv = new_chat(client, instructions="Stay in character.")
    cid = conv["conversation_id"]
    for i in range(4):
        client.post(f"/api/v1/chat/conversations/{cid}/messages", json={"content": f"{i}" * 500})
    sent = chat_stub.requests[-1]
    assert "Stay in character." in sent.messages[0].content  # instructions are never cut
    assert sent.max_tokens == 256
    assert sum(len(m.content) for m in sent.messages) <= 2232
    assert len(sent.messages) < 1 + 2 * 3 + 1  # oldest turns dropped, not all history sent
    assert sent.messages[-1].content == "3" * 500

    too_long = client.post(f"/api/v1/chat/conversations/{cid}/messages", json={"content": "x" * 5000})
    assert too_long.status_code == 413 and too_long.json()["error"]["code"] == "message_too_long"
    assert "Batch" in too_long.json()["error"]["message"]
    streamed = client.post(f"/api/v1/chat/conversations/{cid}/messages/stream", json={"content": "x" * 5000})
    assert streamed.status_code == 413
    assert len(client.get(f"/api/v1/chat/conversations/{cid}").json()["messages"]) == 8  # nothing stored
    assert client.post(f"/api/v1/chat/conversations/{cid}/messages",
                       json={"content": "y" * 100_001}).status_code == 422
