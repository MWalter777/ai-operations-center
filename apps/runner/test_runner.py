"""Runner tests. Run inside the runner container:

    docker compose exec runner python -m pytest -q -p no:cacheprovider /app/test_runner.py
"""

import os
import uuid

import pytest

import runner


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "WORKSPACE_ROOT", tmp_path)
    execution_id = uuid.uuid4().hex
    (tmp_path / execution_id).mkdir()
    return tmp_path / execution_id, execution_id


def write(base, rel, text):
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_passing_tests(workspace):
    base, eid = workspace
    write(base, "app.py", "def add(a, b):\n    return a + b\n")
    write(base, "tests/test_app.py", "from app import add\n\ndef test_add():\n    assert add(2, 3) == 5\n")

    result = runner.run_tests(eid, None)

    assert result["outcome"] == "passed" and result["exit_code"] == 0
    assert "1 passed" in result["summary"]
    assert str(runner.WORKSPACE_ROOT) not in result["output"]


def test_failing_tests_and_single_target(workspace):
    base, eid = workspace
    write(base, "tests/test_a.py", "def test_bad():\n    assert 1 == 2\n")
    write(base, "tests/test_b.py", "def test_ok():\n    assert True\n")

    assert runner.run_tests(eid, None)["outcome"] == "failed"
    assert runner.run_tests(eid, "tests/test_b.py")["outcome"] == "passed"


def test_no_tests(workspace):
    base, eid = workspace
    write(base, "app.py", "x = 1\n")
    assert runner.run_tests(eid, None)["outcome"] == "no_tests"


def test_timeout_kills_the_run(workspace, monkeypatch):
    monkeypatch.setattr(runner, "TIMEOUT_SECONDS", 2)
    base, eid = workspace
    write(base, "tests/test_slow.py", "import time\n\ndef test_slow():\n    time.sleep(30)\n")

    result = runner.run_tests(eid, None)
    assert result["outcome"] == "timeout"
    assert result["duration_ms"] < 10_000


def test_tests_see_no_secrets_and_cannot_touch_the_original(workspace, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    base, eid = workspace
    write(base, "tests/test_env.py",
          "import os, pathlib\n\n"
          "def test_env():\n"
          "    assert 'ANTHROPIC_API_KEY' not in os.environ\n"
          "    assert set(os.environ) <= {'PATH','HOME','TMPDIR','PYTHONPATH','PYTHONDONTWRITEBYTECODE','LANG','PYTEST_CURRENT_TEST','PYTEST_VERSION'}\n"
          "    pathlib.Path('created.txt').write_text('x')\n")

    assert runner.run_tests(eid, None)["outcome"] == "passed"
    assert not (base / "created.txt").exists()  # the run used a copy


def test_symlinks_are_not_copied(workspace, tmp_path):
    base, eid = workspace
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret")
    os.symlink(secret, base / "link.txt")
    write(base, "tests/test_link.py",
          "import pathlib\n\ndef test_link():\n    assert not pathlib.Path('link.txt').exists()\n")

    assert runner.run_tests(eid, None)["outcome"] == "passed"


@pytest.mark.parametrize("bad", ["../x", "/etc", "a/../../b", "a\\b", "~/x", "tests/./x"])
def test_rejects_bad_paths(workspace, bad):
    _, eid = workspace
    with pytest.raises(runner.RunError) as info:
        runner.run_tests(eid, bad)
    assert info.value.status == 400


@pytest.mark.parametrize("bad", ["", "../etc", "A" * 32, "a" * 31, None, 5])
def test_rejects_bad_execution_ids(bad):
    with pytest.raises(runner.RunError) as info:
        runner.run_tests(bad, None)
    assert info.value.status == 400


def test_unknown_workspace_and_missing_target(workspace):
    base, eid = workspace
    with pytest.raises(runner.RunError) as info:
        runner.run_tests(uuid.uuid4().hex, None)
    assert info.value.status == 404
    write(base, "app.py", "x = 1\n")
    with pytest.raises(runner.RunError) as info:
        runner.run_tests(eid, "tests/missing.py")
    assert info.value.status == 404
