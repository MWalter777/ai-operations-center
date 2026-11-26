import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from core.batch import BatchConflictError, BatchManager, BatchNotFoundError, BatchStore
from core.chat import ChatService, ChatStore, ConversationBusyError, ConversationNotFoundError, MessageTooLongError
from core.model_gateway import ModelGateway, ModelGatewayError
from core.model_gateway.providers import build_default_registry
from core.orchestrator import (
    ExecutionManager,
    ExecutionRegistry,
    ExecutionStore,
    OrchestratorError,
    PlanDraftStore,
    default_database_path,
    mark_interrupted,
)
from core.tools import default_tool_registry, default_workspace_root
from routers import batch, chat, models, orchestrator, projects, system

logger = logging.getLogger("aoc")

VERSION = "1.0.0"


def _recover_interrupted(store: ExecutionStore) -> int:
    """Executions that were active when the previous API process stopped can
    never resume: record them as interrupted instead of leaving them 'running'."""
    stale = store.active()
    for execution in stale:
        store.save(mark_interrupted(execution))
    return len(stale)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    # Graceful shutdown (including uvicorn --reload): stop running executions
    # and record them as interrupted.
    await app.state.execution_manager.shutdown()
    await app.state.batch_manager.shutdown()


app = FastAPI(
    title="AI Operations Center",
    description="Autonomous AI agent orchestration platform",
    version=VERSION,
    lifespan=lifespan,
)

app.state.model_gateway = ModelGateway(build_default_registry())
# Execution history: SQLite (AOC_DATABASE_PATH, default storage/aoc.db) behind
# an in-memory cache of live executions.
app.state.execution_store = ExecutionStore(default_database_path())
recovered = _recover_interrupted(app.state.execution_store)
if recovered:
    logger.warning("Marked %d execution(s) from a previous API process as interrupted", recovered)
app.state.execution_registry = ExecutionRegistry(store=app.state.execution_store)
app.state.execution_manager = ExecutionManager(app.state.execution_registry)
app.state.plan_drafts = PlanDraftStore()
# Chat conversations live in the same SQLite file.
app.state.chat_store = ChatStore(default_database_path())
app.state.chat_service = ChatService()
# Batch jobs (long texts processed in parts) also live in the same SQLite file.
app.state.batch_manager = BatchManager(BatchStore(default_database_path()))
stale_batches = app.state.batch_manager.recover_interrupted()
if stale_batches:
    logger.warning("Marked %d batch job(s) from a previous API process as interrupted", stale_batches)
# Agent file operations are confined to <workspace_root>/<execution_id>/.
app.state.workspace_root = default_workspace_root()
# run_tests is registered only when the sandbox runner is configured.
app.state.runner_url = os.getenv("RUNNER_URL", "").strip() or None
app.state.tool_registry = default_tool_registry(app.state.runner_url)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        o.strip()
        for o in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
        if o.strip()
    ],
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)
app.add_exception_handler(ModelGatewayError, models.model_gateway_error_handler)
app.add_exception_handler(OrchestratorError, orchestrator.orchestrator_error_handler)
app.add_exception_handler(ConversationNotFoundError, chat.chat_error_handler)
app.add_exception_handler(ConversationBusyError, chat.chat_error_handler)
app.add_exception_handler(MessageTooLongError, chat.chat_error_handler)
app.add_exception_handler(BatchNotFoundError, batch.batch_error_handler)
app.add_exception_handler(BatchConflictError, batch.batch_error_handler)
app.include_router(models.router)
app.include_router(orchestrator.router)
app.include_router(projects.router)
app.include_router(chat.router)
app.include_router(batch.router)
app.include_router(system.router)


@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
        "service": "ai-operations-center",
        "version": VERSION,
    }
