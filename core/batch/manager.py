"""Runs batch jobs in the background: one part at a time, through the Model Gateway."""

from __future__ import annotations

import asyncio
import logging
import time

from core.model_gateway import (
    GenerateRequest,
    Message,
    ModelGateway,
    ModelGatewayError,
    Role,
    Usage,
)

from .models import (
    ACTIVE_BATCH_STATUSES,
    RESUMABLE_BATCH_STATUSES,
    BatchChunk,
    BatchConflictError,
    BatchError,
    BatchJob,
    BatchStatus,
    CreateBatch,
    utc_now,
)
from .store import BatchStore
from .text import (
    CHARS_PER_TOKEN,
    CONTINUITY_CHARS,
    PROMPT_OVERHEAD_TOKENS,
    SUMMARY_OUTPUT_TOKENS,
    SYSTEM_PROMPT,
    combine_prompt,
    output_tokens_for,
    part_prompt,
    plan_chunk_chars,
    split_text,
)

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2  # per part: one retry on a provider error
# Jobs run one at a time: a local model serves one long generation well, not several.
MAX_RUNNING_JOBS = 1


def _add(a: Usage, b: Usage | None) -> Usage:
    if b is None:
        return a
    return Usage(input_tokens=a.input_tokens + b.input_tokens, output_tokens=a.output_tokens + b.output_tokens)


def _title(body: CreateBatch) -> str:
    if body.title:
        return body.title
    first = " ".join(body.text.split()[:8])
    label = {"summarize": "Summary", "translate": f"Translation ({body.language})",
             "rewrite": "Rewrite", "custom": "Custom"}[body.task]
    return f"{label}: {first[:80]}"


class BatchManager:
    def __init__(self, store: BatchStore) -> None:
        self.store = store
        self._tasks: dict[str, asyncio.Task] = {}
        self._jobs: dict[str, BatchJob] = {}  # live state of running jobs
        self._slots = asyncio.Semaphore(MAX_RUNNING_JOBS)

    # ------------------------------------------------------------------ queries
    def get(self, job_id: str) -> BatchJob:
        return self._jobs.get(job_id) or self.store.get(job_id)

    def list(self, limit: int, offset: int) -> tuple[list[BatchJob], int]:
        jobs, total = self.store.list(limit, offset)
        return [self._jobs.get(j.job_id, j) for j in jobs], total

    def is_active(self, job_id: str) -> bool:
        return job_id in self._tasks

    # ------------------------------------------------------------------ commands
    async def create(self, body: CreateBatch, gateway: ModelGateway) -> BatchJob:
        gateway.registry.get(body.provider)  # unknown provider -> gateway error (404) before storing anything
        window = await gateway.context_window(body.provider, body.model)
        chunk_chars = plan_chunk_chars(body.task, window)
        parts = split_text(body.text, chunk_chars)
        job = BatchJob(
            title=_title(body),
            provider=body.provider,
            model=body.model,
            task=body.task,
            instruction=body.instruction,
            language=body.language,
            input_chars=len(body.text),
            chunk_chars=chunk_chars,
            chunks=[BatchChunk(index=i, chars=len(p)) for i, p in enumerate(parts)],
            combine_status="pending" if body.task == "summarize" and len(parts) > 1 else "not_needed",
        )
        self.store.create(job, parts)
        self._start(job, gateway)
        return job

    def resume(self, job_id: str, gateway: ModelGateway) -> BatchJob:
        """Continue a stopped/failed job: completed parts are kept, the rest run again."""
        job = self.get(job_id)
        if self.is_active(job_id) or job.status not in RESUMABLE_BATCH_STATUSES:
            raise BatchConflictError("batch_not_resumable", f"A {job.status.value} job can't be resumed.")
        for chunk in job.chunks:
            if chunk.status != "completed":
                chunk.status, chunk.error, chunk.attempts = "pending", None, 0
        if job.combine_status in ("failed", "running"):
            job.combine_status = "pending"
        job.status, job.error, job.finished_at, job.result = BatchStatus.PENDING, None, None, None
        self.store.save(job)
        self._start(job, gateway)
        return job

    def cancel(self, job_id: str) -> BatchJob:
        job = self.get(job_id)
        task = self._tasks.get(job_id)
        if task is None or job.status not in ACTIVE_BATCH_STATUSES:
            raise BatchConflictError("batch_not_active", f"The job is {job.status.value}, not running.")
        task.cancel()
        return job

    def delete(self, job_id: str) -> None:
        self.get(job_id)  # 404 if unknown
        if self.is_active(job_id):
            raise BatchConflictError("batch_active", "Stop the job before deleting it.")
        self.store.delete(job_id)

    def delete_all(self) -> tuple[int, int]:
        deleted = skipped = 0
        for job in self.store.all():
            if self.is_active(job.job_id):
                skipped += 1
            elif self.store.delete(job.job_id):
                deleted += 1
        return deleted, skipped

    async def shutdown(self) -> None:
        """Stop running jobs; they're recorded as interrupted and can be resumed."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def recover_interrupted(self) -> int:
        """Jobs left active by a previous API process can't continue by themselves."""
        stale = [j for j in self.store.all() if j.status in ACTIVE_BATCH_STATUSES]
        for job in stale:
            self._mark_stopped(job, BatchStatus.INTERRUPTED)
        return len(stale)

    async def wait(self, job_id: str) -> None:
        """Tests: wait until a job's background task has finished."""
        task = self._tasks.get(job_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    # ------------------------------------------------------------------ running
    def _start(self, job: BatchJob, gateway: ModelGateway) -> None:
        self._jobs[job.job_id] = job
        task = asyncio.create_task(self._run(job, gateway), name=f"batch-{job.job_id}")
        self._tasks[job.job_id] = task
        task.add_done_callback(lambda _t, jid=job.job_id: self._finished(jid))

    def _finished(self, job_id: str) -> None:
        self._tasks.pop(job_id, None)
        self._jobs.pop(job_id, None)

    def _mark_stopped(self, job: BatchJob, status: BatchStatus) -> None:
        for chunk in job.chunks:
            if chunk.status == "running":
                chunk.status = "pending"
        if job.combine_status == "running":
            job.combine_status = "pending"
        job.status, job.finished_at = status, utc_now()
        self.store.save(job)

    async def _run(self, job: BatchJob, gateway: ModelGateway) -> None:
        try:
            async with self._slots:
                job.status, job.started_at = BatchStatus.RUNNING, job.started_at or utc_now()
                self.store.save(job)
                window = await gateway.context_window(job.provider, job.model)
                await self._run_parts(job, gateway, window)
                await self._finish(job, gateway, window)
        except asyncio.CancelledError:
            self._mark_stopped(job, BatchStatus.CANCELLED)
            raise
        except Exception as exc:  # never leave a job "running" after an unexpected error
            logger.exception("Batch job %s failed", job.job_id)
            job.status, job.finished_at = BatchStatus.FAILED, utc_now()
            job.error = BatchError(code="internal_error", message=f"Unexpected error: {type(exc).__name__}.")
            self.store.save(job)

    async def _call(self, gateway: ModelGateway, job: BatchJob, prompt: str, max_tokens: int):
        request = GenerateRequest(
            provider=job.provider,
            model=job.model,
            messages=[Message(role=Role.SYSTEM, content=SYSTEM_PROMPT), Message(role=Role.USER, content=prompt)],
            temperature=0.3,
            max_tokens=max_tokens,
        )
        return await gateway.generate(request)

    async def _run_parts(self, job: BatchJob, gateway: ModelGateway, window: int | None) -> None:
        max_tokens = output_tokens_for(job.task, job.chunk_chars, window)
        total = len(job.chunks)
        for chunk in job.chunks:
            if chunk.status == "completed":
                continue
            previous = job.chunks[chunk.index - 1] if chunk.index else None
            tail = None
            if job.task != "summarize" and previous is not None and previous.output:
                tail = previous.output[-CONTINUITY_CHARS:]
            prompt = part_prompt(job.task, job.instruction, job.language, chunk.index, total,
                                 self.store.part(job.job_id, chunk.index), tail)
            chunk.status, chunk.error = "running", None
            self.store.save(job)
            started = time.perf_counter()
            while True:
                chunk.attempts += 1
                try:
                    response = await self._call(gateway, job, prompt, max_tokens)
                except ModelGatewayError as exc:
                    if chunk.attempts < MAX_ATTEMPTS:
                        await asyncio.sleep(1)
                        continue
                    chunk.status = "failed"
                    chunk.error = BatchError(code=exc.code, message=exc.message)
                    break
                chunk.status, chunk.output, chunk.usage = "completed", response.content.strip(), response.usage
                job.usage = _add(job.usage, response.usage)
                break
            chunk.duration_ms = round((time.perf_counter() - started) * 1000, 1)
            self.store.save(job)

    async def _finish(self, job: BatchJob, gateway: ModelGateway, window: int | None) -> None:
        outputs = [c.output for c in job.chunks if c.status == "completed" and c.output]
        failed = [c for c in job.chunks if c.status == "failed"]
        if not outputs:
            job.status = BatchStatus.FAILED
            first = failed[0].error if failed and failed[0].error else None
            job.error = first or BatchError(code="no_output", message="No part produced output.")
        else:
            if job.combine_status != "not_needed" and not failed:
                job.result = await self._combine(job, gateway, window, outputs)
            else:
                job.result = self._join(job)
            job.status = BatchStatus.COMPLETED_WITH_ERRORS if failed or job.combine_status == "failed" else BatchStatus.COMPLETED
        job.finished_at = utc_now()
        self.store.save(job)

    def _join(self, job: BatchJob) -> str:
        pieces = []
        for chunk in job.chunks:
            if chunk.status == "completed" and chunk.output:
                pieces.append(chunk.output)
            elif chunk.status == "failed":
                pieces.append(f"[Part {chunk.index + 1} failed: {chunk.error.message if chunk.error else 'error'}]")
        return "\n\n".join(pieces)

    async def _combine(self, job: BatchJob, gateway: ModelGateway, window: int | None, summaries: list[str]) -> str:
        """Merge the parts' summaries; when they don't fit one call, merge in rounds."""
        job.combine_status = "running"
        self.store.save(job)
        budget = max(2_000, int(((window or 32_000) - PROMPT_OVERHEAD_TOKENS - SUMMARY_OUTPUT_TOKENS) * CHARS_PER_TOKEN))
        try:
            level = summaries
            while True:
                groups, current, size = [], [], 0
                for s in level:
                    # At least two per group, so every round reduces the count.
                    if len(current) >= 2 and size + len(s) > budget:
                        groups.append(current)
                        current, size = [], 0
                    current.append(s)
                    size += len(s)
                groups.append(current)
                merged = []
                for group in groups:
                    response = await self._call(gateway, job, combine_prompt(group), SUMMARY_OUTPUT_TOKENS * 2)
                    job.usage = _add(job.usage, response.usage)
                    merged.append(response.content.strip())
                if len(merged) == 1:
                    break
                level = merged
            job.combine_status = "completed"
            return "\n\n".join(merged)
        except ModelGatewayError as exc:
            job.combine_status = "failed"
            job.error = BatchError(code=exc.code, message=f"Merging the summaries failed: {exc.message}")
            return self._join(job)
