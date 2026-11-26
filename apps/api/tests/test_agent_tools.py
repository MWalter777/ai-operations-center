"""Agent tool loop through the real engine, workspace and API. Models are stubs or mocked HTTP."""

import asyncio
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from core.agents import AgentContext, AgentTask, ModelSettings, default_agents
from core.model_gateway import (
    GenerateRequest,
    GenerateResponse,
    ModelGateway,
    ModelProvider,
    ProviderRegistry,
    Role,
    ToolCall,
    Usage,
)
from core.model_gateway.providers import AnthropicProvider, MockProvider
from core.orchestrator import ExecutionEngine, ExecutionRegistry, ExecutionStatus, TaskStatus
from core.tools import ToolRegistry, WriteFileTool
from main import app
from routers.models import get_model_gateway
from routers.orchestrator import get_workspace_root

from .test_anthropic import message_body
from .test_execution import OBJECTIVE, by_id, make_execution, task
from .test_tools import EchoTool


def final(summary="done", output="result", status="completed"):
    return json.dumps({"status": status, "summary": summary, "output": output})


def write(path, content="print('hi')\n"):
    return ("write_file", {"path": path, "content": content})


class ToolStub(ModelProvider):
    """Tool-capable stub. ``scripts[task_id]`` is a list of turns: a list of
    (tool_name, arguments) tuples for a tool-call turn, or a string for the final
    answer. Records every request per task and every tool result it was sent."""

    name = "toolstub"
    supports_tools = True

    def __init__(self, plan_tasks=(), scripts=None, delays=None):
        self.plan = json.dumps({"summary": "Stub plan", "tasks": list(plan_tasks)})
        self.scripts = scripts or {}
        self.delays = delays or {}
        self.requests: dict[str, list[GenerateRequest]] = {}
        self._counter = 0

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        if "planning component" in request.messages[0].content:
            return GenerateResponse(provider=self.name, model=request.model, content=self.plan,
                                    usage=Usage(input_tokens=50, output_tokens=20))
        task_id = re.search(r"Your task \((.+?)\):", request.messages[1].content).group(1)
        seen = self.requests.setdefault(task_id, [])
        seen.append(request)
        await asyncio.sleep(self.delays.get(task_id, 0))
        script = self.scripts.get(task_id, [])
        turn = script[len(seen) - 1] if len(seen) <= len(script) else final(f"done {task_id}")
        usage = Usage(input_tokens=100, output_tokens=10)
        if isinstance(turn, str):
            return GenerateResponse(provider=self.name, model=request.model, content=turn, usage=usage)
        calls = []
        for name, arguments in turn:
            self._counter += 1
            calls.append(ToolCall(id=f"call_{self._counter}", name=name, arguments=arguments))
        return GenerateResponse(provider=self.name, model=request.model, content="", tool_calls=calls,
                                usage=usage, finish_reason="tool_calls")

    def tool_results_sent(self, task_id):
        return [json.loads(r.content) for m in self.requests[task_id][-1].messages
                if m.role == Role.TOOL for r in m.tool_results]


def gateway_with(*providers):
    registry = ProviderRegistry()
    for p in providers:
        registry.register(p)
    return ModelGateway(registry)


def make(tasks, provider="toolstub"):
    execution = make_execution(tasks)
    execution.provider = provider
    return execution


async def run(stub, tasks, tmp_path, **kwargs):
    execution = make(tasks, stub.name)
    engine = ExecutionEngine(gateway_with(stub, MockProvider()), workspace_root=tmp_path, **kwargs)
    return await engine.run(execution)


def files(tmp_path, execution):
    base = tmp_path / execution.execution_id
    return {p.relative_to(base).as_posix(): p.read_text() for p in base.rglob("*") if p.is_file()} if base.exists() else {}


# --- successful tool use -------------------------------------------------------------


async def test_developer_creates_file_through_tool(tmp_path):
    stub = ToolStub(scripts={"d": [[write("src/app.py", "print('hello')\n")],
                                   final("Wrote src/app.py", "Created src/app.py (confirmed by write_file).")]})
    execution = await run(stub, [task("r", agent="researcher"), task("d", ["r"])], tmp_path)
    t = by_id(execution)

    assert execution.status == ExecutionStatus.COMPLETED
    assert files(tmp_path, execution) == {"src/app.py": "print('hello')\n"}
    assert t["d"].tools_available == ["list_files", "read_file", "search_files", "write_file"]
    (call,) = t["d"].tool_calls
    assert (call.tool, call.status, call.result["operation"], call.result["path"]) == (
        "write_file", "succeeded", "created", "src/app.py")
    assert call.arguments["content"].startswith("<15 bytes")
    # the model got the real result back, then answered
    assert stub.tool_results_sent("d") == [{"ok": True, "operation": "created", "path": "src/app.py",
                                            "bytes_written": 15, "sha256": call.result["sha256"]}]
    assert [d.name for d in stub.requests["d"][0].tools] == ["list_files", "read_file", "search_files", "write_file"]
    assert "write_file" in stub.requests["d"][0].messages[0].content
    # researcher: no tools offered, no tool records
    assert stub.requests["r"][0].tools == []
    assert "You have NO tools" in stub.requests["r"][0].messages[0].content
    assert t["r"].tools_available == [] and t["r"].tool_calls == []


async def test_multiple_sequential_tool_calls(tmp_path):
    stub = ToolStub(scripts={"d": [[write("a.py", "1")], [write("b/c.py", "2")], [write("a.py", "3")], final()]})
    execution = await run(stub, [task("d")], tmp_path)
    calls = by_id(execution)["d"].tool_calls

    assert [(c.result["path"], c.result["operation"]) for c in calls] == [
        ("a.py", "created"), ("b/c.py", "created"), ("a.py", "overwritten")]
    assert files(tmp_path, execution) == {"a.py": "3", "b/c.py": "2"}
    assert len(stub.requests["d"]) == 4
    assert by_id(execution)["d"].usage.input_tokens == 400  # every turn counted


async def test_several_calls_in_one_turn_run_in_order(tmp_path):
    stub = ToolStub(scripts={"d": [[write("one.txt", "1"), write("two.txt", "2")], final()]})
    execution = await run(stub, [task("d")], tmp_path)

    assert [c.result["path"] for c in by_id(execution)["d"].tool_calls] == ["one.txt", "two.txt"]
    assert len(stub.tool_results_sent("d")) == 2


# --- rejected and failed tool calls ----------------------------------------------------


async def test_unauthorized_tool_request_is_rejected(tmp_path):
    registry = ToolRegistry([WriteFileTool(), EchoTool()])  # echo registered, not allowlisted
    stub = ToolStub(scripts={"d": [[("echo", {"text": "x"})], [("shell", {"cmd": "ls"})], final()]})
    execution = await run(stub, [task("d")], tmp_path, tool_registry=registry)
    calls = by_id(execution)["d"].tool_calls

    assert [(c.tool, c.status, c.error.code) for c in calls] == [
        ("echo", "rejected", "tool_not_permitted"), ("shell", "rejected", "unknown_tool")]
    assert by_id(execution)["d"].status == TaskStatus.COMPLETED  # the model was told, and recovered
    assert files(tmp_path, execution) == {}


async def test_agent_without_tools_cannot_call_one(tmp_path):
    stub = ToolStub(scripts={"q": [[write("hack.txt")]]})
    execution = await run(stub, [task("q", agent="researcher")], tmp_path)
    t = by_id(execution)["q"]

    assert stub.requests["q"][0].tools == []
    assert t.status == TaskStatus.FAILED
    assert t.error.code == "invalid_agent_response"
    assert t.tool_calls == []
    assert files(tmp_path, execution) == {}


async def test_invalid_arguments_are_rejected_and_reported(tmp_path):
    stub = ToolStub(scripts={"d": [[("write_file", {"path": "a.txt"})], final()]})
    execution = await run(stub, [task("d")], tmp_path)
    (call,) = by_id(execution)["d"].tool_calls

    assert (call.status, call.error.code) == ("rejected", "invalid_arguments")
    assert stub.tool_results_sent("d")[0]["ok"] is False
    assert files(tmp_path, execution) == {}


async def test_tool_failure_is_returned_not_hidden(tmp_path):
    stub = ToolStub(scripts={"d": [[write("../../escape.txt")], [write("/etc/passwd")], final()]})
    execution = await run(stub, [task("d")], tmp_path)
    calls = by_id(execution)["d"].tool_calls

    assert [(c.status, c.error.code) for c in calls] == [("failed", "path_traversal"), ("failed", "absolute_path")]
    assert [r["error"]["code"] for r in stub.tool_results_sent("d")] == ["path_traversal", "absolute_path"]
    assert list(tmp_path.rglob("*")) == []
    assert "Tool calls that did NOT take effect" in execution.report
    assert "- None. No tool changed anything." in execution.report


async def test_tool_call_limit_stops_the_task(tmp_path):
    stub = ToolStub(scripts={"d": [[write(f"f{i}.txt")] for i in range(10)]})
    execution = await run(stub, [task("d"), task("x", ["d"])], tmp_path, max_tool_calls=5)
    t = by_id(execution)

    assert t["d"].status == TaskStatus.FAILED
    assert t["d"].error.code == "tool_call_limit_exceeded"
    assert len(t["d"].tool_calls) == 5  # executed before the limit; the 6th never ran
    assert len(files(tmp_path, execution)) == 5
    assert len(stub.requests["d"]) == 6
    assert t["d"].usage.input_tokens == 600  # usage kept although the task failed
    assert t["x"].status == TaskStatus.SKIPPED


async def test_limit_applies_to_calls_within_one_turn(tmp_path):
    stub = ToolStub(scripts={"d": [[write(f"f{i}.txt") for i in range(6)]]})
    execution = await run(stub, [task("d")], tmp_path, max_tool_calls=5)

    assert by_id(execution)["d"].error.code == "tool_call_limit_exceeded"
    assert by_id(execution)["d"].tool_calls == []  # none of the 6 ran
    assert files(tmp_path, execution) == {}


async def test_timeout_covers_the_tool_loop_and_keeps_records(tmp_path):
    class SlowAfterTool(ToolStub):
        async def generate(self, request):
            if len(self.requests.get("d", [])) == 1:
                await asyncio.sleep(1)
            return await super().generate(request)

    stub = SlowAfterTool(scripts={"d": [[write("a.txt")], final()]})
    execution = await run(stub, [task("d")], tmp_path, task_timeout=0.2)
    t = by_id(execution)["d"]

    assert t.error.code == "task_timeout"
    assert [c.status for c in t.tool_calls] == ["succeeded"]  # what really happened stays recorded
    assert files(tmp_path, execution) == {"a.txt": "print('hi')\n"}


# --- what is reported ---------------------------------------------------------------------


async def test_report_separates_actions_from_suggestions(tmp_path):
    stub = ToolStub(scripts={
        "d": [[write("app/main.py", "x")], [write("../x")], final("Saved app/main.py")],
    })
    execution = await run(stub, [task("d"), task("rv", ["d"], agent="reviewer")], tmp_path)
    report = execution.report

    assert "Actions performed by tools (confirmed by tool results):" in report
    assert "- d (developer) write_file: created app/main.py (1 bytes)" in report
    assert "- d (developer) write_file: failed (path_traversal)" in report
    assert "model-generated text: suggestions, not executed actions" in report
    assert "Final result from rv (reviewer)" in report


async def test_model_claims_without_tool_results_are_not_actions(tmp_path):
    stub = ToolStub(scripts={"d": [final("I created src/app.py and deployed it.")]})
    execution = await run(stub, [task("d")], tmp_path)

    assert by_id(execution)["d"].tool_calls == []
    assert "- None. No tool changed anything." in execution.report
    assert files(tmp_path, execution) == {}
    assert "wrote no files" in by_id(execution)["d"].tools_note  # flagged in the UI


async def test_task_that_wrote_a_file_is_not_flagged(tmp_path):
    stub = ToolStub(scripts={"d": [[write("a.txt", "1")], final()]})
    assert by_id(await run(stub, [task("d")], tmp_path))["d"].tools_note is None


async def test_mock_provider_stays_text_only(tmp_path):
    execution = make([task("d")], "mock")
    execution.model = "mock-model"
    await ExecutionEngine(gateway_with(MockProvider()), workspace_root=tmp_path).run(execution)
    t = by_id(execution)["d"]

    assert t.status == TaskStatus.COMPLETED
    assert t.tools_available == [] and t.tool_calls == []
    assert "does not support tool calling" in t.tools_note
    assert list(tmp_path.iterdir()) == []


async def test_agent_run_without_session_is_unchanged():
    stub = ToolStub()
    result = await default_agents()["developer"].run(
        AgentTask(id="t", title="T", description="d", agent_type="developer"),
        AgentContext(objective=OBJECTIVE, execution_id="e", task_position=1, task_count=1),
        gateway_with(stub), ModelSettings(provider="toolstub", model="m"),
    )

    assert result.summary == "done t"
    assert stub.requests["t"][0].tools == []
    assert "You have NO tools" in stub.requests["t"][0].messages[0].content


# --- Anthropic end to end (mocked HTTP) ----------------------------------------------------


async def test_anthropic_tool_loop_end_to_end(tmp_path):
    bodies = [
        message_body(stop_reason="tool_use", content=[
            {"type": "thinking", "thinking": "", "signature": "sig-a"},
            {"type": "tool_use", "id": "toolu_A", "name": "write_file",
             "input": {"path": "api/tasks.py", "content": "TASKS = []\n"}},
        ]),
        message_body(text=final("Saved api/tasks.py", "write_file confirmed api/tasks.py.")),
    ]
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=bodies[len(sent) - 1])

    anthropic = AnthropicProvider(api_key="k", transport=httpx.MockTransport(handler))
    execution = make([task("d")], "anthropic")
    execution.model = "claude-opus-5-5"
    await ExecutionEngine(gateway_with(anthropic), workspace_root=tmp_path).run(execution)
    t = by_id(execution)["d"]

    assert t.status == TaskStatus.COMPLETED, t.error
    assert files(tmp_path, execution) == {"api/tasks.py": "TASKS = []\n"}
    assert t.tool_calls[0].id == "toolu_A"
    assert "write_file" in [t["name"] for t in sent[0]["tools"]]
    assert sent[1]["messages"][1] == {"role": "assistant", "content": bodies[0]["content"]}
    result_block = sent[1]["messages"][2]["content"][0]
    assert result_block["type"] == "tool_result" and result_block["tool_use_id"] == "toolu_A"
    assert json.loads(result_block["content"])["path"] == "api/tasks.py"
    assert "k" != sent[0].get("x-api-key")  # the key only travels in headers, never in bodies
    assert t.usage.input_tokens == 240


# --- API --------------------------------------------------------------------------------------


@pytest.fixture
def api(tmp_path):
    stub = ToolStub(
        [task("r", agent="researcher"), task("d", ["r"]), task("rv", ["d"], agent="reviewer")],
        scripts={"d": [[write("src/app.py", "app = 1\n")], [write("README.md", "# App\n")], final()]},
    )
    gateway = gateway_with(stub, MockProvider())
    app.dependency_overrides[get_model_gateway] = lambda: gateway
    app.dependency_overrides[get_workspace_root] = lambda: tmp_path
    with TestClient(app) as client:
        yield client, stub
    app.dependency_overrides.clear()


BODY = {"objective": OBJECTIVE, "provider": "toolstub", "model": "stub-1"}


def test_api_execute_records_tools_and_lists_files(api, tmp_path):
    client, _ = api
    data = client.post("/api/v1/orchestrator/execute", json=BODY).json()
    execution_id = data["execution_id"]

    assert data["status"] == "completed"
    dev = data["tasks"][1]
    assert dev["tools_available"] == ["list_files", "read_file", "search_files", "write_file"]
    assert [c["status"] for c in dev["tool_calls"]] == ["succeeded", "succeeded"]
    assert set(dev["tool_calls"][0]) >= {"id", "tool", "permission", "arguments", "status", "result",
                                         "error", "started_at", "finished_at", "duration_ms"}

    listing = client.get(f"/api/v1/orchestrator/executions/{execution_id}/files")
    assert listing.status_code == 200
    body = listing.json()
    assert [f["path"] for f in body["files"]] == ["README.md", "src/app.py"]
    assert (body["total_files"], body["total_bytes"]) == (2, 14)
    assert str(tmp_path) not in listing.text and "/app/" not in listing.text
    assert client.get(f"/api/v1/orchestrator/executions/{execution_id}").json() == data


def test_api_files_for_execution_without_writes(api):
    client, stub = api
    stub.scripts = {}
    execution_id = client.post("/api/v1/orchestrator/execute", json=BODY).json()["execution_id"]

    body = client.get(f"/api/v1/orchestrator/executions/{execution_id}/files").json()
    assert body["files"] == [] and body["total_files"] == 0


@pytest.mark.parametrize("bad", ["0" * 32, "abc", "A" * 32, "..%2E", "a" * 32 + "%00"])
def test_api_files_unknown_or_invalid_execution(api, bad):
    client, _ = api
    response = client.get(f"/api/v1/orchestrator/executions/{bad}/files")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "execution_not_found"


@pytest.mark.parametrize("bad", ["..", "../..", "x/../../etc", "%2E%2E%2Fetc"])
def test_api_files_path_segments_never_reach_the_filesystem(api, bad):
    client, _ = api
    # Literal '..' segments are resolved before routing; no route matches.
    assert client.get(f"/api/v1/orchestrator/executions/{bad}/files").status_code == 404


def test_api_files_survive_registry_loss(api, tmp_path):
    client, _ = api
    execution_id = client.post("/api/v1/orchestrator/execute", json=BODY).json()["execution_id"]
    # Even with no record of the execution at all, its files on disk stay listable.
    original = app.state.execution_registry
    app.state.execution_registry = ExecutionRegistry()
    try:
        assert client.get(f"/api/v1/orchestrator/executions/{execution_id}").status_code == 404
        assert client.get(f"/api/v1/orchestrator/executions/{execution_id}/files").json()["total_files"] == 2
    finally:
        app.state.execution_registry = original


async def test_repair_turn_after_tool_use_sends_no_tools(tmp_path):
    from core.agents import default_agents
    from core.agents.base import AgentContext, AgentTask, ModelSettings
    from core.model_gateway import GenerateResponse, ModelGateway, ModelProvider, ProviderRegistry, ToolCall, Usage
    from core.tools import ToolContext, ToolSession, Workspace, default_tool_registry

    class Prose(ModelProvider):
        name, supports_tools = "prose", True

        def __init__(self):
            self.requests = []

        async def generate(self, request):
            self.requests.append(request)
            n = len(self.requests)
            if n == 1:
                return GenerateResponse(provider=self.name, model="m", content="", usage=Usage(),
                                        tool_calls=[ToolCall(id="c1", name="write_file",
                                                             arguments={"path": "index.html", "content": "<h1>x</h1>"})])
            if n == 2:
                return GenerateResponse(provider=self.name, model="m", content="I wrote the file.", usage=Usage())
            return GenerateResponse(provider=self.name, model="m", usage=Usage(),
                                    content='{"status": "completed", "summary": "Wrote index.html", "output": "index.html"}')

    EID = "a" * 32
    provider = Prose()
    registry = ProviderRegistry()
    registry.register(provider)
    tools = default_tool_registry(None)
    session = ToolSession(tools, tools.allowed_for("developer"), ToolContext(
        execution_id=EID, task_id="t1", agent_type="developer", workspace=Workspace(tmp_path, EID), write_scope=""))
    result = await default_agents()["developer"].run(
        AgentTask(id="t1", title="Write page", description="d", agent_type="developer"),
        AgentContext(objective="o", execution_id=EID, task_position=1, task_count=1),
        ModelGateway(registry), ModelSettings(provider="prose", model="m"), tools=session, max_tool_calls=5)

    assert result.summary == "Wrote index.html" and (tmp_path / EID / "index.html").exists()
    repair = provider.requests[-1]
    assert repair.tools == [] and repair.response_format.value == "json"
    assert all(not m.tool_calls and not m.tool_results for m in repair.messages)
    assert "write_file(path=index.html, content=<10 chars>)" in repair.messages[-1].content
    assert "<h1>" not in repair.messages[-1].content
