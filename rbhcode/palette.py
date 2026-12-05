
from __future__ import annotations

import locale
import os
import sys
from dataclasses import dataclass


class C:

    BG = "#0A0E14"
    SURFACE = "#0E131B"
    PANEL = "#121823"
    RAISED = "#1A2230"
    BORDER = "#1E2127"
    BORDER_STRONG = "#2C3035"

    TEXT = "#D8DEE9"
    MUTED = "#A0ABBD"
    DIM = "#8793A6"

    PRIMARY = "#1E9BFF"
    SECONDARY = "#8CC4FF"
    ACCENT = "#6CC8FF"
    DEEP = "#2B6FE0"
    WORDMARK = "#C3CDDD"
    SUCCESS = "#5EB0FF"
    WARNING = "#F5A524"
    ERROR = "#E74C3C"
    AUTO = "#F59BC4"


MODE_STYLES = {
    "plan": C.ACCENT,
    "ask": C.SECONDARY,
    "edit": C.PRIMARY,
    "auto": C.AUTO,
}
MODE_HELP = {
    "plan": "read-only: investigate and propose a plan",
    "ask": "asks before edits and commands",
    "edit": "edits automatically, asks before commands (default)",
    "auto": "runs everything, never asks",
}

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
LOGO = "◆"
PROMPT = "❯"
SEP = "·"
IMAGE_GLYPH = "▣"
FILE_GLYPH = "▤"
REMOVE_GLYPH = "✕"


@dataclass(frozen=True)
class IconSet:

    ok: str
    error: str
    denied: str
    thought: str


PRIMARY_ICONS = IconSet(ok="●", error="◆", denied="◌", thought="◐")
FALLBACK_ICONS = IconSet(ok="+", error="!", denied="-", thought="~")
_active: IconSet | None = None


def terminal_shows(marks: IconSet) -> bool:
    if os.environ.get("TERM") == "linux":
        return False
    stream = sys.__stdout__
    encoding = getattr(stream, "encoding", None) or locale.getpreferredencoding(False) or "ascii"
    try:
        "".join((marks.ok, marks.error, marks.denied, marks.thought)).encode(encoding)
    except (UnicodeError, LookupError):
        return False
    return True


def icons() -> IconSet:
    global _active
    if _active is None:
        _active = PRIMARY_ICONS if terminal_shows(PRIMARY_ICONS) else FALLBACK_ICONS
    return _active


TOOL_LABELS = {
    "read_file": "Read",
    "list_dir": "List",
    "view_image": "View image",
    "glob": "Find",
    "grep": "Search",
    "edit_file": "Edit",
    "write_file": "Write",
    "run_command": "Run",
    "read_output": "Output",
    "stop": "Stop",
    "run_tests": "Test",
    "git_status": "Git status",
    "git_diff": "Git diff",
    "git_log": "Git log",
    "git_commit": "Git commit",
    "web_search": "Web search",
    "web_fetch": "Fetch",
    "todo_write": "Todos",
    "use_skill": "Skill",
    "ask_user": "Question",
    "outside_access": "Outside workspace",
}
TOOL_COLORS = {
    "read_file": C.PRIMARY, "list_dir": C.PRIMARY, "view_image": C.PRIMARY, "glob": C.PRIMARY, "grep": C.PRIMARY,
    "web_search": C.PRIMARY, "web_fetch": C.PRIMARY,
    "edit_file": C.WARNING, "write_file": C.WARNING,
    "run_command": C.ACCENT, "run_tests": C.ACCENT, "read_output": C.ACCENT, "stop": C.ACCENT,
    "todo_write": C.SECONDARY,
    "use_skill": C.SECONDARY,
    "ask_user": C.WARNING,
    "outside_access": C.WARNING,
}


def tool_label(name: str) -> str:
    if name.startswith("mcp__") and name.count("__") >= 2:
        _, server, tool = name.split("__", 2)
        return f"{server} · {tool}"
    return TOOL_LABELS.get(name) or name.replace("_", " ").capitalize()


STREAM_VERBS = {
    "write_file": ("Creating", "file"),
    "edit_file": ("Editing", "file"),
    "read_file": ("Reading", "file"),
    "list_dir": ("Listing", "folder"),
    "view_image": ("Viewing", "image"),
    "glob": ("Finding", "files"),
    "grep": ("Searching", "code"),
    "run_command": ("Preparing", "command"),
    "run_tests": ("Preparing", "tests"),
    "web_search": ("Preparing", "search"),
    "web_fetch": ("Preparing", "fetch"),
    "todo_write": ("Updating", "todos"),
    "git_commit": ("Preparing", "commit"),
    "ask_user": ("Preparing", "question"),
}


def stream_label(name: str, target: str = "") -> str:
    verb, noun = STREAM_VERBS.get(name) or ("Preparing", tool_label(name).lower())
    return f"{verb} {target or noun}"


def shorten_path(path: str, limit: int = 38) -> str:
    if len(path) <= limit:
        return path
    parts = path.split("/")
    name = parts[-1]
    if len(name) >= limit - 1:
        return "…" + name[-(limit - 1):]
    head, tail = parts[0], parts[-1]
    kept = [tail]
    for part in reversed(parts[1:-1]):
        if len("…/" + "/".join([part] + kept)) > limit:
            break
        kept.insert(0, part)
    out = "/".join(kept)
    if len(parts) > len(kept):
        lead = f"{head}/…/" if head and len(f"{head}/…/{out}") <= limit else "…/"
        out = lead + out
    return out


def tool_color(name: str) -> str:
    return TOOL_COLORS.get(name) or (C.SECONDARY if name.startswith("git_") else C.TEXT)
