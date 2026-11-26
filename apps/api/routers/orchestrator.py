from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from core.model_gateway import ModelGateway, Usage
from core.orchestrator import (
    Execution,
    ExecutionActiveError,
    ExecutionAlreadyStartedError,
    ExecutionEngine,
    ExecutionManager,
    ExecutionNotActiveError,
    ExecutionNotFoundError,
    ExecutionPage,
    ExecutionRegistry,
    ExecutionRequest,
    ExecutionStatus,
    Orchestrator,
    OrchestratorError,
    PlanDraft,
    PlanDraftNotFoundError,
    PlanDraftStore,
    PlanRequest,
    PlanResponse,
    ProjectBusyError,
    ProjectNotFoundError,
    StartExecutionRequest,
    TaskStatus,
    build_project_context,
    execute_objective,
)
from core.orchestrator.executor import default_max_concurrency
from core.tools import ToolError, ToolRegistry, Workspace, WorkspaceFile, is_valid_execution_id
from routers.models import get_model_gateway

router = APIRouter(prefix="/api/v1/orchestrator", tags=["orchestrator"])

# Plan errors (invalid model output) are upstream failures: 502 unless listed.
ERROR_STATUS: dict[type[OrchestratorError], int] = {
    ExecutionNotFoundError: status.HTTP_404_NOT_FOUND,
    PlanDraftNotFoundError: status.HTTP_404_NOT_FOUND,
    ExecutionAlreadyStartedError: status.HTTP_409_CONFLICT,
    ExecutionNotActiveError: status.HTTP_409_CONFLICT,
    ProjectNotFoundError: status.HTTP_404_NOT_FOUND,
    ProjectBusyError: status.HTTP_409_CONFLICT,
    ExecutionActiveError: status.HTTP_409_CONFLICT,
}

PREVIEW_MAX_CHARS = 200_000


def get_orchestrator(
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
) -> Orchestrator:
    return Orchestrator(gateway)


def get_workspace_root(request: Request) -> Path:
    return request.app.state.workspace_root


def get_execution_registry(request: Request) -> ExecutionRegistry:
    return request.app.state.execution_registry


def get_tool_registry(request: Request) -> ToolRegistry:
    return request.app.state.tool_registry


def get_execution_manager(request: Request) -> ExecutionManager:
    return request.app.state.execution_manager


def get_plan_drafts(request: Request) -> PlanDraftStore:
    return request.app.state.plan_drafts


def get_execution_engine(
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    tool_registry: Annotated[ToolRegistry, Depends(get_tool_registry)],
) -> ExecutionEngine:
    return ExecutionEngine(
        gateway, workspace_root=workspace_root, tool_registry=tool_registry, on_change=registry.save
    )


async def orchestrator_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, OrchestratorError)
    status_code = next(
        (ERROR_STATUS[cls] for cls in type(exc).__mro__ if cls in ERROR_STATUS),
        status.HTTP_502_BAD_GATEWAY,
    )
    return _error(status_code, exc.code, exc.message, provider=exc.provider, details=exc.details, attempts=exc.attempts)


def _error(status_code: int, code: str, message: str, **extra: Any) -> JSONResponse:
    body = {"code": code, "message": message, "provider": None, "details": [], "attempts": 1, **extra}
    return JSONResponse(status_code=status_code, content={"error": body})


# --- projects ------------------------------------------------------------------------


def project_context_for(project_id: str | None, registry: ExecutionRegistry, workspace_root: Path) -> str | None:
    """Validate that a project can be continued and build its context.

    404 for an unknown project; 409 while one of its executions is still active
    (runs of a project share one workspace, so they never overlap)."""
    if project_id is None:
        return None
    history = registry.project_history(project_id)
    if not history:
        raise ProjectNotFoundError(f"Project '{project_id}' was not found.")
    active = next((e for e in history if e.is_active), None)
    if active is not None:
        raise ProjectBusyError(
            f"Project '{project_id}' already has an active execution ({active.execution_id}). "
            "Wait for it to finish or cancel it."
        )
    return build_project_context(history, Workspace(workspace_root, project_id))


# --- planning ------------------------------------------------------------------------


@router.post("/plan", response_model=PlanResponse)
async def create_plan(
    body: PlanRequest,
    orchestrator: Annotated[Orchestrator, Depends(get_orchestrator)],
) -> PlanResponse:
    return await orchestrator.create_plan(body)


@router.post("/plans", response_model=PlanDraft, status_code=status.HTTP_201_CREATED)
async def create_plan_draft(
    body: ExecutionRequest,
    orchestrator: Annotated[Orchestrator, Depends(get_orchestrator)],
    drafts: Annotated[PlanDraftStore, Depends(get_plan_drafts)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> PlanDraft:
    """Generate a plan for review. Approve it with POST /executions {"plan_id"}.
    The draft is kept server-side, so the approved plan cannot be altered.
    With ``project_id`` the plan continues that project."""
    context = project_context_for(body.project_id, registry, workspace_root)
    return drafts.create(body, await orchestrator.create_plan(body, project_context=context))


# --- execution ------------------------------------------------------------------------


@router.post("/execute", response_model=Execution)
async def execute(
    body: ExecutionRequest,
    orchestrator: Annotated[Orchestrator, Depends(get_orchestrator)],
    engine: Annotated[ExecutionEngine, Depends(get_execution_engine)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> Execution:
    """Plan and run synchronously; returns the final execution report.

    Returns 200 whenever execution ran, even if tasks failed (see ``status``).
    Planning failures return the same errors as /plan.
    """
    context = project_context_for(body.project_id, registry, workspace_root)
    return await execute_objective(body, orchestrator, engine, registry, project_context=context)


@router.post("/executions", response_model=Execution, status_code=status.HTTP_202_ACCEPTED)
async def start_execution(
    body: StartExecutionRequest,
    orchestrator: Annotated[Orchestrator, Depends(get_orchestrator)],
    engine: Annotated[ExecutionEngine, Depends(get_execution_engine)],
    manager: Annotated[ExecutionManager, Depends(get_execution_manager)],
    drafts: Annotated[PlanDraftStore, Depends(get_plan_drafts)],
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> Execution:
    """Start an execution in the background and return at once (202).

    With ``plan_id`` the approved draft runs as reviewed; otherwise the plan is
    generated in the background (status ``planning``). Poll GET /executions/{id}.
    """
    if body.plan_id is not None:
        draft = drafts.take(body.plan_id)
        request = draft.request
        # Re-checked at approval: the project may have started another run meanwhile.
        context = project_context_for(request.project_id, registry, workspace_root)
        concurrency = body.max_concurrency or request.max_concurrency or default_max_concurrency()
        execution = Execution.from_plan(draft, request, concurrency)
        execution.apply_plan(draft, source="approved_draft")
        execution.project_context = context
        return manager.start(execution, orchestrator=orchestrator, engine=engine)

    request = body.plan_request()
    gateway.registry.get(request.provider)  # unknown provider: 404 now, not a failed run later
    context = project_context_for(request.project_id, registry, workspace_root)
    execution = Execution.planning_for(request, request.max_concurrency or default_max_concurrency())
    execution.project_context = context
    return manager.start(execution, orchestrator=orchestrator, engine=engine, plan_request=request)


@router.get("/executions", response_model=ExecutionPage)
async def list_executions(
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    status_filter: Annotated[
        str | None, Query(alias="status", description="Comma-separated statuses, e.g. running,failed")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ExecutionPage | JSONResponse:
    statuses = None
    if status_filter:
        try:
            statuses = [ExecutionStatus(s.strip()) for s in status_filter.split(",") if s.strip()]
        except ValueError:
            valid = ", ".join(s.value for s in ExecutionStatus)
            return _error(422, "invalid_status", f"Unknown status filter. Valid values: {valid}.")
    return registry.list(statuses, limit, offset)


@router.get("/executions/{execution_id}", response_model=Execution)
async def get_execution(
    execution_id: str,
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
) -> Execution:
    return registry.get(execution_id)


@router.post("/executions/{execution_id}/cancel", response_model=Execution, status_code=status.HTTP_202_ACCEPTED)
async def cancel_execution(
    execution_id: str,
    manager: Annotated[ExecutionManager, Depends(get_execution_manager)],
) -> Execution:
    """Request cancellation. Running agents are stopped; finished tasks and files
    already written are kept. The status becomes ``cancelled`` shortly after."""
    return manager.request_cancel(execution_id)


# --- statistics -----------------------------------------------------------------------


class AgentActivity(BaseModel):
    agent_type: str
    total: int = 0
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: int = 0
    running: int = 0
    pending: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


class RecentFailure(BaseModel):
    execution_id: str
    objective: str
    status: ExecutionStatus
    created_at: datetime
    task_id: str | None
    agent_type: str | None
    code: str
    message: str


class ExecutionStats(BaseModel):
    window: int
    executions_total: int
    by_status: dict[str, int]
    active: int
    usage: Usage
    agents: list[AgentActivity]
    tools: dict[str, dict[str, int]]
    recent_failures: list[RecentFailure]


@router.get("/stats", response_model=ExecutionStats)
async def execution_stats(
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    window: Annotated[int, Query(ge=1, le=2000)] = 500,
) -> ExecutionStats:
    """Aggregates over the most recent ``window`` executions (real recorded data only)."""
    executions = registry.recent(window)
    by_status = Counter(e.status.value for e in executions)
    agents: dict[str, AgentActivity] = {}
    tools: dict[str, Counter] = defaultdict(Counter)
    failures: list[RecentFailure] = []
    for e in executions:
        for t in e.tasks:
            a = agents.setdefault(t.agent_type.value, AgentActivity(agent_type=t.agent_type.value))
            a.total += 1
            setattr(a, t.status.value, getattr(a, t.status.value) + 1)
            a.tool_calls += len(t.tool_calls)
            a.input_tokens += t.usage.input_tokens
            a.output_tokens += t.usage.output_tokens
            for call in t.tool_calls:
                tools[call.tool][call.status] += 1
            if t.status == TaskStatus.FAILED and t.error and len(failures) < 10:
                failures.append(RecentFailure(
                    execution_id=e.execution_id, objective=e.objective, status=e.status, created_at=e.created_at,
                    task_id=t.id, agent_type=t.agent_type.value, code=t.error.code, message=t.error.message,
                ))
        if e.error and e.status == ExecutionStatus.FAILED and len(failures) < 10:
            failures.append(RecentFailure(
                execution_id=e.execution_id, objective=e.objective, status=e.status, created_at=e.created_at,
                task_id=None, agent_type=None, code=e.error.code, message=e.error.message,
            ))
    return ExecutionStats(
        window=window,
        executions_total=len(executions),
        by_status=dict(by_status),
        active=sum(1 for e in executions if e.is_active),
        usage=Usage(
            input_tokens=sum(e.usage.input_tokens for e in executions),
            output_tokens=sum(e.usage.output_tokens for e in executions),
        ),
        agents=sorted(agents.values(), key=lambda a: a.agent_type),
        tools={name: dict(counts) for name, counts in sorted(tools.items())},
        recent_failures=failures,
    )


# --- workspace -------------------------------------------------------------------------


class WorkspaceListing(BaseModel):
    execution_id: str
    files: list[WorkspaceFile]
    total_files: int
    total_bytes: int


class FilePreview(BaseModel):
    execution_id: str
    path: str
    size_bytes: int
    binary: bool
    content: str | None
    truncated: bool


def _workspace_for(execution_id: str, registry: ExecutionRegistry, root: Path) -> Workspace:
    """Workspace of an execution: its project's directory. Validates the id
    before any filesystem access."""
    if not is_valid_execution_id(execution_id):
        raise ExecutionNotFoundError(f"Execution '{execution_id}' was not found.")
    try:
        return Workspace(root, registry.get(execution_id).project_id)
    except ExecutionNotFoundError:
        # No record (e.g. lost history): the files of a first run live under its own id.
        workspace = Workspace(root, execution_id)
        if workspace.directory.is_dir():
            return workspace
        raise


def listing(workspace: Workspace) -> "WorkspaceListing":
    files = workspace.list_files()
    return WorkspaceListing(
        execution_id=workspace.execution_id,
        files=files,
        total_files=len(files),
        total_bytes=sum(f.size_bytes for f in files),
    )


def preview(workspace: Workspace, path: str) -> "FilePreview | JSONResponse":
    result = _read(workspace, path)
    if isinstance(result, JSONResponse):
        return result
    relative, data = result
    try:
        text = None if b"\x00" in data else data.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    return FilePreview(
        execution_id=workspace.execution_id,
        path=relative,
        size_bytes=len(data),
        binary=text is None,
        content=text[:PREVIEW_MAX_CHARS] if text is not None else None,
        truncated=text is not None and len(text) > PREVIEW_MAX_CHARS,
    )


def download(workspace: Workspace, path: str) -> Response:
    """Always an attachment with a generic content type, so a generated
    HTML/JS file is never rendered by the browser."""
    result = _read(workspace, path)
    if isinstance(result, JSONResponse):
        return result
    relative, data = result
    name = PurePosixPath(relative).name
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


_FILE_ERROR_STATUS = {"file_not_found": 404, "file_too_large": 413}


def remove_file(workspace: Workspace, path: str) -> Response:
    """Delete one workspace file (same path validation as reads)."""
    try:
        workspace.delete_file(path)
    except ToolError as exc:
        return _error(_FILE_ERROR_STATUS.get(exc.code, 400), exc.code, exc.message)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def forget_project_data(request: Request, project_id: str, workspace_root: Path) -> None:
    """After a project's last execution is deleted: remove its workspace files and
    detach conversations that used it as context."""
    if is_valid_execution_id(project_id):
        Workspace(workspace_root, project_id).delete_all()
    chat_store = getattr(request.app.state, "chat_store", None)
    if chat_store is not None:
        chat_store.detach_project(project_id)


def _read(workspace: Workspace, path: str) -> tuple[str, bytes] | JSONResponse:
    try:
        return workspace.read_bytes(path)
    except ToolError as exc:
        return _error(_FILE_ERROR_STATUS.get(exc.code, 400), exc.code, exc.message)


@router.delete("/executions/{execution_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_execution(
    execution_id: str,
    request: Request,
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> Response:
    """Delete one finished run (409 ``execution_active`` while it runs). The
    project's files stay, unless this was its last run: then the project and its
    workspace are deleted too."""
    if not is_valid_execution_id(execution_id):
        raise ExecutionNotFoundError(f"Execution '{execution_id}' was not found.")
    execution = registry.delete_execution(execution_id)
    if not registry.project_history(execution.project_id):
        forget_project_data(request, execution.project_id, workspace_root)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/executions/{execution_id}/files", response_model=WorkspaceListing)
async def list_workspace_files(
    execution_id: str,
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> WorkspaceListing:
    """Files in this execution's project workspace: relative paths and size only,
    never host paths. Files are on disk, so they stay listable after an API restart."""
    return listing(_workspace_for(execution_id, registry, workspace_root))


@router.get("/executions/{execution_id}/files/content", response_model=FilePreview)
async def preview_workspace_file(
    execution_id: str,
    path: Annotated[str, Query(min_length=1, max_length=255)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> FilePreview | JSONResponse:
    """Text preview of one workspace file (same path validation as the tools)."""
    return preview(_workspace_for(execution_id, registry, workspace_root), path)


@router.get("/executions/{execution_id}/files/download")
async def download_workspace_file(
    execution_id: str,
    path: Annotated[str, Query(min_length=1, max_length=255)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> Response:
    """Download one workspace file (served as an attachment, never rendered)."""
    return download(_workspace_for(execution_id, registry, workspace_root), path)
