"""Provider-agnostic request/response contract for the Model Gateway."""

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator


class Role(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"  # carries tool results back to the model


class ResponseFormat(StrEnum):
    TEXT = "text"
    JSON = "json"  # ask for a single JSON object; callers must still parse/validate it


class ToolDefinition(BaseModel):
    """A tool the model may *request*. The application decides whether it runs."""

    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    description: str = Field(min_length=1)
    input_schema: dict[str, Any] = Field(description="JSON Schema of the tool's arguments.")


class ToolCall(BaseModel):
    """A tool invocation requested by the model (never executed by the gateway)."""

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    tool_call_id: str = Field(min_length=1)
    content: str
    is_error: bool = False


class Message(BaseModel):
    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)  # assistant only
    tool_results: list[ToolResult] = Field(default_factory=list)  # tool role only
    # Opaque provider-native content of an assistant turn (e.g. Anthropic content
    # blocks incl. thinking signatures) so the same provider can replay it verbatim.
    # Private: never accepted from or returned through the API.
    _provider_content: list[dict[str, Any]] | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _check_shape(self) -> "Message":
        if self.role == Role.TOOL:
            if not self.tool_results or self.tool_calls:
                raise ValueError("tool messages carry tool_results only")
            return self
        if self.tool_results:
            raise ValueError("tool_results are only allowed on tool messages")
        if self.tool_calls and self.role != Role.ASSISTANT:
            raise ValueError("tool_calls are only allowed on assistant messages")
        if not self.tool_calls and not self.content:
            raise ValueError("content must not be empty")
        return self

    @property
    def uses_tools(self) -> bool:
        return bool(self.tool_calls or self.tool_results)


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, description="Registered provider name, e.g. 'mock'.")
    model: str = Field(min_length=1, description="Provider-specific model identifier.")
    messages: list[Message] = Field(min_length=1)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int = Field(default=1024, gt=0, le=200_000, description="Maximum output tokens.")
    response_format: ResponseFormat = ResponseFormat.TEXT
    tools: list[ToolDefinition] = Field(
        default_factory=list,
        description="Tools the model may request. Requires a provider with tool support.",
    )

    @property
    def uses_tools(self) -> bool:
        return bool(self.tools) or any(m.uses_tools for m in self.messages)


class Usage(BaseModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class GenerateResponse(BaseModel):
    provider: str
    model: str
    content: str
    tool_calls: list[ToolCall] = Field(
        default_factory=list, description="Tool calls the model requested; nothing was executed."
    )
    usage: Usage = Field(default_factory=Usage)
    finish_reason: str | None = None
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Provider-specific extras (request ids, latency, raw stop reason, ...).",
    )
    _provider_content: list[dict[str, Any]] | None = PrivateAttr(default=None)

    def assistant_message(self) -> Message:
        """This turn as an assistant Message, carrying provider-native content for replay."""
        message = Message(role=Role.ASSISTANT, content=self.content, tool_calls=self.tool_calls)
        message._provider_content = self._provider_content
        return message


class StreamEvent(BaseModel):
    """One item of a streamed generation: text deltas, then exactly one ``done``
    carrying the complete response (content = all deltas joined, usage, finish)."""

    type: Literal["delta", "done"]
    text: str = ""
    response: GenerateResponse | None = None
