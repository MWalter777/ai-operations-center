"""Chat endpoints. Text only: the chat model has no tools and cannot act."""

import json
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from core.chat import (
    ChatService,
    ChatStore,
    Conversation,
    ConversationBusyError,
    ConversationNotFoundError,
    ConversationPage,
)
from core.chat.service import INSTRUCTIONS_MAX, MESSAGE_MAX_CHARS, MessageTooLongError
from core.model_gateway import ModelGateway, ModelGatewayError
from core.orchestrator import ExecutionRegistry, ProjectNotFoundError, build_project_context
from core.orchestrator.execution import PROJECT_ID_PATTERN
from core.tools import Workspace
from routers.models import get_model_gateway
from routers.orchestrator import get_execution_registry, get_workspace_root

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


def get_chat_store(request: Request) -> ChatStore:
    return request.app.state.chat_store


def get_chat_service(request: Request) -> ChatService:
    return request.app.state.chat_service


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}})


class CreateConversation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    project_id: str | None = Field(default=None, pattern=PROJECT_ID_PATTERN)
    title: str = Field(default="", max_length=120)
    instructions: str = Field(default="", max_length=INSTRUCTIONS_MAX)


class UpdateConversation(BaseModel):
    """Only the fields sent are changed; ``project_id: null`` detaches the project."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=1, max_length=120)
    provider: str | None = Field(default=None, min_length=1)
    model: str | None = Field(default=None, min_length=1)
    project_id: str | None = Field(default=None, pattern=PROJECT_ID_PATTERN)
    instructions: str | None = Field(default=None, max_length=INSTRUCTIONS_MAX)  # "" clears them


class SendMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=MESSAGE_MAX_CHARS)


def _load(store: ChatStore, conversation_id: str) -> Conversation:
    conversation = store.load(conversation_id)
    if conversation is None:
        raise ConversationNotFoundError(conversation_id)
    return conversation


def _check_project(project_id: str | None, registry: ExecutionRegistry) -> None:
    if project_id is not None:
        registry.project(project_id)  # ProjectNotFoundError -> 404


async def chat_error_handler(_: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, ConversationNotFoundError):
        return _error(status.HTTP_404_NOT_FOUND, exc.code, exc.message)
    if isinstance(exc, ConversationBusyError):
        return _error(status.HTTP_409_CONFLICT, exc.code, exc.message)
    if isinstance(exc, MessageTooLongError):
        return _error(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, exc.code, exc.message)
    raise exc


@router.get("/conversations", response_model=ConversationPage)
async def list_conversations(
    store: Annotated[ChatStore, Depends(get_chat_store)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ConversationPage:
    items, total = store.list(limit, offset)
    return ConversationPage(items=[c.to_summary() for c in items], total=total, limit=limit, offset=offset)


@router.post("/conversations", response_model=Conversation, status_code=status.HTTP_201_CREATED)
async def create_conversation(
    body: CreateConversation,
    store: Annotated[ChatStore, Depends(get_chat_store)],
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
) -> Conversation:
    gateway.registry.get(body.provider)  # unknown provider: 404
    _check_project(body.project_id, registry)
    conversation = Conversation(provider=body.provider, model=body.model, project_id=body.project_id,
                                title=body.title, instructions=body.instructions)
    store.save(conversation)
    return conversation


@router.get("/conversations/{conversation_id}", response_model=Conversation)
async def get_conversation(conversation_id: str, store: Annotated[ChatStore, Depends(get_chat_store)]) -> Conversation:
    return _load(store, conversation_id)


@router.patch("/conversations/{conversation_id}", response_model=Conversation)
async def update_conversation(
    conversation_id: str,
    body: UpdateConversation,
    store: Annotated[ChatStore, Depends(get_chat_store)],
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
) -> Conversation:
    conversation = _load(store, conversation_id)
    sent = body.model_fields_set
    if body.provider is not None:
        gateway.registry.get(body.provider)
        conversation.provider = body.provider
    if body.model is not None:
        conversation.model = body.model
    if body.title is not None:
        conversation.title = body.title
    if body.instructions is not None:
        conversation.instructions = body.instructions
    if "project_id" in sent:
        _check_project(body.project_id, registry)
        conversation.project_id = body.project_id
    store.save(conversation)
    return conversation


class DeleteConversationsResult(BaseModel):
    deleted: int
    skipped_busy: int = Field(description="Conversations left alone because a reply was in progress.")


@router.delete("/conversations", response_model=DeleteConversationsResult)
async def delete_all_conversations(
    store: Annotated[ChatStore, Depends(get_chat_store)],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> DeleteConversationsResult:
    """Delete every conversation, except ones waiting for a reply."""
    busy = set(service._busy)
    return DeleteConversationsResult(deleted=store.delete_all(keep=busy), skipped_busy=len(busy))


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: str,
    store: Annotated[ChatStore, Depends(get_chat_store)],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> Response:
    """409 ``conversation_busy`` while a reply is in progress (it would be saved again)."""
    if conversation_id in service._busy:
        raise ConversationBusyError()
    if not store.delete(conversation_id):
        raise ConversationNotFoundError(conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/conversations/{conversation_id}/messages", response_model=Conversation)
async def send_message(
    conversation_id: str,
    body: SendMessage,
    store: Annotated[ChatStore, Depends(get_chat_store)],
    service: Annotated[ChatService, Depends(get_chat_service)],
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> Conversation:
    """Send a message and wait for the reply. On a model error nothing is stored,
    so the message can simply be sent again."""
    conversation = _load(store, conversation_id)
    context = _project_context(conversation, registry, workspace_root)
    window = await gateway.context_window(conversation.provider, conversation.model)
    conversation = await service.reply(conversation, body.content, gateway, project_context=context,
                                       context_window=window)
    store.save(conversation)
    return conversation


def _project_context(conversation: Conversation, registry: ExecutionRegistry, workspace_root: Path) -> str | None:
    if not conversation.project_id:
        return None
    try:
        history = registry.project_history(conversation.project_id)
    except ProjectNotFoundError:
        return None
    return build_project_context(history, Workspace(workspace_root, conversation.project_id)) if history else None


def _sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


@router.post("/conversations/{conversation_id}/messages/stream")
async def stream_message(
    conversation_id: str,
    body: SendMessage,
    store: Annotated[ChatStore, Depends(get_chat_store)],
    service: Annotated[ChatService, Depends(get_chat_service)],
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
    registry: Annotated[ExecutionRegistry, Depends(get_execution_registry)],
    workspace_root: Annotated[Path, Depends(get_workspace_root)],
) -> StreamingResponse:
    """Send a message and stream the reply as server-sent events:

    - ``delta`` ``{"text"}``: the next piece of the answer;
    - ``done``: the saved conversation (same shape as the non-streaming endpoint);
    - ``error`` ``{"error": {code, message, provider}}``: the model call failed and
      nothing was stored.

    Unknown or busy conversations fail with a normal 404 / 409 before the stream
    starts. Closing the connection stops generation; text received so far is saved
    as a reply marked ``stopped``.
    """
    conversation = _load(store, conversation_id)
    context = _project_context(conversation, registry, workspace_root)
    window = await gateway.context_window(conversation.provider, conversation.model)
    events = service.begin_stream(conversation, body.content, gateway, store.save, project_context=context,
                                  context_window=window)

    async def body_iter():
        try:
            async for event in events:
                if event["type"] == "delta":
                    yield _sse("delta", json.dumps({"text": event["text"]}))
                else:
                    yield _sse("done", event["conversation"].model_dump_json())
        except ModelGatewayError as exc:
            error = {"code": exc.code, "message": exc.message, "provider": exc.provider}
            yield _sse("error", json.dumps({"error": error}))
        except ConversationBusyError as exc:  # another request claimed it a moment earlier
            yield _sse("error", json.dumps({"error": {"code": exc.code, "message": exc.message}}))
        finally:
            await events.aclose()

    return StreamingResponse(
        body_iter(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
