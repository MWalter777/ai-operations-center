"""SQLite storage for conversations (same database file as executions)."""

import builtins
import logging
import sqlite3
import threading
from pathlib import Path

from .service import Conversation

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    updated_at      TEXT NOT NULL,
    data            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conversations_updated ON conversations (updated_at DESC);
"""


class ChatStore:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(_SCHEMA)

    def save(self, conversation: Conversation) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO conversations (conversation_id, updated_at, data) VALUES (?, ?, ?)",
                (conversation.conversation_id, conversation.updated_at.isoformat(), conversation.model_dump_json()),
            )

    def load(self, conversation_id: str) -> Conversation | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM conversations WHERE conversation_id = ?", (conversation_id,)
            ).fetchone()
        return Conversation.model_validate_json(row[0]) if row else None

    def list(self, limit: int, offset: int) -> tuple[builtins.list[Conversation], int]:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            rows = self._conn.execute(
                "SELECT data FROM conversations ORDER BY updated_at DESC LIMIT ? OFFSET ?", (limit, offset)
            ).fetchall()
        return [Conversation.model_validate_json(r[0]) for r in rows], total

    def delete(self, conversation_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM conversations WHERE conversation_id = ?", (conversation_id,))
        return cursor.rowcount > 0

    def delete_all(self, keep: "set[str] | frozenset[str]" = frozenset()) -> int:
        """Delete every conversation except those in ``keep``. Returns how many."""
        with self._lock:
            ids = [r[0] for r in self._conn.execute("SELECT conversation_id FROM conversations")]
            doomed = [i for i in ids if i not in keep]
            self._conn.executemany("DELETE FROM conversations WHERE conversation_id = ?", [(i,) for i in doomed])
        return len(doomed)

    def detach_project(self, project_id: str) -> int:
        """Clear ``project_id`` on conversations attached to a deleted project."""
        with self._lock:
            rows = self._conn.execute("SELECT data FROM conversations").fetchall()
        changed = 0
        for (data,) in rows:
            conversation = Conversation.model_validate_json(data)
            if conversation.project_id == project_id:
                conversation.project_id = None
                self.save(conversation)  # updated_at unchanged: list order stays
                changed += 1
        return changed

    def close(self) -> None:
        with self._lock:
            self._conn.close()
