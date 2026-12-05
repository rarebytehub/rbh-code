
from __future__ import annotations

import json
import os
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, ClassVar

from rbhcode.config import Config
from rbhcode.history import FileHistory
from rbhcode.models.base import ToolSpec
from rbhcode.tools.processes import ProcessManager

IGNORED_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".tox", "dist", "build", ".next", "target", ".idea", ".gradle", ".cache",
}


class Permission(str, Enum):
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"
    NETWORK = "network"


class ToolError(Exception):
    pass


@dataclass
class ToolResult:
    output: str
    is_error: bool = False
    images: list[dict[str, Any]] = field(default_factory=list)


TODO_STATUSES = ("pending", "in_progress", "completed")


@dataclass(frozen=True)
class Question:

    question: str
    reason: str = ""
    options: tuple[str, ...] = ()


@dataclass
class TodoItem:
    content: str
    status: str = "pending"


@dataclass
class ToolContext:
    workspace: Path
    config: Config
    history: FileHistory
    read_state: dict[Path, int] = field(default_factory=dict)
    cancel: threading.Event | None = None
    todos: list[TodoItem] = field(default_factory=list)
    processes: ProcessManager = field(default_factory=ProcessManager)
    ask: Callable[[Question], str | None] | None = None
    questions_asked: int = 0
    # Outside-workspace access in ask mode. The callback returns once, always or None (denied).
    outside_approve: Callable[[Path, bool], str | None] | None = None
    outside_granted: set[Path] = field(default_factory=set)
    outside_once: set[Path] = field(default_factory=set)
    outside_denied: set[Path] = field(default_factory=set)
    vision: Callable[[], bool | None] | None = None
    images_viewed: int = 0
    _views_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _outside_ok(self, resolved: Path) -> bool:
        return any(resolved == g or resolved.is_relative_to(g) for g in self.outside_granted | self.outside_once)

    # Enforces the outside_access setting: 'allow', 'ask' (prompt the user once or always), or deny by default.
    def _check_outside(self, raw: str, resolved: Path, for_write: bool, prompt: bool) -> None:
        mode = self.config.outside_access
        if mode == "allow":
            return
        if mode == "ask":
            if self._outside_ok(resolved):
                return
            if prompt and self.outside_approve is not None and resolved not in self.outside_denied:
                choice = self.outside_approve(resolved, for_write)
                if choice == "always":
                    self.outside_granted.add(resolved if resolved.is_dir() else resolved.parent)
                    return
                if choice == "once":
                    self.outside_once.add(resolved)
                    return
                self.outside_denied.add(resolved)
            raise ToolError(
                f"Access to '{raw}' (outside the workspace {self.workspace}) was not approved. Do not ask again: "
                "use a path inside the workspace, or tell the user what you need and why."
            )
        raise ToolError(
            f"Access denied: '{raw}' is outside the workspace ({self.workspace}). File tools cannot reach outside "
            "it. The user can allow this with /outside ask or /outside allow."
        )

    # Every file tool must use this. It resolves symlinks first, so a link cannot be used to escape the workspace.
    # Writing inside .git is always refused.
    def resolve_path(self, path: str, *, for_write: bool = False, prompt: bool = True) -> Path:
        if not path or not str(path).strip():
            raise ToolError("A path is required")
        p = Path(os.path.expanduser(str(path)))
        if not p.is_absolute():
            p = self.workspace / p
        resolved = p.resolve()
        inside = resolved.is_relative_to(self.workspace)
        parts = (resolved.relative_to(self.workspace) if inside else resolved).parts
        if for_write and any(part.lower() == ".git" for part in parts):
            raise ToolError("Writing inside the .git directory is not allowed")
        if not inside:
            self._check_outside(str(path), resolved, for_write, prompt)
        return resolved

    def rel(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.workspace)) or "."
        except ValueError:
            return str(path)

    def rel_display(self, path: str) -> str:
        if not path:
            return path
        p = Path(os.path.expanduser(path))
        if not p.is_absolute():
            return os.path.normpath(path).replace(os.sep, "/") if not path.startswith("./") else path[2:]
        try:
            return p.relative_to(self.workspace).as_posix() or "."
        except ValueError:
            return path

    def mark_read(self, path: Path) -> None:
        self.read_state[path] = path.stat().st_mtime_ns

    # Stops the agent from overwriting a file it never read, or one that changed on disk after it was read (for example, the user edited it).
    def require_fresh(self, path: Path) -> None:
        if path not in self.read_state:
            raise ToolError(f"You must read {self.rel(path)} with read_file before modifying it.")
        if path.stat().st_mtime_ns != self.read_state[path]:
            raise ToolError(f"{self.rel(path)} changed since it was last read. Read it again before modifying it.")


class Tool(ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    parameters: ClassVar[dict[str, Any]]
    permission: ClassVar[Permission] = Permission.READ
    parallel_safe: ClassVar[bool] = True

    display_root: Path | None = None

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.parameters)

    def show_path(self, path: str) -> str:
        if not path or self.display_root is None or not os.path.isabs(os.path.expanduser(path)):
            return path
        try:
            return Path(os.path.expanduser(path)).relative_to(self.display_root).as_posix() or "."
        except ValueError:
            return path

    def summarize(self, args: dict[str, Any]) -> str:
        for key in self.parameters.get("required", []):
            if isinstance(args.get(key), str):
                value = self.show_path(args[key]) if key in ("path", "file_path") else args[key]
                return value.splitlines()[0][:200] if value else ""
        return ""

    def preview(self, ctx: ToolContext, args: dict[str, Any]) -> str | None:
        return None

    def command(self, ctx: ToolContext, args: dict[str, Any]) -> str | None:
        return None

    def approval_scope(self, args: dict[str, Any]) -> str | None:
        return None

    def touched_paths(self, ctx: ToolContext, args: dict[str, Any]) -> list[Path]:
        return []

    def network_host(self, args: dict[str, Any]) -> str | None:
        return None

    @abstractmethod
    def run(self, ctx: ToolContext, args: dict[str, Any]) -> "str | ToolResult":
        pass


_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


def _coerce(expected: str, value: Any) -> tuple[bool, Any]:
    if isinstance(value, str):
        v = value.strip()
        try:
            if expected == "integer":
                return True, int(v)
            if expected == "number":
                return True, float(v)
        except ValueError:
            return False, None
        if expected == "boolean" and v.lower() in ("true", "false"):
            return True, v.lower() == "true"
        if expected in ("array", "object") and v[:1] in "[{":
            try:
                parsed = json.loads(v)
            except json.JSONDecodeError:
                return False, None
            if isinstance(parsed, _TYPES[expected]):
                return True, parsed
    return False, None


def validate_args(schema: dict[str, Any], args: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    props: dict[str, Any] = schema.get("properties", {})
    for req in schema.get("required", []):
        if args.get(req) is None:
            return {}, f"Missing required argument '{req}'"
    clean: dict[str, Any] = {}
    for key, value in args.items():
        if key not in props or value is None:
            continue
        expected = props[key].get("type")
        types = _TYPES.get(expected)
        ok = types is None or (
            isinstance(value, types) and not (expected in ("integer", "number") and isinstance(value, bool))
        )
        if not ok:
            ok, value = _coerce(expected, value)
            if not ok:
                return {}, f"Argument '{key}' must be of type {expected}"
        clean[key] = value
    return clean, None


# Keeps 40 percent from the start and 60 percent from the end, because errors and results are usually at the end of the output.
def truncate(text: str, limit: int) -> str:
    if not limit or limit <= 0 or len(text) <= limit:
        return text
    head = limit * 2 // 5
    tail = limit - head
    omitted = len(text) - head - tail
    return f"{text[:head]}\n\n... [{omitted} characters truncated] ...\n\n{text[-tail:]}"


class OutsideAccessTool(Tool):
    name = "outside_access"
    description = "Access a path outside the workspace"
    parameters: ClassVar[dict[str, Any]] = {"type": "object", "properties": {}, "required": []}

    def __init__(self, write: bool):
        self.permission = Permission.WRITE if write else Permission.READ

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        return ""
