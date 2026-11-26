"""Central tool registry, per-agent allowlists and the per-task tool session."""

import inspect
import json
import logging
import time
from datetime import datetime, timezone
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import ValidationError

from core.model_gateway import ToolCall, ToolDefinition, ToolResult

from .base import Tool, ToolCallError, ToolContext, ToolError, ToolInvocation
from .run_tests import RunTestsTool
from .workspace import ListFilesTool, ReadFileTool, SearchFilesTool, WriteFileTool

logger = logging.getLogger(__name__)

# Explicit allowlist: agent_type -> tool names. Enforced by the application
# (ToolSession), never by prompt instructions alone. Agents cannot request
# more at runtime; anything not listed here is denied.
_READ = {"read_file", "list_files", "search_files"}
AGENT_TOOL_ALLOWLIST: Mapping[str, frozenset[str]] = {
    "researcher": frozenset(),
    "analyst": frozenset(),
    "developer": frozenset({"write_file", *_READ}),
    "qa": frozenset({"write_file", "run_tests", *_READ}),
    "reviewer": frozenset(_READ),
}

# Where each agent may write with write_file ("" = anywhere in its execution
# workspace). Agents not listed may not write even if write_file were offered.
AGENT_WRITE_SCOPE: Mapping[str, str] = {
    "developer": "",
    "qa": "tests/",
}


class ToolRegistryError(Exception):
    pass


class ToolRegistry:
    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ToolRegistryError(f"Tool '{tool.name}' is already registered.")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def allowed_for(self, agent_type: str, allowlist: Mapping[str, frozenset[str]] | None = None) -> list[Tool]:
        names = (allowlist if allowlist is not None else AGENT_TOOL_ALLOWLIST).get(agent_type, frozenset())
        return [self._tools[n] for n in sorted(names) if n in self._tools]


def default_tool_registry(runner_url: str | None = None) -> ToolRegistry:
    """All built-in tools. ``run_tests`` is registered only when a sandbox runner
    URL is configured, so it is never offered when it could not work."""
    tools: list[Tool] = [WriteFileTool(), ReadFileTool(), ListFilesTool(), SearchFilesTool()]
    if runner_url:
        tools.append(RunTestsTool(runner_url))
    return ToolRegistry(tools)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ToolSession:
    """The tools one task may use, plus the audit trail of every requested call.

    ``execute`` never raises for tool-level problems: unknown or unauthorized
    tools, invalid arguments and tool failures become a ``rejected``/``failed``
    invocation and an error result for the model.
    """

    def __init__(self, registry: ToolRegistry, allowed: Iterable[Tool], context: ToolContext) -> None:
        self.registry = registry
        self.allowed = {tool.name: tool for tool in allowed}
        self.context = context
        self.invocations: list[ToolInvocation] = []

    def definitions(self) -> list[ToolDefinition]:
        return [tool.definition() for tool in self.allowed.values()]

    async def execute(self, call: ToolCall) -> ToolResult:
        started_at, started = _now(), time.perf_counter()
        tool = self.registry.get(call.name)
        permission = tool.permission if tool else None
        arguments: dict[str, Any] = {}

        def record(status: str, *, result=None, error: ToolError | None = None) -> ToolResult:
            full_result = result
            if result is not None and tool is not None:
                result = tool.record_result(result)
            invocation = ToolInvocation(
                id=call.id,
                tool=call.name,
                permission=permission,
                arguments=arguments,
                status=status,
                result=result,
                error=ToolCallError(code=error.code, message=error.message) if error else None,
                started_at=started_at,
                finished_at=_now(),
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            self.invocations.append(invocation)
            payload = {"ok": True, **full_result} if error is None else {
                "ok": False, "error": {"code": error.code, "message": error.message}
            }
            return ToolResult(tool_call_id=call.id, content=json.dumps(payload), is_error=error is not None)

        if tool is None:
            arguments = {"keys": sorted(call.arguments)[:20]}
            return record("rejected", error=ToolError("unknown_tool", f"There is no tool named '{call.name}'."))
        if call.name not in self.allowed:
            arguments = {"keys": sorted(call.arguments)[:20]}
            return record("rejected", error=ToolError(
                "tool_not_permitted",
                f"The {self.context.agent_type} agent is not permitted to use '{call.name}'.",
            ))
        try:
            parsed = tool.input_model.model_validate(call.arguments)
        except ValidationError as exc:
            arguments = {"keys": sorted(call.arguments)[:20]}
            problems = "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()[:5]
            )
            return record("rejected", error=ToolError("invalid_arguments", f"Invalid arguments: {problems}"))

        arguments = tool.redact(parsed)
        try:
            result = tool.run(parsed, self.context)
            if inspect.isawaitable(result):
                result = await result
        except ToolError as exc:
            return record("failed", error=exc)
        except Exception:
            logger.exception("Tool '%s' crashed (execution %s)", call.name, self.context.execution_id)
            return record("failed", error=ToolError("tool_internal_error", "The tool failed unexpectedly."))
        return record("succeeded", result=result)
