
from __future__ import annotations

import io
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Any

from rich.console import Console

from rbhcode.palette import stream_label
from rbhcode.permissions import ApprovalRequest, Decision
from rbhcode.server.serialize import clip, tool_info
from rbhcode.tools.base import Permission, Question, Tool, ToolResult
from rbhcode.ui import UI

if TYPE_CHECKING:
    from rbhcode.server.runtime import Runtime

ARG_VALUE_LIMIT = 4000


def render_plain(renderable: Any, width: int = 150) -> str:
    buf = io.StringIO()
    Console(file=buf, width=width, color_system=None, highlight=False, force_terminal=False).print(renderable)
    return buf.getvalue().rstrip("\n")


def _trim_args(args: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in args.items():
        out[key] = value if not isinstance(value, str) or len(value) <= ARG_VALUE_LIMIT else value[:ARG_VALUE_LIMIT] + "…"
    return out


class WebBridge(UI):
    can_ask = True

    def __init__(self) -> None:
        self.runtime: "Runtime | None" = None
        self._lock = threading.Lock()
        self._open: deque[tuple[str, str]] = deque()
        self._counter = 0

    def attach(self, runtime: "Runtime") -> None:
        self.runtime = runtime

    def _emit(self, type_: str, **data: Any) -> None:
        if self.runtime is not None:
            self.runtime.emit({"type": type_, **data})


    def thinking(self) -> None:
        self._emit("thinking")

    def thinking_delta(self, text: str) -> None:
        if text:
            self._emit("thinking_delta", text=text, at=int(time.time() * 1000))

    def thinking_end(self, seconds: float) -> None:
        self._emit("thinking_end", seconds=seconds)

    def text_delta(self, text: str) -> None:
        if text:
            self._emit("text_delta", text=text)

    def reply_from_reasoning(self, text: str) -> None:
        self._emit("reply_from_reasoning", text=text)

    def end_text(self) -> None:
        self._emit("end_text")

    def tool_streaming(self, name: str, chars: int) -> None:
        self._emit("tool_streaming", name=name, chars=chars, label=stream_label(name))

    def tool_target(self, name: str, target: str) -> None:
        self._emit("tool_streaming", name=name, chars=0, label=stream_label(name, target))


    def tool_call(self, tool: Tool, args: dict[str, Any]) -> None:
        with self._lock:
            self._counter += 1
            call_id = f"c{self._counter}"
            self._open.append((call_id, tool.name))
        preview = None
        if tool.permission == Permission.WRITE and self.runtime is not None:
            try:
                preview = tool.preview(self.runtime.agent.ctx, args)
            except Exception:
                preview = None
        self._emit("tool_call", id=call_id, args=_trim_args(args), preview=clip(preview) if preview else None,
                   **tool_info(tool, args))

    def _take_call(self, name: str | None) -> str | None:
        with self._lock:
            for i, (call_id, tool_name) in enumerate(self._open):
                if name is None or tool_name == name:
                    del self._open[i]
                    return call_id
        return None

    def tool_result(self, tool: Tool, result: ToolResult) -> None:
        self._emit("tool_result", id=self._take_call(tool.name), output=clip(result.output), is_error=result.is_error)

    def tool_denied(self, tool: Tool | None, message: str) -> None:
        self._emit("tool_denied", id=self._take_call(tool.name if tool else None), message=message)


    def _notice(self, level: str, message: str) -> None:
        if self.runtime is not None:
            self.runtime.record_notice(level, message)
        self._emit("notice", level=level, message=message)

    def info(self, message: str) -> None:
        self._notice("info", message)

    def warn(self, message: str) -> None:
        self._notice("warn", message)

    def error(self, message: str) -> None:
        self._notice("error", message)

    def show(self, renderable: Any) -> None:
        text = renderable if isinstance(renderable, str) else render_plain(renderable)
        self._emit("output", text=text)


    def approve(self, request: ApprovalRequest) -> tuple[Decision, str | None]:
        if self.runtime is None:
            return Decision.DENY, None
        return self.runtime.request_approval(request)

    def ask(self, question: Question) -> str | None:
        if self.runtime is None:
            return None
        return self.runtime.request_answer(question)

    def reset_calls(self) -> None:
        with self._lock:
            self._open.clear()
