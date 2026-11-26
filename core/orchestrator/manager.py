"""Asynchronous execution lifecycle: background runs, cancellation, time limits.

``ExecutionManager.start`` registers an execution and returns immediately; an
asyncio task then (optionally) plans and runs it. Each execution has a hard
time limit; reaching it cancels the run exactly like a cancel request.
Everything stays in one process: no broker, no workers.
"""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta

from pydantic import BaseModel

from core.model_gateway import ModelGatewayError

from .errors import ExecutionNotActiveError, OrchestratorError, PlanDraftNotFoundError
from .execution import Execution, ExecutionRegistry, ExecutionRequest, ExecutionStatus, TaskError, utc_now
from .executor import CANCEL_MESSAGES, ExecutionEngine, build_report, default_execution_timeout
from .planner import Orchestrator
from .schemas import PlanResponse

logger = logging.getLogger(__name__)

DRAFT_TTL = timedelta(hours=1)
MAX_DRAFTS = 200


class PlanDraft(PlanResponse):
    """A generated plan waiting for the user's approval."""

    plan_id: str
    created_at: datetime
    expires_at: datetime
    request: ExecutionRequest


class PlanDraftStore:
    """In-memory, single-use plan drafts (lost on restart: regenerate then)."""

    def __init__(self, ttl: timedelta = DRAFT_TTL, max_entries: int = MAX_DRAFTS) -> None:
        self.ttl = ttl
        self.max_entries = max_entries
        self._drafts: dict[str, PlanDraft] = {}

    def create(self, request: ExecutionRequest, response: PlanResponse) -> PlanDraft:
        self._prune()
        now = utc_now()
        draft = PlanDraft(
            **response.model_dump(),
            plan_id=uuid.uuid4().hex,
            created_at=now,
            expires_at=now + self.ttl,
            request=request,
        )
        self._drafts[draft.plan_id] = draft
        return draft

    def take(self, plan_id: str) -> PlanDraft:
        """Return and remove a draft: a plan can be approved once."""
        self._prune()
        draft = self._drafts.pop(plan_id, None)
        if draft is None:
            raise PlanDraftNotFoundError(
                f"Plan '{plan_id}' was not found. Drafts expire after {int(self.ttl.total_seconds() // 60)} "
                "minutes, are single-use and are lost when the API restarts. Generate a new plan."
            )
        return draft

    def _prune(self) -> None:
        now = utc_now()
        for plan_id in [k for k, d in self._drafts.items() if d.expires_at <= now]:
            del self._drafts[plan_id]
        while len(self._drafts) >= self.max_entries:
            del self._drafts[next(iter(self._drafts))]


class ExecutionManager:
    def __init__(self, registry: ExecutionRegistry, *, execution_timeout: float | None = None) -> None:
        self.registry = registry
        self.execution_timeout = execution_timeout if execution_timeout is not None else default_execution_timeout()
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def start(
        self,
        execution: Execution,
        *,
        orchestrator: Orchestrator,
        engine: ExecutionEngine,
        plan_request: ExecutionRequest | None = None,
    ) -> Execution:
        """Register and launch. ``plan_request`` set = plan first (status PLANNING)."""
        self.registry.add(execution)
        task = asyncio.create_task(self._drive(execution, orchestrator, engine, plan_request))
        self._tasks[execution.execution_id] = task
        timer = asyncio.get_running_loop().call_later(
            self.execution_timeout, self.cancel, execution.execution_id, "execution_timeout"
        )
        task.add_done_callback(lambda _: (timer.cancel(), self._tasks.pop(execution.execution_id, None)))
        return execution

    def is_running(self, execution_id: str) -> bool:
        task = self._tasks.get(execution_id)
        return task is not None and not task.done()

    def cancel(self, execution_id: str, reason: str = "cancelled") -> bool:
        task = self._tasks.get(execution_id)
        if task is None or task.done():
            return False
        execution = self.registry.get(execution_id)
        if execution._cancel_reason is None:
            execution._cancel_reason = reason
        task.cancel()
        return True

    def request_cancel(self, execution_id: str) -> Execution:
        execution = self.registry.get(execution_id)
        if not self.cancel(execution_id):
            raise ExecutionNotActiveError(
                f"Execution '{execution_id}' is not running (status: {execution.status.value})."
            )
        return execution

    async def shutdown(self) -> None:
        """API shutdown: stop every run and record it as interrupted."""
        tasks = list(self._tasks.items())
        for execution_id, _ in tasks:
            self.cancel(execution_id, "interrupted")
        if tasks:
            await asyncio.gather(*(t for _, t in tasks), return_exceptions=True)

    async def _drive(
        self,
        execution: Execution,
        orchestrator: Orchestrator,
        engine: ExecutionEngine,
        plan_request: ExecutionRequest | None,
    ) -> None:
        try:
            if plan_request is not None:
                try:
                    plan = await orchestrator.create_plan(
                        plan_request, project_context=execution.project_context
                    )
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None:
                        current.uncancel()
                    self._finish_without_run(execution, execution._cancel_reason or "cancelled")
                    return
                except (ModelGatewayError, OrchestratorError) as exc:
                    self._fail(execution, exc.code, exc.message)
                    return
                execution.apply_plan(plan)
                self.registry.save(execution)
            await engine.run(execution)
        except Exception:
            logger.exception("Execution %s crashed", execution.execution_id)
            self._fail(execution, "internal_error", "Unexpected error while running the execution.")
        finally:
            self.registry.save(execution)

    def _fail(self, execution: Execution, code: str, message: str) -> None:
        execution.status = ExecutionStatus.FAILED
        execution.error = TaskError(code=code, message=message)
        execution.finished_at = utc_now()
        execution.refresh_totals()
        execution.report = build_report(execution)

    def _finish_without_run(self, execution: Execution, reason: str) -> None:
        execution.status = ExecutionStatus.INTERRUPTED if reason == "interrupted" else ExecutionStatus.CANCELLED
        execution.error = TaskError(code=reason, message=CANCEL_MESSAGES.get(reason, CANCEL_MESSAGES["cancelled"]))
        execution.finished_at = utc_now()
        execution.refresh_totals()
        execution.report = build_report(execution)


class StartedExecution(BaseModel):
    execution_id: str
    status: ExecutionStatus
