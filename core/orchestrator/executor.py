"""Execution engine: runs a validated plan's tasks through specialist agents.

Scheduling: a task starts only when all of its dependencies have COMPLETED;
independent ready tasks run concurrently, at most ``max_concurrency`` at a time.
A failed task marks every task that (transitively) depends on it SKIPPED;
unrelated branches keep running. Each task is started exactly once.

Cancelling the asyncio task that runs ``ExecutionEngine.run`` (cancel request,
execution timeout, API shutdown) stops running agents, marks unfinished tasks
CANCELLED and still returns a finalized execution. Tool calls are never
interrupted half-way: file writes are synchronous.
"""

import asyncio
import logging
import os
import time
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path

from core.agents import (
    AgentContext,
    AgentError,
    AgentTask,
    AgentTrace,
    BaseAgent,
    DependencyResult,
    ModelSettings,
    default_agents,
)
from core.model_gateway import ModelGateway, ModelGatewayError
from core.tools import (
    AGENT_TOOL_ALLOWLIST,
    AGENT_WRITE_SCOPE,
    ToolContext,
    ToolRegistry,
    ToolSession,
    Workspace,
    default_tool_registry,
    default_workspace_root,
)

from .errors import ExecutionAlreadyStartedError
from .execution import (
    MAX_CONCURRENCY_LIMIT,
    Execution,
    ExecutionRegistry,
    ExecutionRequest,
    ExecutionStatus,
    TaskError,
    TaskRun,
    utc_now,
)
from .planner import Orchestrator
from .schemas import TaskStatus

logger = logging.getLogger(__name__)

DEFAULT_MAX_CONCURRENCY = 3
DEFAULT_TASK_TIMEOUT_SECONDS = 300.0
DEFAULT_EXECUTION_TIMEOUT_SECONDS = 1800.0
DEFAULT_MAX_TOOL_CALLS = 10
MAX_TOOL_CALLS_LIMIT = 25
MAX_REPORT_FINAL_OUTPUT_CHARS = 8_000

# Tools whose successful calls count as actions (they change or execute something).
ACTION_TOOLS = frozenset({"write_file", "run_tests"})

CANCEL_MESSAGES = {
    "cancelled": "Cancelled by request.",
    "execution_timeout": "Stopped: the execution exceeded its time limit (ORCHESTRATOR_EXECUTION_TIMEOUT_SECONDS).",
    "interrupted": "Interrupted: the API stopped while this execution was running.",
}


def _env_number(name: str, default: float, cast: type, minimum: float, maximum: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r; using %s", name, raw, default)
        return default
    if not minimum <= value <= maximum:
        logger.warning("Ignoring out-of-range %s=%r; using %s", name, raw, default)
        return default
    return value


def default_max_concurrency() -> int:
    return int(
        _env_number(
            "ORCHESTRATOR_MAX_CONCURRENCY", DEFAULT_MAX_CONCURRENCY, int, 1, MAX_CONCURRENCY_LIMIT
        )
    )


def default_task_timeout() -> float:
    return _env_number(
        "ORCHESTRATOR_TASK_TIMEOUT_SECONDS", DEFAULT_TASK_TIMEOUT_SECONDS, float, 1, 3600
    )


def default_execution_timeout() -> float:
    return _env_number(
        "ORCHESTRATOR_EXECUTION_TIMEOUT_SECONDS", DEFAULT_EXECUTION_TIMEOUT_SECONDS, float, 10, 86_400
    )


def default_max_tool_calls() -> int:
    return int(
        _env_number("ORCHESTRATOR_MAX_TOOL_CALLS", DEFAULT_MAX_TOOL_CALLS, int, 1, MAX_TOOL_CALLS_LIMIT)
    )


class ExecutionEngine:
    def __init__(
        self,
        gateway: ModelGateway,
        agents: Mapping[str, BaseAgent] | None = None,
        *,
        task_timeout: float | None = None,
        tool_registry: ToolRegistry | None = None,
        tool_allowlist: Mapping[str, frozenset[str]] | None = None,
        write_scopes: Mapping[str, str] | None = None,
        workspace_root: Path | None = None,
        max_tool_calls: int | None = None,
        on_change: Callable[[Execution], None] | None = None,
    ) -> None:
        self.gateway = gateway
        self.agents = dict(agents) if agents is not None else default_agents()
        self.task_timeout = task_timeout if task_timeout is not None else default_task_timeout()
        self.tool_registry = tool_registry if tool_registry is not None else default_tool_registry()
        self.tool_allowlist = tool_allowlist if tool_allowlist is not None else AGENT_TOOL_ALLOWLIST
        self.write_scopes = write_scopes if write_scopes is not None else AGENT_WRITE_SCOPE
        self.workspace_root = workspace_root if workspace_root is not None else default_workspace_root()
        self.max_tool_calls = max_tool_calls if max_tool_calls is not None else default_max_tool_calls()
        self.on_change = on_change

    async def run(self, execution: Execution) -> Execution:
        if execution.status != ExecutionStatus.PENDING:
            raise ExecutionAlreadyStartedError(
                f"Execution '{execution.execution_id}' has already been started "
                f"(status: {execution.status.value})."
            )
        execution.status = ExecutionStatus.RUNNING
        execution.started_at = utc_now()
        started = time.perf_counter()
        self._notify(execution)

        launched: set[str] = set()
        running: dict[asyncio.Task[None], str] = {}
        cancelled = False
        try:
            while True:
                self._skip_blocked(execution)
                for task in execution.tasks:
                    if len(running) >= execution.max_concurrency:
                        break
                    if task.id in launched or not self._is_ready(execution, task):
                        continue
                    launched.add(task.id)
                    self._mark_running(execution, task)
                    running[asyncio.create_task(self._run_task(execution, task))] = task.id
                self._notify(execution)

                if not running:
                    break
                done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for finished in done:
                    running.pop(finished)
        except asyncio.CancelledError:
            cancelled = True
            current = asyncio.current_task()
            if current is not None:
                current.uncancel()  # handled here: finalize and return
            for handle in running:
                handle.cancel()
            if running:
                await asyncio.gather(*running, return_exceptions=True)

        reason = execution._cancel_reason or "cancelled"
        if cancelled:
            message = CANCEL_MESSAGES.get(reason, CANCEL_MESSAGES["cancelled"])
            for task in execution.tasks:
                if task.status in (TaskStatus.RUNNING, TaskStatus.PENDING):
                    self._finish(task, TaskStatus.CANCELLED, error=TaskError(code=reason, message=message))
            execution.error = TaskError(code=reason, message=message)
        else:
            # Defensive: anything still pending could never become ready.
            for task in execution.tasks:
                if task.status == TaskStatus.PENDING:
                    self._finish(task, TaskStatus.SKIPPED, error=TaskError(
                        code="unreachable", message="Skipped: dependencies could not be satisfied."
                    ))

        execution.finished_at = utc_now()
        execution.duration_ms = round((time.perf_counter() - started) * 1000, 2)
        execution.refresh_totals()
        if cancelled:
            execution.status = ExecutionStatus.INTERRUPTED if reason == "interrupted" else ExecutionStatus.CANCELLED
        else:
            execution.status = self._final_status(execution)
        execution.report = build_report(execution)
        self._notify(execution)
        return execution

    def _notify(self, execution: Execution) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change(execution)
        except Exception:  # persistence problems must not break the run
            logger.exception("on_change failed for execution %s", execution.execution_id)

    # --- scheduling ------------------------------------------------------------

    @staticmethod
    def _is_ready(execution: Execution, task: TaskRun) -> bool:
        return task.status == TaskStatus.PENDING and all(
            execution.task(dep).status == TaskStatus.COMPLETED for dep in task.dependencies
        )

    def _skip_blocked(self, execution: Execution) -> None:
        # Tasks are in dependency order, so one pass propagates skips transitively.
        for task in execution.tasks:
            if task.status != TaskStatus.PENDING:
                continue
            blocker = next(
                (
                    execution.task(dep)
                    for dep in task.dependencies
                    if execution.task(dep).status in (TaskStatus.FAILED, TaskStatus.SKIPPED)
                ),
                None,
            )
            if blocker is not None:
                self._finish(task, TaskStatus.SKIPPED, error=TaskError(
                    code="dependency_failed",
                    message=f"Skipped: dependency '{blocker.id}' {blocker.status.value}.",
                ))
        execution.refresh_totals()

    @staticmethod
    def _mark_running(execution: Execution, task: TaskRun) -> None:
        task.status = TaskStatus.RUNNING
        task.started_at = utc_now()
        execution.refresh_totals()

    @staticmethod
    def _finish(task: TaskRun, status: TaskStatus, *, error: TaskError | None = None) -> None:
        task.status = status
        task.error = error
        task.finished_at = utc_now()
        if task.started_at is not None:
            task.duration_ms = round(
                (task.finished_at - task.started_at).total_seconds() * 1000, 2
            )

    @staticmethod
    def _final_status(execution: Execution) -> ExecutionStatus:
        if execution.counts.completed == execution.counts.total:
            return ExecutionStatus.COMPLETED
        if execution.counts.completed == 0:
            return ExecutionStatus.FAILED
        return ExecutionStatus.COMPLETED_WITH_ERRORS

    # --- one task -------------------------------------------------------------

    async def _tool_session(self, execution: Execution, task: TaskRun) -> ToolSession | None:
        """Tools for this task: the agent type's allowlist, bound to the execution's
        workspace. None when the agent type has no tools."""
        agent_type = task.agent_type.value
        allowed = self.tool_registry.allowed_for(agent_type, self.tool_allowlist)
        write_scope = self.write_scopes.get(agent_type)
        if write_scope is None:
            allowed = [t for t in allowed if t.name != "write_file"]
        if not allowed:
            return None
        names = [tool.name for tool in allowed]
        if not await self.gateway.tools_supported(execution.provider, execution.model):
            which = (
                f"model '{execution.model}' does not support tool calling (with Ollama, use a model "
                "such as llama3.2 or dolphin3-abliterated)"
                if self.gateway.supports_tools(execution.provider)
                else f"provider '{execution.provider}' does not support tool calling"
            )
            task.tools_note = (
                f"Tools {names} were not offered: {which}. The agent ran text-only and performed no actions."
            )
            return None
        task.tools_available = names
        session = ToolSession(
            self.tool_registry,
            allowed,
            ToolContext(
                execution_id=execution.execution_id,
                task_id=task.id,
                agent_type=agent_type,
                workspace=Workspace(self.workspace_root, execution.project_id),
                write_scope=write_scope,
            ),
        )
        task.tool_calls = session.invocations  # same list: GET sees calls live
        return session

    async def _run_task(self, execution: Execution, task: TaskRun) -> None:
        """Runs one agent (and its tool calls) and records the outcome. Never raises
        (except CancelledError, which the scheduler handles)."""
        trace = AgentTrace()
        try:
            agent = self.agents.get(task.agent_type.value)
            if agent is None:
                self._finish(task, TaskStatus.FAILED, error=TaskError(
                    code="agent_not_available",
                    message=f"No agent is registered for agent type '{task.agent_type.value}'.",
                ))
                return

            session = await self._tool_session(execution, task)
            result = await asyncio.wait_for(
                agent.run(
                    AgentTask(
                        id=task.id,
                        title=task.title,
                        description=task.description,
                        agent_type=task.agent_type.value,
                    ),
                    self._context(execution, task),
                    self.gateway,
                    ModelSettings(
                        provider=execution.provider,
                        model=execution.model,
                        temperature=execution.temperature,
                        max_tokens=execution.max_tokens,
                    ),
                    tools=session,
                    trace=trace,
                    max_tool_calls=self.max_tool_calls,
                ),
                timeout=self.task_timeout,
            )
            task.summary = result.summary
            task.output = result.output
            if "write_file" in task.tools_available and not any(
                c.tool == "write_file" and c.succeeded for c in task.tool_calls
            ):
                # Never let a summary like "Added the JavaScript" pass for a change that wasn't made.
                task.tools_note = (
                    "This task wrote no files: its result is text only (see the output). If the summary "
                    "describes file changes, they were not made."
                )
            if result.status == "completed":
                self._finish(task, TaskStatus.COMPLETED)
            else:
                self._finish(task, TaskStatus.FAILED, error=TaskError(
                    code="agent_reported_failure",
                    message="The agent reported that it could not complete the task.",
                ))
        except ModelGatewayError as exc:
            self._finish(task, TaskStatus.FAILED, error=TaskError(code=exc.code, message=exc.message))
        except AgentError as exc:
            self._finish(task, TaskStatus.FAILED, error=TaskError(code=exc.code, message=exc.message))
        except TimeoutError:
            self._finish(task, TaskStatus.FAILED, error=TaskError(
                code="task_timeout",
                message=f"The task did not finish within {self.task_timeout:g}s.",
            ))
        except Exception:
            logger.exception("Unexpected error in task '%s' of execution %s", task.id, execution.execution_id)
            self._finish(task, TaskStatus.FAILED, error=TaskError(
                code="internal_error", message="Unexpected error while running the task."
            ))
        finally:
            # Usage of every model call made, including on failure part-way.
            task.usage = trace.usage
            task.model = trace.model
            execution.refresh_totals()

    @staticmethod
    def _context(execution: Execution, task: TaskRun) -> AgentContext:
        # Only the task's direct dependencies are shared, not every prior output.
        dependency_results = [
            DependencyResult(
                task_id=dep.id,
                title=dep.title,
                agent_type=dep.agent_type.value,
                summary=dep.summary or "",
                output=dep.output or "",
            )
            for dep in (execution.task(dep_id) for dep_id in task.dependencies)
        ]
        return AgentContext(
            objective=execution.objective,
            execution_id=execution.execution_id,
            task_position=execution.tasks.index(task) + 1,
            task_count=len(execution.tasks),
            dependency_results=dependency_results,
            project_context=execution.project_context,
        )


def _describe_action(call) -> str:
    r = call.result or {}
    if call.tool == "run_tests":
        summary = f": {r['summary']}" if r.get("summary") else ""
        return f"tests {r.get('outcome', '?')} (exit {r.get('exit_code')}) on {r.get('target', '.')}{summary}"
    return f"{r.get('operation', 'done')} {r.get('path', '')} ({r.get('bytes_written', '?')} bytes)".rstrip()


def build_report(execution: Execution) -> str:
    """Deterministic consolidated report (no extra model call)."""
    c = execution.counts
    lines = [
        f"Objective: {execution.objective}",
        f"Status: {execution.status.value}. {c.completed} of {c.total} tasks completed, "
        f"{c.failed} failed, {c.skipped} skipped"
        + (f", {c.cancelled} cancelled." if c.cancelled else "."),
        f"Tokens: {execution.usage.input_tokens} input, {execution.usage.output_tokens} output.",
    ]
    if execution.error:
        lines.append(f"Execution error ({execution.error.code}): {execution.error.message}")
    lines += ["", "Tasks:"]
    for i, task in enumerate(execution.tasks, start=1):
        detail = task.summary if task.status == TaskStatus.COMPLETED else (
            task.error.message if task.error else ""
        )
        lines.append(f"{i}. [{task.status.value}] {task.id} - {task.title} ({task.agent_type.value}): {detail}")

    lines += ["", "Actions performed by tools (confirmed by tool results):"]
    done = [(t, c) for t in execution.tasks for c in t.tool_calls if c.succeeded and c.tool in ACTION_TOOLS]
    if done:
        for task, call in done:
            lines.append(f"- {task.id} ({task.agent_type.value}) {call.tool}: {_describe_action(call)}")
    else:
        lines.append("- None. No tool changed anything.")
    reads = Counter(
        c.tool for t in execution.tasks for c in t.tool_calls if c.succeeded and c.tool not in ACTION_TOOLS
    )
    if reads:
        lines.append(
            f"Read-only tool calls: {sum(reads.values())} ("
            + ", ".join(f"{name} x{count}" for name, count in sorted(reads.items())) + ")"
        )
    not_done = [(t, c) for t in execution.tasks for c in t.tool_calls if not c.succeeded]
    if not_done:
        lines += ["", "Tool calls that did NOT take effect:"]
        for task, call in not_done:
            code = call.error.code if call.error else call.status
            lines.append(f"- {task.id} ({task.agent_type.value}) {call.tool}: {call.status} ({code})")
    lines += [
        "",
        "Everything else in this report is model-generated text: suggestions, not executed actions.",
    ]

    # Final result = outputs of completed tasks that nothing else depends on.
    depended_on = {dep for t in execution.tasks for dep in t.dependencies}
    finals = [t for t in execution.tasks if t.id not in depended_on and t.status == TaskStatus.COMPLETED]
    for task in finals:
        output = task.output or ""
        if len(output) > MAX_REPORT_FINAL_OUTPUT_CHARS:
            output = output[:MAX_REPORT_FINAL_OUTPUT_CHARS] + "\n[truncated]"
        lines += ["", f"Final result from {task.id} ({task.agent_type.value}):", output]
    return "\n".join(lines)


def mark_interrupted(execution: Execution) -> Execution:
    """Finalize an execution that was active when the API process stopped."""
    message = CANCEL_MESSAGES["interrupted"]
    for task in execution.tasks:
        if task.status in (TaskStatus.RUNNING, TaskStatus.PENDING):
            ExecutionEngine._finish(task, TaskStatus.CANCELLED, error=TaskError(code="interrupted", message=message))
    execution.status = ExecutionStatus.INTERRUPTED
    execution.error = TaskError(code="interrupted", message=message)
    execution.finished_at = execution.finished_at or utc_now()
    execution.refresh_totals()
    execution.report = build_report(execution)
    return execution


async def execute_objective(
    request: ExecutionRequest,
    orchestrator: Orchestrator,
    engine: ExecutionEngine,
    registry: ExecutionRegistry,
    project_context: str | None = None,
) -> Execution:
    """Plan (with the existing self-repair), register, then run the plan.

    Planning errors propagate unchanged, exactly as from /plan; no execution is
    recorded for them.
    """
    plan_response = await orchestrator.create_plan(request, project_context=project_context)
    execution = Execution.from_plan(
        plan_response, request, request.max_concurrency or default_max_concurrency()
    )
    execution.project_context = project_context
    registry.add(execution)
    await engine.run(execution)
    registry.save(execution)
    return execution
