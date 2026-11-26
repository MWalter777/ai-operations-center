"""Execution state models and the execution registry (memory + optional SQLite)."""

import builtins
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from core.model_gateway import Usage
from core.tools import ToolInvocation

from .errors import ExecutionActiveError, ExecutionNotFoundError, ProjectBusyError, ProjectNotFoundError
from .schemas import AgentType, PlanRequest, PlanResponse, TaskStatus

MAX_CONCURRENCY_LIMIT = 10
PROJECT_ID_PATTERN = r"^[0-9a-f]{32}$"
PROJECT_NAME_MAX = 120


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def add_usage(*usages: Usage) -> Usage:
    return Usage(
        input_tokens=sum(u.input_tokens for u in usages),
        output_tokens=sum(u.output_tokens for u in usages),
    )


class ExecutionStatus(StrEnum):
    PLANNING = "planning"  # async start without an approved plan: the plan is being generated
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"  # every task completed
    COMPLETED_WITH_ERRORS = "completed_with_errors"  # some completed, some failed/skipped
    FAILED = "failed"  # no task completed, or planning failed
    CANCELLED = "cancelled"  # cancel request or execution timeout
    INTERRUPTED = "interrupted"  # the API stopped while it was running


ACTIVE_STATUSES = frozenset({ExecutionStatus.PLANNING, ExecutionStatus.PENDING, ExecutionStatus.RUNNING})


class TaskError(BaseModel):
    code: str
    message: str


class TaskRun(BaseModel):
    """A plan task plus its execution state."""

    id: str
    title: str
    description: str
    agent_type: AgentType
    dependencies: list[str]
    status: TaskStatus = TaskStatus.PENDING
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: float | None = None
    summary: str | None = None
    output: str | None = None
    error: TaskError | None = None
    usage: Usage = Field(default_factory=Usage)
    model: str | None = Field(default=None, description="Model that served the agent call.")
    tools_available: list[str] = Field(
        default_factory=list, description="Tools offered to the agent for this task (its allowlist)."
    )
    tools_note: str | None = Field(
        default=None, description="Why allowlisted tools were not offered, if they were not."
    )
    tool_calls: list[ToolInvocation] = Field(
        default_factory=list,
        description="Every tool call the model requested, in order, with what actually happened.",
    )


class PlanningInfo(BaseModel):
    attempts: int = 0
    repair_attempted: bool = False
    repair_succeeded: bool | None = None
    usage: Usage = Field(default_factory=Usage)
    source: Literal["generated", "approved_draft"] = Field(
        default="generated",
        description="'approved_draft' when the user reviewed the plan before starting.",
    )


class TaskCounts(BaseModel):
    total: int = 0
    pending: int = 0
    running: int = 0
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: int = 0


class ExecutionRequest(PlanRequest):
    """PlanRequest plus execution options."""

    max_concurrency: int | None = Field(
        default=None,
        ge=1,
        le=MAX_CONCURRENCY_LIMIT,
        description="Tasks run at once. Default: ORCHESTRATOR_MAX_CONCURRENCY or 3.",
    )
    project_id: str | None = Field(
        default=None,
        pattern=PROJECT_ID_PATTERN,
        description="Continue this project: reuse its workspace and give the planner and agents its history.",
    )


class StartExecutionRequest(BaseModel):
    """Body of the asynchronous start endpoint: either an approved plan draft
    (``plan_id`` from POST /plans) or an objective to plan in the background."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    plan_id: str | None = Field(default=None, description="Approved draft from POST /plans.")
    objective: str | None = Field(default=None, min_length=1, max_length=4000)
    provider: str | None = Field(default=None, min_length=1)
    model: str | None = Field(default=None, min_length=1)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=16_000, gt=0, le=200_000)
    max_concurrency: int | None = Field(default=None, ge=1, le=MAX_CONCURRENCY_LIMIT)
    project_id: str | None = Field(default=None, pattern=PROJECT_ID_PATTERN)

    @model_validator(mode="after")
    def _plan_or_objective(self) -> "StartExecutionRequest":
        if self.plan_id is None and not (self.objective and self.provider and self.model):
            raise ValueError("Provide either plan_id, or objective, provider and model.")
        if self.plan_id is not None and (self.objective or self.provider or self.model):
            raise ValueError("With plan_id, objective/provider/model come from the approved plan; omit them.")
        if self.plan_id is not None and self.project_id is not None:
            raise ValueError("With plan_id, the project comes from the approved plan; omit project_id.")
        return self

    def plan_request(self) -> ExecutionRequest:
        return ExecutionRequest(
            objective=self.objective or "",
            provider=self.provider or "",
            model=self.model or "",
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            max_concurrency=self.max_concurrency,
            project_id=self.project_id,
        )


class Execution(BaseModel):
    model_config = ConfigDict(validate_assignment=False)

    execution_id: str
    project_id: str = Field(
        default="", description="Project (shared workspace) this run belongs to; its own id for a new project."
    )
    status: ExecutionStatus = ExecutionStatus.PENDING
    objective: str
    summary: str = ""
    provider: str
    model: str
    max_concurrency: int
    created_at: datetime = Field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: float | None = None
    planning: PlanningInfo = Field(default_factory=PlanningInfo)
    tasks: list[TaskRun] = Field(default_factory=list)
    counts: TaskCounts = Field(default_factory=TaskCounts)
    progress: float = Field(default=0.0, description="Percent of tasks that reached a final state.")
    usage: Usage = Field(default_factory=Usage, description="Planning + all agent calls.")
    error: TaskError | None = Field(
        default=None, description="Execution-level failure: planning error, cancellation, interruption."
    )
    report: str | None = None
    # Sampling settings reused for every agent call; internal, not returned.
    temperature: float = Field(default=0.2, exclude=True)
    max_tokens: int = Field(default=16_000, exclude=True)
    # History of earlier runs + workspace snapshot given to planner and agents
    # when continuing a project. Internal, not returned.
    project_context: str | None = Field(default=None, exclude=True)
    _cancel_reason: str | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _default_project(self) -> "Execution":
        # Runs recorded before projects existed are each their own project,
        # whose workspace directory is already workspace/<execution_id>/.
        if not self.project_id:
            self.project_id = self.execution_id
        return self

    @classmethod
    def from_plan(
        cls, plan_response: PlanResponse, request: PlanRequest, max_concurrency: int
    ) -> "Execution":
        execution = cls(
            execution_id=uuid.uuid4().hex,
            project_id=getattr(request, "project_id", None) or "",
            objective=plan_response.plan.objective,
            provider=plan_response.provider,
            model=plan_response.model,
            max_concurrency=max_concurrency,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
        )
        execution.apply_plan(plan_response)
        return execution

    @classmethod
    def planning_for(cls, request: PlanRequest, max_concurrency: int) -> "Execution":
        """An execution whose plan is still being generated (async start)."""
        execution = cls(
            execution_id=uuid.uuid4().hex,
            project_id=getattr(request, "project_id", None) or "",
            status=ExecutionStatus.PLANNING,
            objective=request.objective,
            provider=request.provider,
            model=request.model,
            max_concurrency=max_concurrency,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
        )
        execution.refresh_totals()
        return execution

    def apply_plan(self, plan_response: PlanResponse, source: str = "generated") -> None:
        plan = plan_response.plan
        self.objective = plan.objective
        self.summary = plan.summary
        self.model = plan_response.model or self.model
        self.planning = PlanningInfo(
            attempts=plan_response.attempts,
            repair_attempted=plan_response.repair_attempted,
            repair_succeeded=plan_response.repair_succeeded,
            usage=plan_response.usage,
            source=source,
        )
        self.tasks = [
            TaskRun(
                id=t.id,
                title=t.title,
                description=t.description,
                agent_type=t.agent_type,
                dependencies=list(t.dependencies),
            )
            for t in plan.tasks
        ]
        if self.status == ExecutionStatus.PLANNING:
            self.status = ExecutionStatus.PENDING
        self.refresh_totals()

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    def task(self, task_id: str) -> TaskRun:
        return next(t for t in self.tasks if t.id == task_id)

    def refresh_totals(self) -> None:
        counts = TaskCounts(total=len(self.tasks))
        for t in self.tasks:
            setattr(counts, t.status.value, getattr(counts, t.status.value) + 1)
        self.counts = counts
        finished = counts.completed + counts.failed + counts.skipped + counts.cancelled
        self.progress = round(100 * finished / counts.total, 1) if counts.total else 0.0
        self.usage = add_usage(self.planning.usage, *(t.usage for t in self.tasks))

    def to_summary(self) -> "ExecutionSummary":
        return ExecutionSummary(
            execution_id=self.execution_id,
            project_id=self.project_id,
            status=self.status,
            objective=self.objective,
            provider=self.provider,
            model=self.model,
            created_at=self.created_at,
            started_at=self.started_at,
            finished_at=self.finished_at,
            duration_ms=self.duration_ms,
            counts=self.counts,
            progress=self.progress,
            usage=self.usage,
            error=self.error,
            agents=sorted({t.agent_type.value for t in self.tasks}),
            tool_calls=sum(len(t.tool_calls) for t in self.tasks),
        )


class ExecutionSummary(BaseModel):
    """List view of an execution (no task outputs)."""

    execution_id: str
    project_id: str
    status: ExecutionStatus
    objective: str
    provider: str
    model: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: float | None
    counts: TaskCounts
    progress: float
    usage: Usage
    error: TaskError | None
    agents: list[str]
    tool_calls: int


class ExecutionPage(BaseModel):
    items: list[ExecutionSummary]
    total: int
    limit: int
    offset: int


class ProjectSummary(BaseModel):
    """A project: one workspace and every execution that worked on it."""

    project_id: str
    name: str
    created_at: datetime
    updated_at: datetime
    executions: int
    active: bool
    last_execution_id: str
    last_status: ExecutionStatus
    last_objective: str
    last_provider: str
    last_model: str
    usage: Usage


class ProjectPage(BaseModel):
    items: list[ProjectSummary]
    total: int
    limit: int
    offset: int


def summarize_project(history: list[Execution], name: str | None = None) -> ProjectSummary:
    """``history`` is the project's executions, oldest first."""
    first, last = history[0], history[-1]
    default_name = first.objective if len(first.objective) <= 80 else first.objective[:79].rstrip() + "…"
    return ProjectSummary(
        project_id=first.project_id,
        name=name or default_name,
        created_at=first.created_at,
        updated_at=max(e.finished_at or e.created_at for e in history),
        executions=len(history),
        active=any(e.status in ACTIVE_STATUSES for e in history),
        last_execution_id=last.execution_id,
        last_status=last.status,
        last_objective=last.objective,
        last_provider=last.provider,
        last_model=last.model,
        usage=add_usage(*(e.usage for e in history)),
    )


class ExecutionRegistry:
    """Executions by id: live objects in memory, plus an optional persistent
    ``store`` (SQLite) that keeps history across API restarts.

    Memory keeps at most ``max_entries``; when full, the oldest finished
    executions are evicted first (active ones never are). Evicted or
    pre-restart executions are still served from the store.
    """

    def __init__(self, max_entries: int = 100, store: "ExecutionStoreProtocol | None" = None) -> None:
        self.max_entries = max_entries
        self.store = store
        self._items: OrderedDict[str, Execution] = OrderedDict()
        self._names: dict[str, str] = {}  # project names without a store

    def add(self, execution: Execution) -> None:
        self._items[execution.execution_id] = execution
        self.save(execution)
        self._evict()

    def save(self, execution: Execution) -> None:
        """Persist the current state (no-op without a store)."""
        if self.store is not None:
            self.store.save(execution)

    def get(self, execution_id: str) -> Execution:
        execution = self._items.get(execution_id)
        if execution is None and self.store is not None:
            execution = self.store.load(execution_id)
        if execution is None:
            raise ExecutionNotFoundError(f"Execution '{execution_id}' was not found.")
        return execution

    def list(self, statuses: list[ExecutionStatus] | None = None, limit: int = 50, offset: int = 0) -> ExecutionPage:
        if self.store is not None:
            items, total = self.store.list(statuses, limit, offset)
            # Prefer the live in-memory object (fresher than the last save).
            items = [self._items.get(e.execution_id, e) for e in items]
        else:
            everything = sorted(self._items.values(), key=lambda e: e.created_at, reverse=True)
            if statuses:
                everything = [e for e in everything if e.status in statuses]
            total, items = len(everything), everything[offset: offset + limit]
        return ExecutionPage(items=[e.to_summary() for e in items], total=total, limit=limit, offset=offset)

    def recent(self, limit: int = 500) -> builtins.list[Execution]:
        if self.store is not None:
            items, _ = self.store.list(None, limit, 0)
            return [self._items.get(e.execution_id, e) for e in items]
        return sorted(self._items.values(), key=lambda e: e.created_at, reverse=True)[:limit]

    # --- projects ---------------------------------------------------------------

    def project_history(self, project_id: str) -> builtins.list[Execution]:
        """Executions of one project, oldest first (live objects preferred)."""
        if self.store is not None:
            stored = self.store.by_project(project_id)
            found = {e.execution_id: self._items.get(e.execution_id, e) for e in stored}
        else:
            found = {}
        for e in self._items.values():  # not yet persisted, or no store
            if e.project_id == project_id:
                found.setdefault(e.execution_id, e)
        return sorted(found.values(), key=lambda e: e.created_at)

    def project(self, project_id: str) -> ProjectSummary:
        history = self.project_history(project_id)
        if not history:
            raise ProjectNotFoundError(f"Project '{project_id}' was not found.")
        return summarize_project(history, self._project_names([project_id]).get(project_id))

    def projects(self, limit: int = 50, offset: int = 0) -> ProjectPage:
        if self.store is not None:
            ids, total = self.store.project_ids(limit, offset)
        else:
            latest: dict[str, datetime] = {}
            for e in self._items.values():
                latest[e.project_id] = max(latest.get(e.project_id, e.created_at), e.created_at)
            ordered = sorted(latest, key=lambda p: latest[p], reverse=True)
            total, ids = len(ordered), ordered[offset: offset + limit]
        names = self._project_names(ids)
        items = [summarize_project(h, names.get(p)) for p in ids if (h := self.project_history(p))]
        return ProjectPage(items=items, total=total, limit=limit, offset=offset)

    def rename_project(self, project_id: str, name: str) -> ProjectSummary:
        self.project(project_id)  # 404 for unknown projects
        if self.store is not None:
            self.store.set_project_name(project_id, name)
        else:
            self._names[project_id] = name
        return self.project(project_id)

    # --- deletion -------------------------------------------------------------------
    # Active executions are never deleted: the engine still mutates and saves them.

    def delete_execution(self, execution_id: str) -> Execution:
        """Remove one finished execution. Returns it. If it was the project's last
        execution, the project's name goes too (the caller removes its workspace)."""
        execution = self.get(execution_id)
        if execution.status in ACTIVE_STATUSES:
            raise ExecutionActiveError(
                f"Execution '{execution_id}' is still {execution.status.value}. Cancel it first."
            )
        self._items.pop(execution_id, None)
        if self.store is not None:
            self.store.delete_execution(execution_id)
        if not self.project_history(execution.project_id):
            self._forget_project(execution.project_id)
        return execution

    def delete_project(self, project_id: str) -> builtins.list[Execution]:
        """Remove every execution of an idle project and its name. Returns them."""
        history = self.project_history(project_id)
        if not history:
            raise ProjectNotFoundError(f"Project '{project_id}' was not found.")
        if any(e.status in ACTIVE_STATUSES for e in history):
            raise ProjectBusyError("A run of this project is in progress. Cancel it or wait for it to finish.")
        for e in history:
            self._items.pop(e.execution_id, None)
        self._forget_project(project_id)
        return history

    def _forget_project(self, project_id: str) -> None:
        if self.store is not None:
            self.store.delete_project(project_id)
        self._names.pop(project_id, None)

    def _project_names(self, ids: builtins.list[str]) -> dict[str, str]:
        if self.store is not None:
            return self.store.project_names(ids)
        return {p: self._names[p] for p in ids if p in self._names}

    def __len__(self) -> int:
        return len(self._items)

    def _evict(self) -> None:
        for execution_id in list(self._items):
            if len(self._items) <= self.max_entries:
                break
            if self._items[execution_id].status not in ACTIVE_STATUSES:
                del self._items[execution_id]


class ExecutionStoreProtocol:  # pragma: no cover - typing helper
    def save(self, execution: Execution) -> None: ...
    def load(self, execution_id: str) -> Execution | None: ...
    def list(
        self, statuses: list[ExecutionStatus] | None, limit: int, offset: int
    ) -> tuple[list[Execution], int]: ...
    def by_project(self, project_id: str) -> builtins.list[Execution]: ...
    def project_ids(self, limit: int, offset: int) -> tuple[builtins.list[str], int]: ...
    def project_names(self, ids: builtins.list[str]) -> dict[str, str]: ...
    def set_project_name(self, project_id: str, name: str) -> None: ...
    def delete_execution(self, execution_id: str) -> None: ...
    def delete_project(self, project_id: str) -> None: ...
