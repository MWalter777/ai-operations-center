"""Projects: a workspace plus every execution that worked on it.

A new execution starts a new project; ``project_id`` on POST /orchestrator/plans
or /orchestrator/executions continues one (see ``project_context_for``).
"""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from core.orchestrator import ExecutionRegistry, ExecutionSummary, ProjectNotFoundError, ProjectPage, ProjectSummary
from core.orchestrator.execution import PROJECT_NAME_MAX
from core.tools import Workspace, is_valid_execution_id
from routers.orchestrator import (
    FilePreview,
    WorkspaceListing,
    download,
    get_execution_registry,
    get_workspace_root,
    listing,
    preview,
)

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


class ProjectDetail(BaseModel):
    project: ProjectSummary
    executions: list[ExecutionSummary] = Field(description="Newest first.")
    total_files: int
    total_bytes: int


class RenameProject(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=PROJECT_NAME_MAX)


def _workspace(project_id: str, registry: ExecutionRegistry, root: Path) -> Workspace:
    if not is_valid_execution_id(project_id):
        raise ProjectNotFoundError(f"Project '{project_id}' was not found.")
    registry.project(project_id)  # 404 for unknown projects
    return Workspace(root, project_id)


@router.get("", response_model=ProjectPage)
async def list_projects(
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProjectPage:
    """Projects, most recently active first."""
    return registry.projects(limit, offset)


@router.get("/{project_id}", response_model=ProjectDetail)
async def get_project(
    project_id: str,
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> ProjectDetail:
    workspace = _workspace(project_id, registry, workspace_root)
    files = workspace.list_files()
    return ProjectDetail(
        project=registry.project(project_id),
        executions=[e.to_summary() for e in reversed(registry.project_history(project_id))],
        total_files=len(files),
        total_bytes=sum(f.size_bytes for f in files),
    )


@router.patch("/{project_id}", response_model=ProjectSummary)
async def rename_project(
    project_id: str,
    body: RenameProject,
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
) -> ProjectSummary:
    if not is_valid_execution_id(project_id):
        raise ProjectNotFoundError(f"Project '{project_id}' was not found.")
    return registry.rename_project(project_id, body.name)


@router.get("/{project_id}/files", response_model=WorkspaceListing)
async def project_files(
    project_id: str,
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> WorkspaceListing:
    return listing(_workspace(project_id, registry, workspace_root))


@router.get("/{project_id}/files/content", response_model=FilePreview)
async def project_file_preview(
    project_id: str,
    path: Annotated[str, Query(min_length=1, max_length=255)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> FilePreview | JSONResponse:
    return preview(_workspace(project_id, registry, workspace_root), path)


@router.get("/{project_id}/files/download")
async def project_file_download(
    project_id: str,
    path: Annotated[str, Query(min_length=1, max_length=255)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> Response:
    return download(_workspace(project_id, registry, workspace_root), path)
