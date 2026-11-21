"""Provider-agnostic request/response contract for the Model Gateway."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Role(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class ResponseFormat(StrEnum):
    TEXT = "text"
    JSON = "json"  # ask for a single JSON object; callers must still parse/validate it


class Message(BaseModel):
    role: Role
    content: str = Field(min_length=1)


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, description="Registered provider name, e.g. 'mock'.")
    model: str = Field(min_length=1, description="Provider-specific model identifier.")
    messages: list[Message] = Field(min_length=1)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int = Field(default=1024, gt=0, le=200_000, description="Maximum output tokens.")
    response_format: ResponseFormat = ResponseFormat.TEXT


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
    usage: Usage = Field(default_factory=Usage)
    finish_reason: str | None = None
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Provider-specific extras (request ids, latency, raw stop reason, ...).",
    )
