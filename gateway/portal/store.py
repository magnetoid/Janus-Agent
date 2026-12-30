"""Sessions and responses of portal mode, each belonging to one person.

A database of its own (``portal.db``), apart from ``state.db``: session search,
memory and the learning loop read that one and must never see these.

Every method that touches a record takes its owner, and the owner is part of
the SQL. A foreign id and an unknown id are the same thing here: no row.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from gateway.portal.passes import Owner

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, user_id TEXT NOT NULL,
    title TEXT NOT NULL, context TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_by_owner ON sessions (org_id, user_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
    role TEXT NOT NULL, content TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_by_session ON messages (session_id, id);
CREATE TABLE IF NOT EXISTS responses (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, user_id TEXT NOT NULL,
    context TEXT NOT NULL, body TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
    org_id TEXT NOT NULL, user_id TEXT NOT NULL, day TEXT NOT NULL, tokens INTEGER NOT NULL,
    PRIMARY KEY (org_id, user_id, day)
);
"""
_OWNED = "id = ? AND org_id = ? AND user_id = ?"
_SUMMARY = "id, title, created_at, updated_at, (SELECT COUNT(*) FROM messages m WHERE m.session_id = sessions.id) AS message_count"


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class PortalStore:
    def __init__(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA secure_delete = ON")
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _read(self, sql: str, *values: Any) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, values).fetchall()

    def _write(self, sql: str, *values: Any) -> int:
        with self._lock, self._db:
            return self._db.execute(sql, values).rowcount

    # -- sessions ---------------------------------------------------------

    def create_session(self, owner: Owner, title: str = "") -> dict[str, Any]:
        session_id, now = f"sess_{uuid.uuid4().hex}", time.time()
        self._write("INSERT INTO sessions VALUES (?, ?, ?, ?, '[]', ?, ?)",
                    session_id, owner.org_id, owner.user_id, title, now, now)
        return {"id": session_id, "title": title, "created_at": now, "updated_at": now, "message_count": 0}

    def get_session(self, owner: Owner, session_id: str) -> Optional[dict[str, Any]]:
        rows = self._read(f"SELECT {_SUMMARY} FROM sessions WHERE {_OWNED}",
                          session_id, owner.org_id, owner.user_id)
        return dict(rows[0]) if rows else None

    def list_sessions(self, owner: Owner, query: str = "", limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        """The owner's sessions, newest first; with ``query``, those that contain it."""
        pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = self._read(
            f"""SELECT {_SUMMARY} FROM sessions WHERE org_id = ? AND user_id = ?
                AND (? = '' OR title LIKE ? ESCAPE '\\' OR EXISTS (
                    SELECT 1 FROM messages m WHERE m.session_id = sessions.id AND m.content LIKE ? ESCAPE '\\'))
                ORDER BY updated_at DESC, id LIMIT ? OFFSET ?""",
            owner.org_id, owner.user_id, query, pattern, pattern, limit, offset)
        return [dict(row) for row in rows]

    def delete_session(self, owner: Owner, session_id: str) -> bool:
        return self._write(f"DELETE FROM sessions WHERE {_OWNED}", session_id, owner.org_id, owner.user_id) > 0

    def get_messages(self, owner: Owner, session_id: str) -> list[dict[str, Any]]:
        rows = self._read(
            f"""SELECT id, role, content, created_at FROM messages
                WHERE session_id = (SELECT id FROM sessions WHERE {_OWNED}) ORDER BY id""",
            session_id, owner.org_id, owner.user_id)
        return [dict(row) for row in rows]

    def get_context(self, owner: Owner, session_id: str) -> list[dict[str, Any]]:
        """What the model sees of the session so far, tool calls included."""
        rows = self._read(f"SELECT context FROM sessions WHERE {_OWNED}", session_id, owner.org_id, owner.user_id)
        return json.loads(rows[0]["context"]) if rows else []

    def add_turn(self, owner: Owner, session_id: str, context: list[dict[str, Any]],
                 user_text: str, assistant_text: str) -> None:
        """Save one finished turn. Does nothing if the session is gone by now."""
        now = time.time()
        with self._lock, self._db:
            changed = self._db.execute(
                f"UPDATE sessions SET context = ?, updated_at = ? WHERE {_OWNED}",
                (json.dumps(context), now, session_id, owner.org_id, owner.user_id)).rowcount
            if changed:
                self._db.executemany(
                    "INSERT INTO messages (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                    [(session_id, role, text, now) for role, text in
                     (("user", user_text), ("assistant", assistant_text)) if text])

    # -- tokens per day (UTC) ---------------------------------------------

    def add_tokens(self, owner: Owner, tokens: int) -> None:
        self._write("""INSERT INTO usage VALUES (?, ?, ?, ?)
                       ON CONFLICT DO UPDATE SET tokens = tokens + excluded.tokens""",
                    owner.org_id, owner.user_id, _today(), tokens)

    def tokens_today(self, owner: Owner) -> int:
        rows = self._read("SELECT tokens FROM usage WHERE org_id = ? AND user_id = ? AND day = ?",
                          owner.org_id, owner.user_id, _today())
        return rows[0]["tokens"] if rows else 0

    # -- responses --------------------------------------------------------

    def save_response(self, owner: Owner, response_id: str, context: list[dict[str, Any]], body: dict[str, Any]) -> None:
        self._write("INSERT INTO responses VALUES (?, ?, ?, ?, ?, ?)", response_id, owner.org_id,
                    owner.user_id, json.dumps(context), json.dumps(body), time.time())

    def get_response(self, owner: Owner, response_id: str) -> Optional[tuple[list[dict[str, Any]], dict[str, Any]]]:
        """The context after a response and the response itself."""
        rows = self._read(f"SELECT context, body FROM responses WHERE {_OWNED}",
                          response_id, owner.org_id, owner.user_id)
        return (json.loads(rows[0]["context"]), json.loads(rows[0]["body"])) if rows else None

    def delete_response(self, owner: Owner, response_id: str) -> bool:
        return self._write(f"DELETE FROM responses WHERE {_OWNED}", response_id, owner.org_id, owner.user_id) > 0
