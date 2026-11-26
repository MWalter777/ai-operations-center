"""SQLite persistence for executions (stdlib ``sqlite3``, no extra dependency).

One row per execution: a few indexed columns for listing plus the full
execution JSON. Writes are small and synchronous; a lock serializes them.
"""

import builtins
import logging
import os
import sqlite3
import threading
from pathlib import Path

from .execution import ACTIVE_STATUSES, Execution, ExecutionStatus

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS executions (
    execution_id TEXT PRIMARY KEY,
    status       TEXT NOT NULL,
    objective    TEXT NOT NULL,
    provider     TEXT NOT NULL,
    model        TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    finished_at  TEXT,
    data         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_executions_created ON executions (created_at DESC);
CREATE INDEX IF NOT EXISTS ix_executions_status ON executions (status);
CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    name       TEXT NOT NULL
);
"""


def default_database_path() -> Path:
    """``AOC_DATABASE_PATH`` or ``<repo>/storage/aoc.db`` (``/app/storage`` in the container)."""
    configured = os.getenv("AOC_DATABASE_PATH", "").strip()
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[2] / "storage" / "aoc.db"


class ExecutionStore:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # Default rollback journal (not WAL): works on Docker bind mounts too.
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        """Databases created before projects: add and backfill ``project_id``."""
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(executions)")}
        if "project_id" not in columns:
            self._conn.execute("ALTER TABLE executions ADD COLUMN project_id TEXT")
        self._conn.execute("UPDATE executions SET project_id = execution_id WHERE project_id IS NULL")
        self._conn.execute("CREATE INDEX IF NOT EXISTS ix_executions_project ON executions (project_id, created_at)")

    def save(self, execution: Execution) -> None:
        row = (
            execution.execution_id,
            execution.project_id,
            execution.status.value,
            execution.objective,
            execution.provider,
            execution.model,
            execution.created_at.isoformat(),
            execution.finished_at.isoformat() if execution.finished_at else None,
            execution.model_dump_json(),
        )
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT OR REPLACE INTO executions (execution_id, project_id, status, objective,"
                    " provider, model, created_at, finished_at, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
        except sqlite3.Error:
            # Persistence must never crash a running execution; the in-memory
            # state stays authoritative and the next save retries.
            logger.exception("Could not persist execution %s", execution.execution_id)

    def load(self, execution_id: str) -> Execution | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
        return Execution.model_validate_json(row[0]) if row else None

    def list(
        self, statuses: list[ExecutionStatus] | None, limit: int, offset: int
    ) -> tuple[list[Execution], int]:
        where, params = "", []
        if statuses:
            where = f"WHERE status IN ({', '.join('?' for _ in statuses)})"
            params = [s.value for s in statuses]
        with self._lock:
            total = self._conn.execute(f"SELECT COUNT(*) FROM executions {where}", params).fetchone()[0]
            rows = self._conn.execute(
                f"SELECT data FROM executions {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return [Execution.model_validate_json(r[0]) for r in rows], total

    def active(self) -> builtins.list[Execution]:
        statuses = [s.value for s in ACTIVE_STATUSES]
        with self._lock:
            rows = self._conn.execute(
                f"SELECT data FROM executions WHERE status IN ({', '.join('?' for _ in statuses)})", statuses
            ).fetchall()
        return [Execution.model_validate_json(r[0]) for r in rows]

    def by_project(self, project_id: str) -> builtins.list[Execution]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM executions WHERE project_id = ? ORDER BY created_at", (project_id,)
            ).fetchall()
        return [Execution.model_validate_json(r[0]) for r in rows]

    def project_ids(self, limit: int, offset: int) -> tuple[builtins.list[str], int]:
        """Project ids, most recently active first."""
        with self._lock:
            total = self._conn.execute("SELECT COUNT(DISTINCT project_id) FROM executions").fetchone()[0]
            rows = self._conn.execute(
                "SELECT project_id FROM executions GROUP BY project_id ORDER BY MAX(created_at) DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [r[0] for r in rows], total

    def project_names(self, ids: builtins.list[str]) -> dict[str, str]:
        if not ids:
            return {}
        with self._lock:
            rows = self._conn.execute(
                f"SELECT project_id, name FROM projects WHERE project_id IN ({', '.join('?' for _ in ids)})", ids
            ).fetchall()
        return dict(rows)

    def set_project_name(self, project_id: str, name: str) -> None:
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO projects (project_id, name) VALUES (?, ?)", (project_id, name))

    def delete_execution(self, execution_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM executions WHERE execution_id = ?", (execution_id,))

    def delete_project(self, project_id: str) -> None:
        """Every execution of the project and its name."""
        with self._lock:
            self._conn.execute("DELETE FROM executions WHERE project_id = ?", (project_id,))
            self._conn.execute("DELETE FROM projects WHERE project_id = ?", (project_id,))

    def close(self) -> None:
        with self._lock:
            self._conn.close()
