
from __future__ import annotations

import dataclasses
import os
import re
import secrets
from dataclasses import asdict, dataclass
from pathlib import Path

from rbhcode import chatdb
from rbhcode.attachments import attached_file_names, prune_unreferenced, release_attachments, visible_prompt
from rbhcode.models.base import Message, ToolCall

TITLE_MAX = 80


_MESSAGE_FIELDS = {f.name for f in dataclasses.fields(Message)}
_TOOLCALL_FIELDS = {f.name for f in dataclasses.fields(ToolCall)}


def _decode(data: dict) -> Message:
    calls = [ToolCall(**{k: v for k, v in tc.items() if k in _TOOLCALL_FIELDS}) for tc in data.get("tool_calls") or []]
    fields = {k: v for k, v in data.items() if k in _MESSAGE_FIELDS and k != "tool_calls"}
    return Message(**fields, tool_calls=calls)


def _dump(message: Message) -> dict:
    data = asdict(message)
    for tc in data.get("tool_calls") or []:
        for key in ("extra_content", "preview", "approval"):
            if tc.get(key) is None:
                tc.pop(key, None)
        if not tc.get("denied"):
            tc.pop("denied", None)
    if not data.get("notices"):
        data.pop("notices", None)
    for key in ("context_tokens", "context_source"):
        if data.get(key) is None:
            data.pop(key, None)
    return data


def attach_notices(messages: list[Message], notices: list[dict]) -> None:
    for n in notices:
        entry = {"level": n.get("level", "info"), "message": str(n.get("message", ""))}
        at = int(n.get("at", len(messages)))
        if 0 <= at < len(messages):
            messages[at].notices.append({**entry, "pos": "before"})
        elif messages:
            messages[-1].notices.append({**entry, "pos": "after"})


def stamp_turn(messages: list[Message], seconds: float, stopped: bool = False) -> bool:
    last_user = max((i for i, m in enumerate(messages) if m.role == "user"), default=None)
    if last_user is None:
        return False
    target = next((m for m in reversed(messages[last_user + 1:]) if m.role == "assistant"), messages[last_user])
    target.task_seconds = round(max(0.0, seconds), 1)
    target.task_stopped = bool(stopped)
    return True


def make_title(text: str, limit: int = TITLE_MAX) -> str:
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    line = re.sub(r"\s+", " ", line)
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def _first_user_text(raw_messages: list[dict]) -> str:
    for m in raw_messages:
        if m.get("role") == "user" and m.get("content"):
            return visible_prompt(str(m["content"]))
    return ""


KEY_SEP = "\x1f"


def folder_state(workspace: str) -> str:
    try:
        return "ok" if os.path.isdir(workspace) else "missing"
    except OSError:
        return "missing"


def folder_label(workspace: str) -> str:
    return Path(workspace).name or workspace


def foreign_chat_note(origin: str, here: str) -> str:
    if folder_state(origin) == "missing":
        where = (f"This conversation was started in {origin}, but that folder no longer exists "
                 "(it was deleted, moved or renamed).")
    else:
        where = f"This conversation was started in another project ({origin})."
    return (f"[Note: {where} You are working in {here} now: file paths and project details "
            "mentioned earlier may not exist here, so check before relying on them.]")


@dataclass(frozen=True)
class SessionInfo:

    id: str
    title: str
    updated: float
    model: str
    workspace: str = ""
    folder: str = ""
    workspace_name: str = ""

    @property
    def key(self) -> str:
        return f"{self.workspace}{KEY_SEP}{self.id}"


def split_key(key: str) -> tuple[str, str]:
    workspace, _, sid = key.rpartition(KEY_SEP)
    return workspace, sid


class SessionStore:
    def __init__(self, workspace: Path, session_id: str | None = None):
        self.workspace = workspace
        self._ws = str(workspace)
        self.id = session_id or self._fresh_id()
        self.title = ""

    def _fresh_id(self) -> str:
        while True:
            candidate = secrets.token_hex(4)
            if not chatdb.session_exists(self._ws, candidate):
                return candidate

    @property
    def saved(self) -> bool:
        return chatdb.session_exists(self._ws, self.id)

    def new(self) -> None:
        self._ws = str(self.workspace)
        self.id = self._fresh_id()
        self.title = ""

    @property
    def foreign(self) -> bool:
        return self._ws != str(self.workspace)

    @property
    def chat_workspace(self) -> str:
        return self._ws

    def set_title(self, title: str) -> None:
        self.title = make_title(title)

    def ensure_title(self, text: str) -> None:
        if not self.title and text.strip():
            self.set_title(text)

    def save(self, messages: list[Message], model: str) -> None:
        if not messages:
            return
        if not self.title:
            first = next((m for m in messages if m.role == "user"), None)
            if first is not None:
                label = visible_prompt(first.content)
                if not label.strip() and first.images:
                    label = f"Image: {first.images[0].get('name') or 'attachment'}"
                elif not label.strip() and (names := attached_file_names(first.content)):
                    label = f"File: {names[0]}"
                self.title = make_title(label)
        chatdb.save_session(self._ws, self.id, title=self.title, model=model,
                            messages=[_dump(m) for m in messages])


    def list(self, limit: int = 200) -> list[SessionInfo]:
        return list_sessions(self.workspace, limit)

    def open(self, session_id: str, workspace: str | None = None) -> list[Message] | None:
        ws = workspace or str(self.workspace)
        loaded = _load(ws, session_id)
        if loaded is None:
            return None
        head, messages = loaded
        self._ws = ws
        self.id = session_id
        self.title = head.get("title") or make_title(_first_user_text([asdict(m) for m in messages]))
        return messages

    def is_current(self, session_id: str, workspace: str | None = None) -> bool:
        return session_id == self.id and (workspace or self._ws) == self._ws

    def rename(self, session_id: str, title: str, workspace: str | None = None) -> bool:
        title = make_title(title)
        if not title:
            return False
        ws = workspace or self._ws
        current = self.is_current(session_id, ws)
        if current:
            self.title = title
        if chatdb.rename_session(ws, session_id, title):
            return True
        return current

    def delete(self, session_id: str, workspace: str | None = None) -> bool:
        return delete_chat_in(workspace or self._ws, session_id)

    def delete_all(self) -> int:
        refs = chatdb.attachment_refs()
        count = chatdb.delete_all_sessions()
        self.new()
        try:
            release_attachments(refs)
            prune_unreferenced()
        except OSError:
            pass
        return count

    @classmethod
    def latest(cls, workspace: Path) -> tuple["SessionStore", list[Message]] | None:
        for sid in chatdb.latest_session_ids(str(workspace)):
            store = cls(workspace, sid)
            messages = store.open(sid)
            if messages:
                return store, messages
        return None


def _load(workspace: str, session_id: str) -> tuple[dict, list[Message]] | None:
    loaded = chatdb.load_session(workspace, session_id)
    if loaded is None:
        return None
    head, raw = loaded
    try:
        return head, [_decode(dict(m)) for m in raw]
    except (KeyError, TypeError, ValueError):
        return None


def count_all_sessions() -> int:
    return chatdb.count_all_sessions()


def list_sessions(workspace: Path, limit: int = 200) -> list[SessionInfo]:
    return [
        SessionInfo(
            id=r["id"],
            title=r["title"] or make_title(visible_prompt(r["first_user"] or "")) or "Untitled chat",
            updated=float(r["updated"]),
            model=str(r["model"] or ""),
        )
        for r in chatdb.list_infos(str(workspace), limit)
    ]


def list_all_sessions(limit: int = 500) -> list[SessionInfo]:
    states: dict[str, str] = {}
    out = []
    for r in chatdb.list_all_infos(limit):
        ws = str(r["workspace"] or "")
        if ws not in states:
            states[ws] = folder_state(ws)
        out.append(SessionInfo(
            id=r["id"],
            title=r["title"] or make_title(visible_prompt(r["first_user"] or "")) or "Untitled chat",
            updated=float(r["updated"]),
            model=str(r["model"] or ""),
            workspace=ws,
            folder=states[ws],
            workspace_name=folder_label(ws),
        ))
    return out


def chat_exists(workspace: str, session_id: str) -> bool:
    return chatdb.session_exists(workspace, session_id)


def rename_chat_in(workspace: str, session_id: str, title: str) -> bool:
    title = make_title(title)
    return bool(title) and chatdb.rename_session(workspace, session_id, title)


def delete_chat_in(workspace: str, session_id: str) -> bool:
    refs = chatdb.attachment_refs(workspace, session_id)
    if not chatdb.delete_session(workspace, session_id):
        return False
    try:
        release_attachments(refs)
        prune_unreferenced()
    except OSError:
        pass
    return True
