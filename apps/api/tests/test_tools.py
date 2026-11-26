"""Tool registry, permissions, workspace sandbox and tool session. Real files, in tmp_path."""

import json
import os
import uuid

import pytest

from core.model_gateway import ToolCall
from core.tools import (
    AGENT_TOOL_ALLOWLIST,
    AGENT_WRITE_SCOPE,
    MAX_FILE_BYTES,
    Tool,
    ToolContext,
    ToolError,
    ToolInput,
    ToolRegistry,
    ToolRegistryError,
    ToolSession,
    Workspace,
    WriteFileTool,
    default_tool_registry,
)
from core.orchestrator import AgentType


def new_id() -> str:
    return uuid.uuid4().hex


@pytest.fixture
def root(tmp_path):
    base = tmp_path / "workspace"
    base.mkdir()
    return base


@pytest.fixture
def ws(root):
    return Workspace(root, new_id())


def all_files(path):
    return sorted(p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file())


# --- registry and permissions --------------------------------------------------


class EchoInput(ToolInput):
    text: str


class EchoTool(Tool):
    name = "echo"
    description = "Echo text."
    permission = "test:echo"
    input_model = EchoInput

    def run(self, arguments, context):
        return {"echo": arguments.text}


class CrashTool(EchoTool):
    name = "crash"

    def run(self, arguments, context):
        raise RuntimeError(f"secret detail at {context.workspace.directory}")


def test_registry_registers_and_lists():
    registry = ToolRegistry([WriteFileTool(), EchoTool()])
    assert registry.names() == ["echo", "write_file"]
    assert isinstance(registry.get("write_file"), WriteFileTool)
    assert registry.get("nope") is None


def test_registry_rejects_duplicates():
    registry = ToolRegistry([WriteFileTool()])
    with pytest.raises(ToolRegistryError, match="already registered"):
        registry.register(WriteFileTool())


def test_permission_matrix_is_explicit():
    assert set(AGENT_TOOL_ALLOWLIST) == {a.value for a in AgentType}
    read = ["list_files", "read_file", "search_files"]
    assert {k: sorted(v) for k, v in AGENT_TOOL_ALLOWLIST.items()} == {
        "researcher": [],
        "analyst": [],
        "developer": sorted([*read, "write_file"]),
        "qa": sorted([*read, "run_tests", "write_file"]),
        "reviewer": read,
    }
    # Only the developer writes anywhere; QA only under tests/; nobody else writes.
    assert dict(AGENT_WRITE_SCOPE) == {"developer": "", "qa": "tests/"}
    registry = default_tool_registry()  # no runner configured: run_tests is not registered
    assert [t.name for t in registry.allowed_for("developer")] == sorted([*read, "write_file"])
    assert [t.name for t in registry.allowed_for("qa")] == sorted([*read, "write_file"])
    assert [t.name for t in registry.allowed_for("reviewer")] == read
    for agent in ("researcher", "analyst", "unknown-agent"):
        assert registry.allowed_for(agent) == []
    assert "run_tests" in default_tool_registry("http://runner:8001").names()


def test_allowlist_only_names_registered_tools():
    registry = ToolRegistry([EchoTool()])
    assert registry.allowed_for("developer", {"developer": frozenset({"echo", "ghost"})})[0].name == "echo"
    assert len(registry.allowed_for("developer", {"developer": frozenset({"echo", "ghost"})})) == 1


def test_write_file_definition_is_strict():
    definition = WriteFileTool().definition()
    assert definition.name == "write_file"
    assert definition.input_schema["required"] == ["path", "content"]
    assert definition.input_schema["additionalProperties"] is False
    assert set(definition.input_schema["properties"]) == {"path", "content"}


# --- workspace file operations -------------------------------------------------


def test_create_file(ws):
    result = ws.write_text("hello.txt", "hi\n")

    assert result["operation"] == "created"
    assert result["path"] == "hello.txt"
    assert result["bytes_written"] == 3
    assert (ws.directory / "hello.txt").read_text() == "hi\n"


def test_overwrite_file(ws):
    ws.write_text("a.txt", "one")
    result = ws.write_text("a.txt", "two!")

    assert result["operation"] == "overwritten"
    assert result["bytes_written"] == 4
    assert (ws.directory / "a.txt").read_text() == "two!"
    assert ws.file_count() == 1


def test_nested_directories_are_created(ws):
    ws.write_text("src/app/models/task.py", "x = 1\n")

    assert (ws.directory / "src/app/models/task.py").is_file()
    assert [f.path for f in ws.list_files()] == ["src/app/models/task.py"]


def test_unicode_size_is_counted_in_bytes(ws):
    assert ws.write_text("u.txt", "ñ€")["bytes_written"] == 5


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("/etc/passwd", "absolute_path"),
        ("/tmp/x.txt", "absolute_path"),
        ("~/x.txt", "absolute_path"),
        ("C:/Windows/x.txt", "invalid_path"),
        ("..\\escape.txt", "invalid_path"),
        ("../escape.txt", "path_traversal"),
        ("a/../../escape.txt", "path_traversal"),
        ("a/..", "path_traversal"),
        ("", "invalid_path"),
        ("   ", "invalid_path"),
        ("./a.txt", "invalid_path"),
        ("a//b.txt", "invalid_path"),
        ("dir/", "invalid_path"),
        ("bad\x00name", "invalid_path"),
        ("x" * 300, "invalid_path"),
        ("/".join("d" * 11), "invalid_path"),
    ],
)
def test_rejects_unsafe_paths(ws, root, path, code):
    with pytest.raises(ToolError) as info:
        ws.write_text(path, "data")

    assert info.value.code == code
    assert all_files(root.parent) == []  # nothing written anywhere


def test_rejects_symlinked_directory_escape(ws, root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    ws.directory.mkdir()
    os.symlink(outside, ws.directory / "link")

    with pytest.raises(ToolError) as info:
        ws.write_text("link/pwned.txt", "x")

    assert info.value.code == "path_outside_workspace"
    assert list(outside.iterdir()) == []


def test_rejects_symlinked_file_escape(ws, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("original")
    ws.directory.mkdir()
    os.symlink(victim, ws.directory / "out.txt")

    with pytest.raises(ToolError) as info:
        ws.write_text("out.txt", "overwritten")

    assert info.value.code == "path_outside_workspace"
    assert victim.read_text() == "original"


def test_rejects_symlinked_workspace_directory(root, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    execution_id = new_id()
    os.symlink(outside, root / execution_id)

    with pytest.raises(ToolError) as info:
        Workspace(root, execution_id).write_text("a.txt", "x")

    assert info.value.code == "path_outside_workspace"
    assert list(outside.iterdir()) == []


def test_rejects_oversized_file(ws):
    with pytest.raises(ToolError) as info:
        ws.write_text("big.bin", "a" * (MAX_FILE_BYTES + 1))

    assert info.value.code == "file_too_large"
    assert not ws.directory.exists()
    assert ws.write_text("max.bin", "a" * MAX_FILE_BYTES)["bytes_written"] == MAX_FILE_BYTES


def test_rejects_too_many_files_but_allows_overwrites(root):
    ws = Workspace(root, new_id(), max_files=3)
    for i in range(3):
        ws.write_text(f"f{i}.txt", "x")

    with pytest.raises(ToolError) as info:
        ws.write_text("f3.txt", "x")
    assert info.value.code == "too_many_files"
    assert ws.write_text("f0.txt", "updated")["operation"] == "overwritten"
    assert ws.file_count() == 3


def test_rejects_writing_over_a_directory(ws):
    ws.write_text("pkg/mod.py", "x")
    with pytest.raises(ToolError) as info:
        ws.write_text("pkg", "x")
    assert info.value.code == "not_a_file"


def test_executions_are_isolated(root):
    a, b = Workspace(root, new_id()), Workspace(root, new_id())
    a.write_text("same.txt", "from a")
    b.write_text("same.txt", "from b")

    assert (a.directory / "same.txt").read_text() == "from a"
    assert (b.directory / "same.txt").read_text() == "from b"
    assert sorted(p.name for p in root.iterdir()) == sorted([a.execution_id, b.execution_id])


@pytest.mark.parametrize("bad_id", ["", "../x", "ABC", "a" * 31, "g" * 32, "a" * 32 + "/x"])
def test_execution_id_is_validated(root, bad_id):
    with pytest.raises(ValueError):
        Workspace(root, bad_id)


def test_listing_skips_symlinks_and_returns_relative_paths(ws, root, tmp_path):
    ws.write_text("docs/readme.md", "# hi")
    secret = tmp_path / "secret.txt"
    secret.write_text("s")
    os.symlink(secret, ws.directory / "docs" / "secret-link")

    listed = ws.list_files()
    assert [f.path for f in listed] == ["docs/readme.md"]
    assert listed[0].size_bytes == 4
    assert str(tmp_path) not in json.dumps([f.model_dump(mode="json") for f in listed])


def test_workspace_is_created_lazily(ws):
    assert not ws.directory.exists()
    assert ws.list_files() == []


# --- tool session: enforcement, validation, audit -----------------------------


def session_for(root, agent_type="developer", allowed=None, registry=None, write_scope=""):
    registry = registry or ToolRegistry([WriteFileTool(), EchoTool(), CrashTool()])
    allowed = registry.allowed_for(agent_type) if allowed is None else allowed
    context = ToolContext(execution_id="e", task_id="t1", agent_type=agent_type,
                          workspace=Workspace(root, new_id()), write_scope=write_scope)
    return ToolSession(registry, allowed, context)


async def test_session_executes_allowed_tool_and_redacts_content(root):
    session = session_for(root)
    result = await session.execute(ToolCall(id="c1", name="write_file",
                                            arguments={"path": "a.py", "content": "print('secret-ish')"}))

    assert not result.is_error
    assert json.loads(result.content)["ok"] is True
    (record,) = session.invocations
    assert record.status == "succeeded"
    assert record.permission == "workspace:write"
    assert record.result["path"] == "a.py"
    assert record.arguments["path"] == "a.py"
    assert "secret-ish" not in json.dumps(record.model_dump(mode="json"))
    assert record.duration_ms >= 0 and record.finished_at >= record.started_at
    assert session.definitions()[0].name == "write_file"


async def test_session_rejects_unknown_tool(root):
    session = session_for(root)
    result = await session.execute(ToolCall(id="c1", name="run_shell", arguments={"cmd": "rm -rf /"}))

    assert result.is_error
    assert json.loads(result.content)["error"]["code"] == "unknown_tool"
    assert session.invocations[0].status == "rejected"
    assert session.invocations[0].arguments == {"keys": ["cmd"]}  # values never recorded


async def test_session_enforces_allowlist(root):
    session = session_for(root, agent_type="researcher", write_scope=None)
    assert session.definitions() == []
    result = await session.execute(ToolCall(id="c1", name="write_file",
                                            arguments={"path": "a.txt", "content": "x"}))

    assert result.is_error
    assert json.loads(result.content)["error"]["code"] == "tool_not_permitted"
    assert session.context.workspace.list_files() == []


async def test_registered_but_not_allowlisted_tool_is_rejected(root):
    session = session_for(root)  # developer: write_file only
    result = await session.execute(ToolCall(id="c1", name="echo", arguments={"text": "x"}))

    assert json.loads(result.content)["error"]["code"] == "tool_not_permitted"


@pytest.mark.parametrize(
    "arguments",
    [
        {"path": "a.txt"},
        {"content": "x"},
        {"path": "a.txt", "content": 5},
        {"path": "a.txt", "content": "x", "mode": "0777"},
        {"path": ["a"], "content": "x"},
    ],
    ids=["no-content", "no-path", "content-not-str", "extra-arg", "path-not-str"],
)
async def test_session_rejects_invalid_arguments_before_running(root, arguments):
    session = session_for(root)
    result = await session.execute(ToolCall(id="c1", name="write_file", arguments=arguments))

    assert result.is_error
    assert json.loads(result.content)["error"]["code"] == "invalid_arguments"
    assert session.invocations[0].status == "rejected"
    assert session.context.workspace.list_files() == []


async def test_session_reports_tool_failure(root):
    session = session_for(root)
    result = await session.execute(ToolCall(id="c1", name="write_file",
                                            arguments={"path": "../../etc/cron.d/x", "content": "x"}))

    payload = json.loads(result.content)
    assert result.is_error and payload["ok"] is False
    assert payload["error"]["code"] == "path_traversal"
    assert session.invocations[0].status == "failed"


async def test_session_contains_unexpected_tool_crash(root):
    session = session_for(root, allowed=[CrashTool()])
    result = await session.execute(ToolCall(id="c1", name="crash", arguments={"text": "x"}))

    assert json.loads(result.content)["error"] == {
        "code": "tool_internal_error", "message": "The tool failed unexpectedly."
    }
    assert str(root) not in result.content
