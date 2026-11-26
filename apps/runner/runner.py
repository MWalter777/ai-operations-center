"""Sandboxed pytest runner for AI Operations Center (stdlib only).

Runs exactly one fixed command, ``python -m pytest``, against a *copy* of one
execution's workspace. The container that runs this has no network (internal
Docker network), no secrets in its environment, a read-only root filesystem,
a read-only workspace mount, a non-root user and CPU/memory/process limits.
Inside, every test run additionally gets:

- a fresh copy of the workspace in a tmpfs (regular files only, no symlinks);
- an empty environment (PATH, HOME, TMPDIR, PYTHONPATH only);
- rlimits on CPU time, memory, file size, processes and open files;
- a wall-clock timeout that kills the whole process group.

API: ``GET /health`` and ``POST /run {"execution_id": "<32 hex>", "path": null | "tests/x.py"}``.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


WORKSPACE_ROOT = Path(os.environ.get("RUNNER_WORKSPACE_ROOT", "/workspace"))
TIMEOUT_SECONDS = _int_env("RUNNER_TIMEOUT_SECONDS", 60)
MEMORY_MB = _int_env("RUNNER_MEMORY_MB", 1024)
MAX_PARALLEL = _int_env("RUNNER_MAX_PARALLEL", 2)
MAX_OUTPUT_CHARS = 20_000
MAX_COPY_FILES = 200
MAX_COPY_BYTES = 60 * 1024 * 1024
MAX_BODY_BYTES = 10_000

_EXECUTION_ID = re.compile(r"^[0-9a-f]{32}$")
_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f\\:*?\"<>|]")
_slots = threading.BoundedSemaphore(MAX_PARALLEL)

OUTCOMES = {0: "passed", 1: "failed", 2: "interrupted", 3: "error", 4: "usage_error", 5: "no_tests"}


class RunError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def limits() -> dict:
    return {
        "timeout_seconds": TIMEOUT_SECONDS,
        "memory_mb": MEMORY_MB,
        "max_parallel": MAX_PARALLEL,
        "network": "none",
        "command": "python -m pytest",
    }


def validate_path(path: object) -> PurePosixPath | None:
    if path is None or path == "":
        return None
    if not isinstance(path, str) or len(path) > 255 or _FORBIDDEN.search(path):
        raise RunError(400, "Invalid test path.")
    if path.startswith(("/", "~")):
        raise RunError(400, "The test path must be relative to the workspace.")
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts) or len(parts) > 10:
        raise RunError(400, "The test path must not contain '..', '.' or empty components.")
    return PurePosixPath(*parts)


def copy_workspace(source: Path, target: Path) -> int:
    """Copy regular files only (symlinks and special files are skipped)."""
    if source.is_symlink() or not source.is_dir():
        raise RunError(404, "The execution workspace does not exist.")
    files = total = 0
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        dirnames[:] = [d for d in dirnames if not (Path(dirpath) / d).is_symlink()]
        for name in filenames:
            src = Path(dirpath) / name
            if src.is_symlink() or not src.is_file():
                continue
            files += 1
            total += src.stat().st_size
            if files > MAX_COPY_FILES or total > MAX_COPY_BYTES:
                raise RunError(413, "The workspace is too large to test.")
            dest = target / src.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest, follow_symlinks=False)
    return files


def _limit_resources() -> None:  # runs in the child before exec
    import resource

    cpu = TIMEOUT_SECONDS + 5
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    memory = MEMORY_MB * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_FSIZE, (10 * 1024 * 1024, 10 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def run_tests(execution_id: object, path: object) -> dict:
    if not isinstance(execution_id, str) or not _EXECUTION_ID.fullmatch(execution_id):
        raise RunError(400, "Invalid execution id.")
    target = validate_path(path)
    if not _slots.acquire(timeout=5):
        raise RunError(429, "The runner is busy; try again.")
    job = Path(tempfile.mkdtemp(prefix="job-"))
    try:
        workdir = job / "src"
        workdir.mkdir()
        (job / "tmp").mkdir()
        copied = copy_workspace(WORKSPACE_ROOT / execution_id, workdir)
        test_target = workdir / target if target else workdir
        if target and not test_target.exists():
            raise RunError(404, f"'{target}' does not exist in the workspace.")
        command = [
            sys.executable, "-m", "pytest", "-q", "--color=no", "-p", "no:cacheprovider",
            "--rootdir", str(workdir), "-o", "addopts=", str(test_target),
        ]
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(job / "tmp"),
            "TMPDIR": str(job / "tmp"),
            "PYTHONPATH": str(workdir),
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "C.UTF-8",
        }
        started = time.perf_counter()
        process = subprocess.Popen(
            command, cwd=workdir, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, start_new_session=True, preexec_fn=_limit_resources,
        )
        timed_out = False
        try:
            raw, _ = process.communicate(timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(process.pid, signal.SIGKILL)
            raw, _ = process.communicate()
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        output = raw.decode("utf-8", errors="replace").replace(str(workdir), ".").replace(str(job), "<job>")
        lines = [line for line in output.splitlines() if line.strip()]
        outcome = "timeout" if timed_out else OUTCOMES.get(process.returncode, "error")
        return {
            "outcome": outcome,
            "exit_code": None if timed_out else process.returncode,
            "duration_ms": duration_ms,
            "files_copied": copied,
            "summary": (f"Killed after {TIMEOUT_SECONDS}s." if timed_out else (lines[-1] if lines else ""))[:500],
            "output": output[-MAX_OUTPUT_CHARS:],
            "output_truncated": len(output) > MAX_OUTPUT_CHARS,
        }
    finally:
        shutil.rmtree(job, ignore_errors=True)
        _slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "aoc-runner"

    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send(200, {"status": "ok", "limits": limits()})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/run":
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send(400, {"error": "Invalid request body."})
            return
        try:
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError
            self._send(200, run_tests(body.get("execution_id"), body.get("path")))
        except RunError as exc:
            self._send(exc.status, {"error": exc.message})
        except ValueError:
            self._send(400, {"error": "Invalid JSON."})
        except Exception as exc:  # keep the server alive
            self._send(500, {"error": f"Runner error ({type(exc).__name__})."})

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"runner: {self.address_string()} {fmt % args}\n")


def main() -> None:
    port = _int_env("RUNNER_PORT", 8001)
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"runner listening on :{port} with limits {limits()}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
