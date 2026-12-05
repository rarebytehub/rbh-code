
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from rbhcode.permissions import ApprovalRequest, Decision
from rbhcode.tools.base import Permission, Question, Tool, ToolResult
from rbhcode.ui import UI

if TYPE_CHECKING:
    from rbhcode.tui.app import RBHCodeApp

TEXT, THINKING = "text", "thinking"


@dataclass(frozen=True)
class StreamStats:

    tool: str | None = None
    target: str = ""
    tool_chars: int = 0
    last_at: float | None = None


class TUIBridge(UI):

    clickable_output = True
    can_ask = True

    def __init__(self, app: "RBHCodeApp"):
        self.app = app
        self._lock = threading.Lock()
        self._segments: list[list[str]] = []
        self._stats = StreamStats()
        self._notice_lock = threading.Lock()
        self._notices: list[dict[str, Any]] = []

    def _push(self, kind: str, text: str) -> None:
        if not text:
            return
        with self._lock:
            if self._segments and self._segments[-1][0] == kind:
                self._segments[-1][1] += text
            else:
                self._segments.append([kind, text])
            self._mark(len(text))

    def _mark(self, chars: int, tool: str | None = None) -> None:
        s = self._stats
        now = time.monotonic()
        new_call = bool(tool) and tool != s.tool
        self._stats = StreamStats(
            tool=tool if tool else s.tool,
            target="" if new_call else s.target,
            tool_chars=(0 if new_call else s.tool_chars) + (chars if tool or s.tool else 0),
            last_at=now,
        )

    def text_delta(self, text: str) -> None:
        self._push(TEXT, text)

    def thinking_delta(self, text: str) -> None:
        self._push(THINKING, text)

    def reply_from_reasoning(self, text: str) -> None:
        self._call(self.app.reply_from_reasoning, text)

    def tool_streaming(self, name: str, chars: int) -> None:
        with self._lock:
            self._mark(chars, tool=name or None)

    def tool_target(self, name: str, target: str) -> None:
        with self._lock:
            s = self._stats
            self._stats = StreamStats(s.tool or name, target, s.tool_chars, s.last_at)

    def backlog(self) -> int:
        with self._lock:
            return sum(len(text) for _, text in self._segments)

    def stats(self) -> StreamStats:
        with self._lock:
            return self._stats

    def take(self, limit: int | None = None) -> list[tuple[str, str]]:
        with self._lock:
            if limit is None:
                out = [(kind, text) for kind, text in self._segments]
                self._segments.clear()
                return out
            out, remaining = [], limit
            while self._segments and remaining > 0:
                kind, text = self._segments[0]
                if len(text) <= remaining:
                    out.append((kind, text))
                    self._segments.pop(0)
                    remaining -= len(text)
                    continue
                cut = remaining
                for i in range(cut, min(len(text), cut + 16)):
                    if text[i].isspace():
                        cut = i
                        break
                else:
                    cut = remaining
                out.append((kind, text[:cut]))
                self._segments[0][1] = text[cut:]
                break
            return out

    def _call(self, fn: Callable[..., Any], *args: Any) -> Any:
        if threading.get_ident() == self.app.ui_thread_id:
            self.app.call_later(self.app.ordered, fn, *args)
            return None
        try:
            return self.app.call_from_thread(self.app.ordered, fn, *args)
        except RuntimeError:
            return None

    def thinking(self) -> None:
        with self._lock:
            self._stats = StreamStats()
        self._call(self.app.begin_thinking)

    def end_text(self) -> None:
        self._call(self.app.end_stream)

    def tool_call(self, tool: Tool, args: dict[str, Any]) -> None:
        with self._lock:
            self._stats = StreamStats(None, "", 0, self._stats.last_at)
        preview = None
        if tool.permission == Permission.WRITE:
            try:
                preview = tool.preview(self.app.agent.ctx, args)
            except Exception:
                preview = None
        self._call(self.app.start_tool, tool.name, tool.summarize(args), args, preview)

    def tool_result(self, tool: Tool, result: ToolResult) -> None:
        self._call(self.app.finish_tool, result.output, result.is_error)

    def tool_denied(self, tool: Tool | None, message: str) -> None:
        self._call(self.app.deny_tool, message)

    def _notice(self, level: str, message: str) -> None:
        if getattr(self.app, "_task_ran", False):
            with self._notice_lock:
                self._notices.append({"level": level, "message": message, "at": len(self.app.agent.messages)})
        self._call(self.app.add_notice, level, message)

    def drain_notices(self) -> list[dict[str, Any]]:
        with self._notice_lock:
            out, self._notices = self._notices, []
        return out

    def info(self, message: str) -> None:
        self._notice("info", message)

    def warn(self, message: str) -> None:
        self._notice("warn", message)

    def error(self, message: str) -> None:
        self._notice("error", message)

    def show(self, renderable: Any) -> None:
        self._call(self.app.add_output, renderable)

    def approve(self, request: ApprovalRequest) -> tuple[Decision, str | None]:
        result = self._call(self.app.request_approval, request)
        return result if result is not None else (Decision.DENY, None)

    def ask(self, question: Question) -> str | None:
        return self._call(self.app.request_answer, question)
