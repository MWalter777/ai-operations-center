"""Tool abstraction: typed input, permission scope, normalized result.

Tools are plain application code. They never see environment variables,
provider credentials or the model gateway, and they are independent of any
LLM provider: a provider only *requests* a call; ``ToolRegistry`` decides
whether it runs.
"""

from abc import ABC, abstractmethod
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from core.model_gateway import ToolDefinition


class ToolError(Exception):
    """A tool refused or failed to perform its operation. The message is shown
    to the model, so it must never contain host paths or secrets."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ToolInput(BaseModel):
    """Base class for tool argument models: unknown arguments are rejected."""

    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class ToolContext:
    """What a tool may know about the call. Deliberately minimal: no env, no
    credentials, no gateway. ``workspace`` is the execution's sandbox."""

    execution_id: str
    task_id: str
    agent_type: str
    workspace: Any  # core.tools.workspace.Workspace (Any avoids an import cycle)
    # write_file scope: None = may not write, "" = anywhere in the workspace,
    # "tests/" = only under that prefix.
    write_scope: str | None = None


class Tool(ABC):
    """Subclasses set ``name``, ``description``, ``permission`` and ``input_model``."""

    name: ClassVar[str]
    description: ClassVar[str]
    permission: ClassVar[str]  # scope, e.g. "workspace:write"
    input_model: ClassVar[type[ToolInput]]

    def definition(self) -> ToolDefinition:
        schema = self.input_model.model_json_schema()
        schema.pop("title", None)
        return ToolDefinition(name=self.name, description=self.description, input_schema=schema)

    def redact(self, arguments: ToolInput) -> dict[str, Any]:
        """Arguments as recorded in execution history. Override to hide bulky or
        sensitive values."""
        return arguments.model_dump()

    def record_result(self, result: dict[str, Any]) -> dict[str, Any]:
        """The result as stored in execution history (the model always gets the
        full result). Override to drop bulky values such as file contents."""
        return result

    @abstractmethod
    def run(self, arguments: ToolInput, context: ToolContext) -> dict[str, Any] | Awaitable[dict[str, Any]]:
        """Perform the operation and return safe result metadata, or raise ToolError.
        May be ``async`` (e.g. tools that call the sandbox runner)."""


class ToolCallError(BaseModel):
    code: str
    message: str


class ToolInvocation(BaseModel):
    """Audit record of one tool call requested by a model."""

    id: str = Field(description="Tool call id issued by the model/provider.")
    tool: str
    permission: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict, description="Redacted arguments.")
    status: Literal["succeeded", "failed", "rejected"]
    result: dict[str, Any] | None = Field(default=None, description="Safe result metadata.")
    error: ToolCallError | None = None
    started_at: datetime
    finished_at: datetime
    duration_ms: float

    @property
    def succeeded(self) -> bool:
        return self.status == "succeeded"
