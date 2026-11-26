"""Runtime configuration for the UI. Reports *whether* things are set, never secret values."""

import os
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from core.agents import default_agents
from core.orchestrator.execution import MAX_CONCURRENCY_LIMIT
from core.orchestrator.executor import (
    MAX_TOOL_CALLS_LIMIT,
    default_execution_timeout,
    default_max_concurrency,
    default_max_tool_calls,
    default_task_timeout,
)
from core.tools import AGENT_TOOL_ALLOWLIST, AGENT_WRITE_SCOPE, MAX_FILE_BYTES, MAX_FILES, ToolRegistry

router = APIRouter(prefix="/api/v1/system", tags=["system"])

# (name, purpose, secret). Secrets are reported only as set / not set.
ENVIRONMENT = [
    ("ANTHROPIC_API_KEY", "Enables the anthropic provider.", True),
    ("ANTHROPIC_BASE_URL", "Override the Anthropic API URL.", False),
    ("ANTHROPIC_TIMEOUT_SECONDS", "Per-request timeout for Anthropic (default 180).", False),
    ("OPENAI_API_KEY", "Enables the openai provider.", True),
    ("OPENAI_BASE_URL", "Any Chat Completions compatible endpoint (default api.openai.com).", False),
    ("OLLAMA_BASE_URL", "Ollama server (default in Docker: the bundled http://ollama:11434).", False),
    ("ORCHESTRATOR_MAX_CONCURRENCY", "Default tasks run at once (1-10, default 3).", False),
    ("ORCHESTRATOR_TASK_TIMEOUT_SECONDS", "Time limit per task incl. tool calls (default 300).", False),
    ("ORCHESTRATOR_EXECUTION_TIMEOUT_SECONDS", "Time limit per async execution (default 1800).", False),
    ("ORCHESTRATOR_MAX_TOOL_CALLS", "Tool calls per task (1-25, default 10).", False),
    ("RUNNER_URL", "Sandbox test runner; enables run_tests (set by Docker Compose).", False),
    ("AOC_DATABASE_PATH", "SQLite execution history (default storage/aoc.db).", False),
    ("CORS_ORIGINS", "Browser origins allowed to call the API.", False),
]


class EnvVar(BaseModel):
    name: str
    purpose: str
    secret: bool
    is_set: bool


class ToolInfo(BaseModel):
    name: str
    description: str
    permission: str


class AgentInfo(BaseModel):
    agent_type: str
    role: str
    instructions: str
    tools: list[str]
    write_scope: str | None


class RunnerStatus(BaseModel):
    configured: bool
    reachable: bool | None
    limits: dict[str, Any] | None


class SystemSettings(BaseModel):
    version: str
    execution: dict[str, Any]
    workspace: dict[str, Any]
    persistence: dict[str, Any]
    runner: RunnerStatus
    tools: list[ToolInfo]
    agents: list[AgentInfo]
    environment: list[EnvVar]


async def _runner_status(url: str | None) -> RunnerStatus:
    if not url:
        return RunnerStatus(configured=False, reachable=None, limits=None)
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(f"{url.rstrip('/')}/health")
        body = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        body = None
    return RunnerStatus(
        configured=True,
        reachable=body is not None,
        limits=body.get("limits") if isinstance(body, dict) else None,
    )


def get_tool_registry(request: Request) -> ToolRegistry:
    return request.app.state.tool_registry


@router.get("/settings", response_model=SystemSettings)
async def system_settings(
    request: Request,
    tool_registry: Annotated[ToolRegistry, Depends(get_tool_registry)],
) -> SystemSettings:
    state = request.app.state
    store = getattr(state, "execution_store", None)
    stored = store.list(None, 1, 0)[1] if store is not None else None
    registered = set(tool_registry.names())
    return SystemSettings(
        version=request.app.version,
        execution={
            "default_max_concurrency": default_max_concurrency(),
            "max_concurrency_limit": MAX_CONCURRENCY_LIMIT,
            "task_timeout_seconds": default_task_timeout(),
            "execution_timeout_seconds": default_execution_timeout(),
            "max_tool_calls_per_task": default_max_tool_calls(),
            "max_tool_calls_limit": MAX_TOOL_CALLS_LIMIT,
            "max_planning_attempts": 2,
        },
        workspace={
            "layout": "workspace/<execution_id>/",
            "max_file_bytes": MAX_FILE_BYTES,
            "max_files_per_execution": MAX_FILES,
        },
        persistence={
            "backend": "sqlite" if store is not None else "memory",
            "location": "storage/aoc.db" if not os.getenv("AOC_DATABASE_PATH") else "AOC_DATABASE_PATH",
            "executions_stored": stored,
            "plan_drafts": "in memory (1 hour, single use)",
        },
        runner=await _runner_status(getattr(state, "runner_url", None)),
        tools=[
            ToolInfo(name=t.name, description=t.description, permission=t.permission)
            for t in (tool_registry.get(n) for n in tool_registry.names())
        ],
        agents=[
            AgentInfo(
                agent_type=agent_type,
                role=agent.role_name,
                instructions=agent.instructions,
                tools=sorted(AGENT_TOOL_ALLOWLIST.get(agent_type, frozenset()) & registered),
                write_scope=AGENT_WRITE_SCOPE.get(agent_type),
            )
            for agent_type, agent in default_agents().items()
        ],
        environment=[
            EnvVar(name=name, purpose=purpose, secret=secret, is_set=bool(os.getenv(name, "").strip()))
            for name, purpose, secret in ENVIRONMENT
        ],
    )
