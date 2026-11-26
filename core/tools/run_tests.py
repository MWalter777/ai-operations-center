"""``run_tests``: run pytest on an execution's workspace inside the sandbox runner.

The API process never executes workspace code. It asks the separate ``runner``
service (no network, no secrets, read-only workspace, resource limits; see
``apps/runner``) to run a fixed command (``python -m pytest``) and returns the
outcome. There is no way to pass arbitrary commands or flags.
"""

from typing import Any

import httpx
from pydantic import Field

from .base import Tool, ToolContext, ToolError, ToolInput
from .workspace import MAX_PATH_CHARS, Workspace

MAX_OUTPUT_CHARS = 8_000
MAX_RECORDED_OUTPUT_CHARS = 4_000


class RunTestsInput(ToolInput):
    path: str | None = Field(
        default=None,
        max_length=MAX_PATH_CHARS,
        description="Optional test file or directory relative to the workspace, e.g. 'tests/test_app.py'. "
        "Default: the whole workspace.",
    )


class RunTestsTool(Tool):
    name = "run_tests"
    description = (
        "Run the workspace's Python tests with pytest in an isolated sandbox (no network, read-only copy "
        "of the workspace, time and memory limits). Returns the outcome (passed, failed, no_tests, error, "
        "timeout), the exit code and the end of the pytest output. It runs pytest only; it cannot run "
        "other commands."
    )
    permission = "sandbox:run_tests"
    input_model = RunTestsInput

    def __init__(
        self, runner_url: str, *, timeout: float = 150.0, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.runner_url = runner_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport

    async def run(self, arguments: RunTestsInput, context: ToolContext) -> dict[str, Any]:
        path = str(Workspace.normalize(arguments.path)) if arguments.path else None
        if not context.workspace.list_files():
            raise ToolError("no_files", "The workspace has no files yet, so there is nothing to test.")
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self._transport) as client:
                response = await client.post(
                    f"{self.runner_url}/run", json={"execution_id": context.workspace.execution_id, "path": path}
                )
        except httpx.TimeoutException:
            raise ToolError("runner_timeout", "The test runner did not answer in time.") from None
        except httpx.HTTPError as exc:
            raise ToolError("runner_unavailable", f"The test runner is not reachable ({type(exc).__name__}).") from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200 or not isinstance(body, dict):
            detail = str(body.get("error", "")) if isinstance(body, dict) else ""
            raise ToolError("runner_error", f"The test runner refused the request (HTTP {response.status_code}). {detail}".strip())
        output = str(body.get("output", ""))
        return {
            "outcome": str(body.get("outcome", "error")),
            "exit_code": body.get("exit_code"),
            "duration_ms": body.get("duration_ms"),
            "summary": str(body.get("summary", ""))[:500],
            "target": path or ".",
            "output": output[-MAX_OUTPUT_CHARS:],
            "output_truncated": len(output) > MAX_OUTPUT_CHARS or bool(body.get("output_truncated")),
        }

    def record_result(self, result: dict[str, Any]) -> dict[str, Any]:
        return {**result, "output": result.get("output", "")[-MAX_RECORDED_OUTPUT_CHARS:]}
