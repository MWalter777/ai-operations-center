"""Execution plan contract and dependency-graph validation."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.model_gateway import Usage


class AgentType(StrEnum):
    RESEARCHER = "researcher"
    ANALYST = "analyst"
    DEVELOPER = "developer"
    QA = "qa"
    REVIEWER = "reviewer"


class TaskStatus(StrEnum):
    # Plans always start every task as PENDING (the planner discards model-sent
    # statuses); the other states are set only by the execution engine.
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"  # stopped by a cancel request, an execution timeout or an API restart


class PlanTask(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1)
    agent_type: AgentType
    dependencies: list[str] = Field(default_factory=list)
    status: TaskStatus = TaskStatus.PENDING

    @field_validator("agent_type", mode="before")
    @classmethod
    def _normalize_agent_type(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("dependencies")
    @classmethod
    def _dedupe_dependencies(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(dep.strip() for dep in value))


class ExecutionPlan(BaseModel):
    objective: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    tasks: list[PlanTask] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_graph(self) -> "ExecutionPlan":
        self.tasks = order_tasks(self.tasks)
        return self


def order_tasks(tasks: list[PlanTask]) -> list[PlanTask]:
    """Validate the dependency graph and return tasks so dependencies come first.

    The order is stable: among tasks that are ready at the same time, the
    model's original order is kept. Raises ``ValueError`` describing every
    problem found at the first failing stage.
    """
    ids = [t.id for t in tasks]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"Duplicate task ids: {', '.join(duplicates)}")

    known = set(ids)
    errors: list[str] = []
    for task in tasks:
        if task.id in task.dependencies:
            errors.append(f"Task '{task.id}' depends on itself")
        missing = [d for d in task.dependencies if d not in known]
        if missing:
            errors.append(f"Task '{task.id}' depends on unknown task(s): {', '.join(missing)}")
    if errors:
        raise ValueError("; ".join(errors))

    # Kahn's algorithm; whatever cannot be scheduled sits on or behind a cycle.
    remaining = {t.id: set(t.dependencies) for t in tasks}
    ordered: list[PlanTask] = []
    while True:
        ready = [t for t in tasks if t.id in remaining and not remaining[t.id]]
        if not ready:
            break
        for task in ready:
            del remaining[task.id]
            ordered.append(task)
        for deps in remaining.values():
            deps.difference_update(t.id for t in ready)

    if remaining:
        stuck = [t.id for t in tasks if t.id in remaining]
        raise ValueError(f"Circular dependency among tasks: {', '.join(stuck)}")
    return ordered


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    objective: str = Field(min_length=1, max_length=4000)
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    # Generous default: on current Claude models thinking tokens count toward
    # max_tokens, so a tight cap can truncate the plan. Only used tokens are billed.
    max_tokens: int = Field(default=16_000, gt=0, le=200_000)


class PlanResponse(BaseModel):
    plan: ExecutionPlan
    provider: str
    model: str
    usage: Usage = Field(description="Summed across every model call, repair included.")
    attempts: int = Field(default=1, ge=1, le=2, description="Model calls made: 1, or 2 with a repair.")
    repair_attempted: bool = False
    repair_succeeded: bool | None = Field(
        default=None, description="null when no repair was needed."
    )
