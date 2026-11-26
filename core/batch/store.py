"""SQLite storage for batch jobs (same database file as executions and chats).

The source text of each part is kept in its own table so listing jobs never
loads megabytes of input."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from .models import BatchJob, BatchNotFoundError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS batch_jobs (
    job_id      TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL,
    data        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_batch_jobs_created ON batch_jobs (created_at DESC);
CREATE TABLE IF NOT EXISTS batch_parts (
    job_id  TEXT NOT NULL,
    idx     INTEGER NOT NULL,
    text    TEXT NOT NULL,
    PRIMARY KEY (job_id, idx)
);
"""


class BatchStore:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(_SCHEMA)

    def create(self, job: BatchJob, parts: list[str]) -> None:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                self._conn.execute(
                    "INSERT INTO batch_jobs (job_id, created_at, data) VALUES (?, ?, ?)",
                    (job.job_id, job.created_at.isoformat(), job.model_dump_json()),
                )
                self._conn.executemany(
                    "INSERT INTO batch_parts (job_id, idx, text) VALUES (?, ?, ?)",
                    [(job.job_id, i, text) for i, text in enumerate(parts)],
                )
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def save(self, job: BatchJob) -> None:
        with self._lock:
            self._conn.execute("UPDATE batch_jobs SET data = ? WHERE job_id = ?", (job.model_dump_json(), job.job_id))

    def get(self, job_id: str) -> BatchJob:
        with self._lock:
            row = self._conn.execute("SELECT data FROM batch_jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise BatchNotFoundError(job_id)
        return BatchJob.model_validate_json(row[0])

    def part(self, job_id: str, index: int) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT text FROM batch_parts WHERE job_id = ? AND idx = ?", (job_id, index)
            ).fetchone()
        if row is None:
            raise BatchNotFoundError(job_id)
        return row[0]

    def source(self, job_id: str) -> str:
        with self._lock:
            rows = self._conn.execute(
                "SELECT text FROM batch_parts WHERE job_id = ? ORDER BY idx", (job_id,)
            ).fetchall()
        return "\n\n".join(r[0] for r in rows)

    def list(self, limit: int, offset: int) -> tuple[list[BatchJob], int]:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM batch_jobs").fetchone()[0]
            rows = self._conn.execute(
                "SELECT data FROM batch_jobs ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset)
            ).fetchall()
        return [BatchJob.model_validate_json(r[0]) for r in rows], total

    def all(self) -> list[BatchJob]:
        with self._lock:
            rows = self._conn.execute("SELECT data FROM batch_jobs").fetchall()
        return [BatchJob.model_validate_json(r[0]) for r in rows]

    def delete(self, job_id: str) -> bool:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                deleted = self._conn.execute("DELETE FROM batch_jobs WHERE job_id = ?", (job_id,)).rowcount
                self._conn.execute("DELETE FROM batch_parts WHERE job_id = ?", (job_id,))
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
        return bool(deleted)
