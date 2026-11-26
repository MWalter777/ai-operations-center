"""Batch jobs: a long text processed part by part through the Model Gateway."""

import uuid
from datetime import datetime, timezone
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.model_gateway import Usage

TEXT_MAX_CHARS = 2_000_000
INSTRUCTION_MAX = 4_000

BatchTask = Literal["summarize", "translate", "rewrite", "custom"]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class BatchStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    COMPLETED_WITH_ERRORS = "completed_with_errors"  # some parts failed; the rest is in the result
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"  # the API stopped while it ran


ACTIVE_BATCH_STATUSES = frozenset({BatchStatus.PENDING, BatchStatus.RUNNING})
RESUMABLE_BATCH_STATUSES = frozenset(
    {BatchStatus.CANCELLED, BatchStatus.INTERRUPTED, BatchStatus.FAILED, BatchStatus.COMPLETED_WITH_ERRORS}
)


class BatchError(BaseModel):
    code: str
    message: str


class BatchChunk(BaseModel):
    index: int  # 0-based
    chars: int
    status: Literal["pending", "running", "completed", "failed"] = "pending"
    output: str | None = None
    error: BatchError | None = None
    usage: Usage | None = None
    duration_ms: float | None = None
    attempts: int = 0


class CreateBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(default="", max_length=120)
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    task: BatchTask
    instruction: str = Field(default="", max_length=INSTRUCTION_MAX)
    language: str = Field(default="", max_length=60)
    text: str = Field(min_length=1, max_length=TEXT_MAX_CHARS)

    @model_validator(mode="after")
    def _task_fields(self) -> "CreateBatch":
        if self.task == "translate" and not self.language:
            raise ValueError("translate needs a target language")
        if self.task == "custom" and not self.instruction:
            raise ValueError("custom needs an instruction")
        if not self.text.strip():
            raise ValueError("text is empty")
        return self


class BatchJob(BaseModel):
    job_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    title: str
    provider: str
    model: str
    task: BatchTask
    instruction: str = ""
    language: str = ""
    status: BatchStatus = BatchStatus.PENDING
    created_at: datetime = Field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    input_chars: int
    chunk_chars: int = Field(description="Target size of each part, from the model's context window.")
    chunks: list[BatchChunk]
    # summarize: the parts' summaries merged into one ("combining" while it runs).
    combine_status: Literal["not_needed", "pending", "running", "completed", "failed"] = "not_needed"
    result: str | None = None
    error: BatchError | None = None
    usage: Usage = Field(default_factory=Usage)

    @property
    def done_chunks(self) -> int:
        return sum(c.status == "completed" for c in self.chunks)

    def progress(self) -> float:
        steps = len(self.chunks) + (1 if self.combine_status != "not_needed" else 0)
        done = self.done_chunks + (1 if self.combine_status == "completed" else 0)
        return round(done / steps, 4) if steps else 0.0

    def to_summary(self) -> "BatchSummary":
        return BatchSummary(
            job_id=self.job_id,
            title=self.title,
            provider=self.provider,
            model=self.model,
            task=self.task,
            status=self.status,
            created_at=self.created_at,
            finished_at=self.finished_at,
            input_chars=self.input_chars,
            parts=len(self.chunks),
            parts_done=self.done_chunks,
            parts_failed=sum(c.status == "failed" for c in self.chunks),
            progress=self.progress(),
            result_chars=len(self.result) if self.result else 0,
            error=self.error,
        )


class BatchSummary(BaseModel):
    job_id: str
    title: str
    provider: str
    model: str
    task: BatchTask
    status: BatchStatus
    created_at: datetime
    finished_at: datetime | None
    input_chars: int
    parts: int
    parts_done: int
    parts_failed: int
    progress: float
    result_chars: int
    error: BatchError | None


class BatchPage(BaseModel):
    items: list[BatchSummary]
    total: int
    limit: int
    offset: int


class BatchNotFoundError(Exception):
    code = "batch_not_found"

    def __init__(self, job_id: str) -> None:
        self.message = f"Batch job '{job_id}' was not found."
        super().__init__(self.message)


class BatchConflictError(Exception):
    """Running jobs can't be deleted; only stopped/failed ones can be resumed."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)
