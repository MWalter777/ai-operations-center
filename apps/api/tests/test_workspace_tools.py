"""read_file, list_files, search_files, write scopes and run_tests (runner over mocked HTTP)."""

import json
import os
import uuid

import httpx
import pytest

from core.model_gateway import ToolCall
from core.orchestrator import ExecutionEngine, TaskStatus
from core.tools import (
    RunTestsTool,
    ToolContext,
    ToolRegistry,
    ToolSession,
    Workspace,
    default_tool_registry,
)

from core.model_gateway.providers import MockProvider

from .test_agent_tools import ToolStub, by_id, files, gateway_with, make, task, write


def ws(tmp_path):
    workspace = Workspace(tmp_path, uuid.uuid4().hex)
    workspace.write_text("src/app.py", "def add(a, b):\n    return a + b\n# TODO: subtract\n")
    workspace.write_text("README.md", "# Demo\nTODO later\n")
    return workspace


def session(workspace, agent="developer", registry=None, scope=""):
    registry = registry or default_tool_registry()
    context = ToolContext(execution_id=workspace.execution_id, task_id="t", agent_type=agent,
                          workspace=workspace, write_scope=scope)
    return ToolSession(registry, registry.allowed_for(agent), context)


async def call(s, name, **arguments):
    result = await s.execute(ToolCall(id=f"c{len(s.invocations)}", name=name, arguments=arguments))
    return json.loads(result.content), s.invocations[-1]


# --- read tools ----------------------------------------------------------------------


async def test_read_file(tmp_path):
    s = session(ws(tmp_path))
    payload, record = await call(s, "read_file", path="src/app.py")

    assert payload["ok"] and payload["content"].startswith("def add") and payload["truncated"] is False
    assert "content" not in record.result and record.result["chars_returned"] == len(payload["content"])


async def test_read_file_rejections(tmp_path, tmp_path_factory):
    workspace = ws(tmp_path)
    outside = tmp_path_factory.mktemp("outside") / "secret.txt"
    outside.write_text("secret")
    os.symlink(outside, workspace.directory / "link.txt")
    (workspace.directory / "bin.dat").write_bytes(b"\x00\xff")
    s = session(workspace)

    for path, code in [("../x", "path_traversal"), ("/etc/passwd", "absolute_path"), ("link.txt", "path_outside_workspace"),
                       ("nope.txt", "file_not_found"), ("bin.dat", "binary_file"), ("src", "not_a_file")]:
        payload, record = await call(s, "read_file", path=path)
        assert payload["error"]["code"] == code, path
        assert record.status == "failed"
        assert "secret" not in json.dumps(payload)


async def test_list_and_search(tmp_path):
    s = session(ws(tmp_path))
    listing, _ = await call(s, "list_files")
    assert [f["path"] for f in listing["files"]] == ["README.md", "src/app.py"]

    found, record = await call(s, "search_files", query="todo")
    assert [(m["path"], m["line"]) for m in found["matches"]] == [("README.md", 2), ("src/app.py", 3)]
    assert record.result == {"query": "todo", "match_count": 2, "files_matched": ["README.md", "src/app.py"],
                             "files_searched": 2, "truncated": False}
    exact, _ = await call(s, "search_files", query="todo", case_sensitive=True)
    assert exact["matches"] == []
    invalid, _ = await call(s, "search_files", query="")
    assert invalid["error"]["code"] == "invalid_arguments"


async def test_reviewer_reads_but_cannot_write(tmp_path):
    s = session(ws(tmp_path), agent="reviewer", scope=None)
    assert sorted(d.name for d in s.definitions()) == ["list_files", "read_file", "search_files"]
    payload, _ = await call(s, "write_file", path="x.txt", content="x")
    assert payload["error"]["code"] == "tool_not_permitted"


async def test_qa_writes_only_under_tests(tmp_path):
    workspace = ws(tmp_path)
    s = session(workspace, agent="qa", scope="tests/")
    ok, _ = await call(s, "write_file", path="tests/test_app.py", content="def test(): pass\n")
    denied, record = await call(s, "write_file", path="src/app.py", content="hacked")

    assert ok["ok"] is True
    assert denied["error"]["code"] == "path_not_permitted" and record.status == "failed"
    assert (workspace.directory / "src/app.py").read_text().startswith("def add")


async def test_write_without_scope_is_denied(tmp_path):
    s = session(ws(tmp_path), scope=None)
    payload, _ = await call(s, "write_file", path="a.txt", content="x")
    assert payload["error"]["code"] == "tool_not_permitted"


# --- run_tests ------------------------------------------------------------------------------


def _registry_with_runner(handler):
    registry = default_tool_registry()
    registry.register(RunTestsTool("http://runner:8001", transport=httpx.MockTransport(handler)))
    return registry


async def test_run_tests_calls_the_runner(tmp_path):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"outcome": "failed", "exit_code": 1, "duration_ms": 812.0,
                                         "summary": "1 failed, 2 passed in 0.1s", "output": "x" * 20_000})

    workspace = ws(tmp_path)
    s = session(workspace, agent="qa", registry=_registry_with_runner(handler), scope="tests/")
    payload, record = await call(s, "run_tests", path="tests/test_app.py")

    assert seen == [{"execution_id": workspace.execution_id, "path": "tests/test_app.py"}]
    assert payload["ok"] and payload["outcome"] == "failed" and payload["exit_code"] == 1
    assert len(payload["output"]) == 8_000 and payload["output_truncated"] is True
    assert record.status == "succeeded" and len(record.result["output"]) == 4_000


@pytest.mark.parametrize(
    ("handler", "code"),
    [
        (lambda r: (_ for _ in ()).throw(httpx.ConnectError("down")), "runner_unavailable"),
        (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), "runner_timeout"),
        (lambda r: httpx.Response(429, json={"error": "The runner is busy"}), "runner_error"),
    ],
)
async def test_run_tests_failures_are_reported(tmp_path, handler, code):
    s = session(ws(tmp_path), agent="qa", registry=_registry_with_runner(handler), scope="tests/")
    payload, record = await call(s, "run_tests")
    assert payload["error"]["code"] == code and record.status == "failed"


async def test_run_tests_validates_before_calling(tmp_path):
    calls = []
    s = session(ws(tmp_path), agent="qa", registry=_registry_with_runner(lambda r: calls.append(r)), scope="tests/")
    payload, _ = await call(s, "run_tests", path="../../etc")
    assert payload["error"]["code"] == "path_traversal" and calls == []

    empty = Workspace(tmp_path, uuid.uuid4().hex)
    s2 = session(empty, agent="qa", registry=_registry_with_runner(lambda r: calls.append(r)), scope="tests/")
    payload, _ = await call(s2, "run_tests")
    assert payload["error"]["code"] == "no_files" and calls == []


async def test_developer_cannot_run_tests(tmp_path):
    s = session(ws(tmp_path), agent="developer", registry=_registry_with_runner(lambda r: None))
    assert "run_tests" not in [d.name for d in s.definitions()]
    payload, _ = await call(s, "run_tests")
    assert payload["error"]["code"] == "tool_not_permitted"


# --- through the engine: developer writes, QA tests, reviewer reads ------------------------


async def test_multi_agent_tool_flow(tmp_path):
    def runner(request):
        return httpx.Response(200, json={"outcome": "passed", "exit_code": 0, "duration_ms": 300.0,
                                         "summary": "1 passed in 0.01s", "output": "1 passed"})

    stub = ToolStub(scripts={
        "dev": [[write("app.py", "def add(a, b):\n    return a + b\n")], '{"summary": "wrote app.py", "output": "app.py"}'],
        "qa": [[("read_file", {"path": "app.py"})],
               [write("tests/test_app.py", "from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")],
               [write("app.py", "sabotage")],
               [("run_tests", {})], '{"summary": "1 passed", "output": "run_tests: passed"}'],
        "rev": [[("search_files", {"query": "def add"})], '{"summary": "ok", "output": "Approved"}'],
    })
    execution = make([task("dev"), task("qa", ["dev"], agent="qa"), task("rev", ["qa"], agent="reviewer")], stub.name)
    engine = ExecutionEngine(gateway_with(stub, MockProvider()), workspace_root=tmp_path,
                             tool_registry=_registry_with_runner(runner))
    await engine.run(execution)
    t = by_id(execution)

    assert execution.status.value == "completed"
    assert [(c.tool, c.status) for c in t["qa"].tool_calls] == [
        ("read_file", "succeeded"), ("write_file", "succeeded"), ("write_file", "failed"), ("run_tests", "succeeded")]
    assert t["qa"].tool_calls[2].error.code == "path_not_permitted"
    assert files(tmp_path, execution)["app.py"].startswith("def add")  # QA could not overwrite source
    assert t["rev"].tools_available == ["list_files", "read_file", "search_files"]
    assert "- qa (qa) run_tests: tests passed (exit 0) on .: 1 passed in 0.01s" in execution.report
    assert "Read-only tool calls: 2 (read_file x1, search_files x1)" in execution.report
    assert "- qa (qa) write_file: failed (path_not_permitted)" in execution.report
    assert all(task.status == TaskStatus.COMPLETED for task in execution.tasks)
