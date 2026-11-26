"""Deleting what users create: conversations, projects (runs + files), single runs, files."""

import os

import pytest

from core.tools import ToolError, Workspace
from main import app

from .test_lifecycle import wait_until
from .test_projects_chat import BASE, START, chat_stub, client, first_run, new_chat, stub  # noqa: F401


def continue_run(client, pid):  # noqa: F811
    return client.post(f"{BASE}/execute", json={**START, "project_id": pid}).json()


# --- projects ----------------------------------------------------------------------------


def test_delete_project_removes_runs_files_and_detaches_chats(client, tmp_path):  # noqa: F811
    run = first_run(client, tmp_path)
    pid = run["project_id"]
    second = continue_run(client, pid)
    client.patch(f"/api/v1/projects/{pid}", json={"name": "Keep me?"})
    chat = new_chat(client, project_id=pid)
    other = first_run_other(client, tmp_path)

    assert client.delete(f"/api/v1/projects/{pid}").status_code == 204
    assert not (tmp_path / "ws" / pid).exists()
    assert client.get(f"/api/v1/projects/{pid}").status_code == 404
    for eid in (run["execution_id"], second["execution_id"]):
        assert client.get(f"{BASE}/executions/{eid}").status_code == 404
    assert [p["project_id"] for p in client.get("/api/v1/projects").json()["items"]] == [other]
    assert client.get(f"/api/v1/chat/conversations/{chat['conversation_id']}").json()["project_id"] is None

    missing = client.delete(f"/api/v1/projects/{pid}")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "project_not_found"
    assert client.delete("/api/v1/projects/not-an-id").status_code == 404


def first_run_other(client, tmp_path):  # noqa: F811
    return client.post(f"{BASE}/execute", json=START).json()["project_id"]


def test_active_projects_and_runs_cannot_be_deleted(client, stub, tmp_path):  # noqa: F811
    pid = first_run(client, tmp_path)["project_id"]
    stub.delays = {"a": 5}
    live = client.post(f"{BASE}/executions", json={**START, "project_id": pid}).json()
    wait_until(client, live["execution_id"], {"running"})
    try:
        busy = client.delete(f"/api/v1/projects/{pid}")
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "project_busy"
        active = client.delete(f"{BASE}/executions/{live['execution_id']}")
        assert active.status_code == 409 and active.json()["error"]["code"] == "execution_active"
        file_busy = client.delete(f"/api/v1/projects/{pid}/files", params={"path": "app.py"})
        assert file_busy.status_code == 409
        result = client.delete("/api/v1/projects").json()
        assert result == {"deleted": 0, "skipped_active": 1}
        assert (tmp_path / "ws" / pid / "app.py").exists()
    finally:
        client.post(f"{BASE}/executions/{live['execution_id']}/cancel")
        wait_until(client, live["execution_id"])
    assert client.delete(f"/api/v1/projects/{pid}").status_code == 204


def test_delete_all_projects(client, tmp_path):  # noqa: F811
    first = first_run(client, tmp_path)["project_id"]
    second = first_run_other(client, tmp_path)
    assert client.delete("/api/v1/projects").json() == {"deleted": 2, "skipped_active": 0}
    assert client.get("/api/v1/projects").json()["total"] == 0
    assert client.get(f"{BASE}/executions").json()["total"] == 0
    assert not (tmp_path / "ws" / first).exists() and not (tmp_path / "ws" / second).exists()
    assert client.delete("/api/v1/projects").json() == {"deleted": 0, "skipped_active": 0}


# --- single runs ------------------------------------------------------------------------------


def test_delete_one_run_keeps_the_project_until_the_last(client, tmp_path):  # noqa: F811
    run = first_run(client, tmp_path)
    pid = run["project_id"]
    second = continue_run(client, pid)

    assert client.delete(f"{BASE}/executions/{run['execution_id']}").status_code == 204
    detail = client.get(f"/api/v1/projects/{pid}").json()
    assert [e["execution_id"] for e in detail["executions"]] == [second["execution_id"]]
    assert (tmp_path / "ws" / pid / "app.py").exists()  # files belong to the project

    assert client.delete(f"{BASE}/executions/{second['execution_id']}").status_code == 204
    assert client.get(f"/api/v1/projects/{pid}").status_code == 404
    assert not (tmp_path / "ws" / pid).exists()
    assert client.delete(f"{BASE}/executions/{second['execution_id']}").status_code == 404
    assert client.delete(f"{BASE}/executions/bad").status_code == 404


# --- files ------------------------------------------------------------------------------------


def test_delete_project_file(client, tmp_path):  # noqa: F811
    pid = first_run(client, tmp_path)["project_id"]
    nested = tmp_path / "ws" / pid / "pkg" / "sub"
    nested.mkdir(parents=True)
    (nested / "mod.py").write_text("x = 1\n")

    url = f"/api/v1/projects/{pid}/files"
    assert client.delete(url, params={"path": "pkg/sub/mod.py"}).status_code == 204
    assert not (tmp_path / "ws" / pid / "pkg").exists()  # empty parent dirs removed
    assert [f["path"] for f in client.get(url).json()["files"]] == ["app.py"]

    assert client.delete(url, params={"path": "nope.py"}).status_code == 404
    for bad in ("../../etc/passwd", "/etc/passwd", "pkg/../app.py"):
        response = client.delete(url, params={"path": bad})
        assert response.status_code == 400, bad
    assert (tmp_path / "ws" / pid / "app.py").exists()


def test_workspace_delete_never_follows_symlinks(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("keep")
    pid = "a" * 32
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    try:
        os.symlink(outside, ws_root / pid, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    workspace = Workspace(ws_root, pid)
    with pytest.raises(ToolError):
        workspace.delete_file("secret.txt")
    workspace.delete_all()
    assert not (ws_root / pid).exists() and (outside / "secret.txt").read_text() == "keep"

    inner = Workspace(ws_root, "b" * 32)
    inner.directory.mkdir()
    os.symlink(outside, inner.directory / "link", target_is_directory=True)
    inner.delete_all()
    assert (outside / "secret.txt").exists()


# --- conversations ---------------------------------------------------------------------------


def test_delete_conversations(client):  # noqa: F811
    a, b, c = (new_chat(client)["conversation_id"] for _ in range(3))
    app.state.chat_service._busy.add(c)
    try:
        busy = client.delete(f"/api/v1/chat/conversations/{c}")
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "conversation_busy"
        assert client.delete(f"/api/v1/chat/conversations/{a}").status_code == 204
        assert client.delete("/api/v1/chat/conversations").json() == {"deleted": 1, "skipped_busy": 1}
        assert [i["conversation_id"] for i in client.get("/api/v1/chat/conversations").json()["items"]] == [c]
    finally:
        app.state.chat_service._busy.discard(c)
    assert client.delete("/api/v1/chat/conversations").json() == {"deleted": 1, "skipped_busy": 0}
    assert client.get("/api/v1/chat/conversations").json()["total"] == 0
    assert b != c
