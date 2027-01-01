"""Chat history, audit log and feedback in SQLite. Result rows are never stored."""

import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY, project TEXT NOT NULL, user TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id),
    role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_by_conversation ON messages(conversation_id);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, project TEXT NOT NULL, user TEXT NOT NULL,
    conversation_id TEXT NOT NULL, message_id TEXT NOT NULL,
    kind TEXT NOT NULL,          -- question or query
    database TEXT, text TEXT NOT NULL,
    executed TEXT,               -- the SQL that ran, after validation
    status TEXT NOT NULL,        -- started, ok, rejected or error
    row_count INTEGER, duration_ms INTEGER, error TEXT,
    shown TEXT                   -- the SQL that the user sees, without row filters and masks
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, project TEXT NOT NULL, user TEXT NOT NULL,
    password_tag TEXT NOT NULL, expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (
    message_id TEXT NOT NULL REFERENCES messages(id), user TEXT NOT NULL,
    rating TEXT NOT NULL, comment TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (message_id, user)
);
"""


def new_id() -> str:
    return uuid.uuid4().hex


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            columns = [row["name"] for row in self._db.execute("PRAGMA table_info(audit_log)")]
            if "shown" not in columns:  # a file from an earlier version
                self._db.execute("ALTER TABLE audit_log ADD COLUMN shown TEXT")

    def _write(self, sql: str, *values: Any) -> int | None:
        with self._lock, self._db:
            return self._db.execute(sql, values).lastrowid

    def _read(self, sql: str, *values: Any) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._db.execute(sql, values)]

    # Chat history

    def create_conversation(self, project: str, user: str) -> str:
        conversation_id = new_id()
        self._write(
            "INSERT INTO conversations VALUES (?, ?, ?, ?)", conversation_id, project, user, _now()
        )
        return conversation_id

    def owns_conversation(self, conversation_id: str, project: str, user: str) -> bool:
        return bool(
            self._read(
                "SELECT 1 FROM conversations WHERE id = ? AND project = ? AND user = ?",
                conversation_id, project, user,
            )
        )  # fmt: skip

    def add_message(self, message_id: str, conversation_id: str, role: str, content: str) -> None:
        self._write(
            "INSERT INTO messages VALUES (?, ?, ?, ?, ?)",
            message_id, conversation_id, role, content, _now(),
        )  # fmt: skip

    def messages(self, conversation_id: str) -> list[dict[str, Any]]:
        return self._read(
            "SELECT id, role, content, created_at FROM messages WHERE conversation_id = ?"
            " ORDER BY rowid",
            conversation_id,
        )

    def queries(self, conversation_id: str) -> list[dict[str, Any]]:
        """Successful queries, with the id of the answer that they belong to."""
        return self._read(
            "SELECT message_id, database, coalesce(shown, executed) AS query FROM audit_log"
            " WHERE conversation_id = ? AND kind = 'query' AND status = 'ok' ORDER BY id",
            conversation_id,
        )

    # Audit log. An entry is written before the work starts, so nothing runs unlogged.

    def audit_start(
        self, *, project: str, user: str, conversation_id: str, message_id: str,
        kind: str, text: str, database: str | None = None,
    ) -> int:  # fmt: skip
        return self._write(
            "INSERT INTO audit_log (created_at, project, user, conversation_id, message_id,"
            " kind, database, text, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'started')",
            _now(), project, user, conversation_id, message_id, kind, database, text,
        )  # fmt: skip

    def audit_finish(
        self, audit_id: int, status: str, *, executed: str | None = None,
        row_count: int | None = None, duration_ms: int | None = None, error: str | None = None,
        shown: str | None = None,
    ) -> None:  # fmt: skip
        self._write(
            "UPDATE audit_log SET status = ?, executed = ?, row_count = ?, duration_ms = ?,"
            " error = ?, shown = ? WHERE id = ?",
            status, executed, row_count, duration_ms, error, shown, audit_id,
        )  # fmt: skip

    def audit_entries(self, conversation_id: str) -> list[dict[str, Any]]:
        return self._read(
            "SELECT * FROM audit_log WHERE conversation_id = ? ORDER BY id", conversation_id
        )

    # Login sessions

    def create_session(
        self, token_hash: str, project: str, user: str, password_tag: str, expires_at: float
    ) -> None:
        self._write(
            "INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
            token_hash, project, user, password_tag, expires_at,
        )  # fmt: skip

    def session(self, token_hash: str, now: float) -> dict[str, Any] | None:
        found = self._read(
            "SELECT project, user, password_tag FROM sessions"
            " WHERE token_hash = ? AND expires_at > ?",
            token_hash, now,
        )  # fmt: skip
        return found[0] if found else None

    def delete_session(self, token_hash: str) -> None:
        self._write("DELETE FROM sessions WHERE token_hash = ?", token_hash)

    # Feedback

    def owns_answer(self, message_id: str, project: str, user: str) -> bool:
        return bool(
            self._read(
                "SELECT 1 FROM messages m JOIN conversations c ON c.id = m.conversation_id"
                " WHERE m.id = ? AND m.role = 'assistant' AND c.project = ? AND c.user = ?",
                message_id, project, user,
            )
        )  # fmt: skip

    def save_feedback(self, message_id: str, user: str, rating: str, comment: str) -> None:
        self._write(
            "INSERT OR REPLACE INTO feedback VALUES (?, ?, ?, ?, ?)",
            message_id, user, rating, comment, _now(),
        )  # fmt: skip

    def close(self) -> None:
        with self._lock:
            self._db.close()
