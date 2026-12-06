
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from rbhcode.config import data_dir

SCHEMA_VERSION = 1
BUSY_TIMEOUT_MS = 10_000

_COLUMNS = ("role", "content", "tool_calls", "tool_call_id", "name", "is_error",
            "reasoning", "reasoning_source", "images")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    workspace TEXT NOT NULL,
    id        TEXT NOT NULL,
    title     TEXT NOT NULL DEFAULT '',
    model     TEXT NOT NULL DEFAULT '',
    created   REAL NOT NULL,
    updated   REAL NOT NULL,
    PRIMARY KEY (workspace, id)
);
CREATE INDEX IF NOT EXISTS sessions_recent ON sessions (workspace, updated DESC);

CREATE TABLE IF NOT EXISTS messages (
    workspace        TEXT    NOT NULL,
    session_id       TEXT    NOT NULL,
    seq              INTEGER NOT NULL,
    role             TEXT    NOT NULL,
    content          TEXT    NOT NULL DEFAULT '',
    tool_calls       TEXT    NOT NULL DEFAULT '[]',
    tool_call_id     TEXT,
    name             TEXT,
    is_error         INTEGER NOT NULL DEFAULT 0,
    reasoning        TEXT    NOT NULL DEFAULT '[]',
    reasoning_source TEXT,
    images           TEXT    NOT NULL DEFAULT '[]',
    extra            TEXT    NOT NULL DEFAULT '{}',
    digest           TEXT    NOT NULL,
    PRIMARY KEY (workspace, session_id, seq),
    FOREIGN KEY (workspace, session_id) REFERENCES sessions (workspace, id) ON DELETE CASCADE
);
"""

_ready: set[str] = set()
_ready_lock = threading.Lock()


class ChatDBError(OSError):
    pass


def db_path() -> Path:
    return data_dir() / "chats.db"


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL: a crash can lose the last commit but never corrupt the file.
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _create_private_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not path.exists():
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
        except FileExistsError:
            pass


def _ready_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def _db_ready_on_disk(path: Path) -> bool:
    try:
        return path.stat().st_size > 0
    except OSError:
        return False


def _ensure_ready(path: Path) -> None:
    key = _ready_key(path)
    with _ready_lock:
        if key in _ready and _db_ready_on_disk(path):
            return
        _ready.discard(key)
        try:
            _create_private_file(path)
            conn = _open(path)
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version > SCHEMA_VERSION:
                    raise ChatDBError(f"{path} was created by a newer RBH Code (schema {version}); "
                                      "please upgrade.")
                if version < SCHEMA_VERSION:
                    conn.executescript(_SCHEMA)
                    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            finally:
                conn.close()
        except sqlite3.Error as e:
            raise ChatDBError(f"Cannot open the chat database {path}: {e}") from e
        _ready.add(key)


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    path = db_path()
    _ensure_ready(path)
    try:
        conn = _open(path)
    except sqlite3.Error as e:
        raise ChatDBError(f"Cannot open the chat database {path}: {e}") from e
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _digest(msg: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(msg, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _row_values(workspace: str, sid: str, seq: int, msg: dict[str, Any]) -> tuple:
    extra = {k: v for k, v in msg.items() if k not in _COLUMNS}
    dumps = lambda v: json.dumps(v, ensure_ascii=False, default=str)  # noqa: E731
    return (
        workspace, sid, seq,
        str(msg.get("role", "")), str(msg.get("content") or ""),
        dumps(msg.get("tool_calls") or []), msg.get("tool_call_id"), msg.get("name"),
        1 if msg.get("is_error") else 0,
        dumps(msg.get("reasoning") or []), msg.get("reasoning_source"),
        dumps(msg.get("images") or []), dumps(extra), _digest(msg),
    )


def _row_message(r: sqlite3.Row) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "role": r["role"], "content": r["content"], "tool_calls": json.loads(r["tool_calls"]),
        "tool_call_id": r["tool_call_id"], "name": r["name"], "is_error": bool(r["is_error"]),
        "reasoning": json.loads(r["reasoning"]), "reasoning_source": r["reasoning_source"],
        "images": json.loads(r["images"]),
    }
    msg.update(json.loads(r["extra"]))
    return msg


_INSERT_MESSAGE = ("INSERT INTO messages (workspace, session_id, seq, role, content, tool_calls, tool_call_id, "
                   "name, is_error, reasoning, reasoning_source, images, extra, digest) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)")


def _store(conn: sqlite3.Connection, workspace: str, sid: str, *, title: str, model: str,
           updated: float, messages: list[dict[str, Any]]) -> None:
    conn.execute(
        "INSERT INTO sessions (workspace, id, title, model, created, updated) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT (workspace, id) DO UPDATE SET title = excluded.title, model = excluded.model, "
        "updated = excluded.updated",
        (workspace, sid, title, model, updated, updated))
    stored = [r[0] for r in conn.execute(
        "SELECT digest FROM messages WHERE workspace = ? AND session_id = ? ORDER BY seq", (workspace, sid))]
    new = [_digest(m) for m in messages]
    keep = 0
    while keep < len(stored) and keep < len(new) and stored[keep] == new[keep]:
        keep += 1
    if keep < len(stored):
        conn.execute("DELETE FROM messages WHERE workspace = ? AND session_id = ? AND seq >= ?",
                     (workspace, sid, keep))
    for seq in range(keep, len(messages)):
        conn.execute(_INSERT_MESSAGE, _row_values(workspace, sid, seq, messages[seq]))


def save_session(workspace: str, sid: str, *, title: str, model: str, messages: list[dict[str, Any]]) -> None:
    try:
        with connect() as conn, transaction(conn):
            _store(conn, workspace, sid, title=title, model=model, updated=time.time(), messages=messages)
    except sqlite3.Error as e:
        raise ChatDBError(f"Could not save the chat: {e}") from e


def load_session(workspace: str, sid: str) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    try:
        with connect() as conn:
            head = conn.execute("SELECT title, model, updated FROM sessions WHERE workspace = ? AND id = ?",
                                (workspace, sid)).fetchone()
            if head is None:
                return None
            rows = conn.execute("SELECT * FROM messages WHERE workspace = ? AND session_id = ? ORDER BY seq",
                                (workspace, sid)).fetchall()
            return dict(head), [_row_message(r) for r in rows]
    except (sqlite3.Error, OSError, ValueError):
        return None


def list_infos(workspace: str, limit: int) -> list[dict[str, Any]]:
    try:
        with connect() as conn:
            rows = conn.execute(
                "SELECT s.id, s.title, s.updated, s.model, "
                "  CASE WHEN s.title = '' THEN (SELECT m.content FROM messages m WHERE m.workspace = s.workspace "
                "    AND m.session_id = s.id AND m.role = 'user' ORDER BY m.seq LIMIT 1) END AS first_user "
                "FROM sessions s WHERE s.workspace = ? AND EXISTS ("
                "  SELECT 1 FROM messages m WHERE m.workspace = s.workspace AND m.session_id = s.id) "
                "ORDER BY s.updated DESC LIMIT ?", (workspace, limit)).fetchall()
            return [dict(r) for r in rows]
    except (sqlite3.Error, OSError):
        return []


def list_all_infos(limit: int) -> list[dict[str, Any]]:
    try:
        with connect() as conn:
            rows = conn.execute(
                "SELECT s.workspace, s.id, s.title, s.updated, s.model, "
                "  CASE WHEN s.title = '' THEN (SELECT m.content FROM messages m WHERE m.workspace = s.workspace "
                "    AND m.session_id = s.id AND m.role = 'user' ORDER BY m.seq LIMIT 1) END AS first_user "
                "FROM sessions s WHERE EXISTS ("
                "  SELECT 1 FROM messages m WHERE m.workspace = s.workspace AND m.session_id = s.id) "
                "ORDER BY s.updated DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]
    except (sqlite3.Error, OSError):
        return []


def session_exists(workspace: str, sid: str) -> bool:
    try:
        with connect() as conn:
            return conn.execute("SELECT 1 FROM sessions WHERE workspace = ? AND id = ?",
                                (workspace, sid)).fetchone() is not None
    except (sqlite3.Error, OSError):
        return False


def latest_session_ids(workspace: str) -> list[str]:
    try:
        with connect() as conn:
            return [r[0] for r in conn.execute(
                "SELECT id FROM sessions WHERE workspace = ? ORDER BY updated DESC", (workspace,))]
    except (sqlite3.Error, OSError):
        return []


def rename_session(workspace: str, sid: str, title: str) -> bool:
    try:
        with connect() as conn:
            cur = conn.execute("UPDATE sessions SET title = ? WHERE workspace = ? AND id = ?",
                               (title, workspace, sid))
            return cur.rowcount > 0
    except sqlite3.Error as e:
        raise ChatDBError(f"Could not rename the chat: {e}") from e


def delete_session(workspace: str, sid: str) -> bool:
    try:
        with connect() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE workspace = ? AND id = ?", (workspace, sid))
            return cur.rowcount > 0
    except sqlite3.Error as e:
        raise ChatDBError(f"Could not delete the chat: {e}") from e


_HAS_MESSAGES = ("EXISTS (SELECT 1 FROM messages m WHERE m.workspace = s.workspace AND m.session_id = s.id)")


def count_all_sessions() -> int:
    try:
        with connect() as conn:
            return conn.execute(f"SELECT COUNT(*) FROM sessions s WHERE {_HAS_MESSAGES}").fetchone()[0]
    except (sqlite3.Error, OSError):
        return 0


def delete_all_sessions() -> int:
    try:
        with connect() as conn, transaction(conn):
            count = conn.execute(f"SELECT COUNT(*) FROM sessions s WHERE {_HAS_MESSAGES}").fetchone()[0]
            conn.execute("DELETE FROM sessions")
            return count
    except sqlite3.Error as e:
        raise ChatDBError(f"Could not delete the chats: {e}") from e


_FILE_REF = re.compile(r'^<file path="([^"]+)">$', re.M)


def attachment_refs(workspace: str | None = None, sid: str | None = None) -> tuple[set[str], set[str]] | None:
    images: set[str] = set()
    paths: set[str] = set()
    sql, args = "SELECT images, content FROM messages", ()
    if sid is not None:
        sql, args = sql + " WHERE workspace = ? AND session_id = ?", (workspace, sid)
    try:
        with connect() as conn:
            for raw, content in conn.execute(sql, args):
                if raw and raw != "[]":
                    for ref in json.loads(raw):
                        images.add(Path(str(ref.get("path", ""))).name)
                if content and "<file path=" in content:
                    paths.update(_FILE_REF.findall(content))
    except (sqlite3.Error, OSError, ValueError, AttributeError, TypeError):
        return None
    return images, paths

