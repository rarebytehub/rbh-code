
from __future__ import annotations

from typing import Any

from rich.console import Console

from rbhcode.palette import SEP, C, icons, stream_label, tool_color, tool_label
from rbhcode.tools.base import Question, Tool, ToolResult


class UI:

    def thinking(self) -> None:
        pass

    def thinking_delta(self, text: str) -> None:
        pass

    def thinking_end(self, seconds: float) -> None:
        pass

    def tool_streaming(self, name: str, chars: int) -> None:
        pass

    def tool_target(self, name: str, target: str) -> None:
        pass

    def reply_from_reasoning(self, text: str) -> None:
        self.text_delta(text)

    def text_delta(self, text: str) -> None: ...
    def end_text(self) -> None: ...
    def tool_call(self, tool: Tool, args: dict[str, Any]) -> None: ...
    def tool_result(self, tool: Tool, result: ToolResult) -> None: ...
    def tool_denied(self, tool: Tool | None, message: str) -> None: ...
    def info(self, message: str) -> None: ...
    def warn(self, message: str) -> None: ...
    def error(self, message: str) -> None: ...
    def show(self, renderable: Any) -> None:
        pass

    can_ask = False

    def ask(self, question: Question) -> str | None:
        return None


class TerminalUI(UI):

    def __init__(self, console: Console | None = None, log: Console | None = None):
        self.console = console or Console(highlight=False)
        self.log = log or self.console
        self._status = None
        self._status_label = ""
        self._streaming = False
        self._reasoning = False

    def thinking(self) -> None:
        if self._status is None and self.log.is_terminal:
            self._status = self.log.status("", spinner="point", spinner_style=C.ACCENT)
            self._status.start()

    def _stop_status(self) -> None:
        if self._status is not None:
            self._status.stop()
            self._status = None

    def thinking_delta(self, text: str) -> None:
        self._stop_status()
        if not self._reasoning:
            self._reasoning = True
            self.log.print(f"[{C.DIM}]✻ Thinking…[/]")
        self.log.out(text, end="", style=f"italic {C.DIM}", highlight=False)

    def _end_reasoning(self) -> None:
        if self._reasoning:
            self.log.out("")
            self._reasoning = False

    def tool_streaming(self, name: str, chars: int) -> None:
        self._end_reasoning()
        self._tool_status(name, "")

    def tool_target(self, name: str, target: str) -> None:
        self._tool_status(name, target)

    def _tool_status(self, name: str, target: str) -> None:
        label = stream_label(name, target)
        if not self.log.is_terminal:
            return
        if self._status is None:
            self._status = self.log.status(f"[{C.MUTED}]{_escape(label)}…[/]", spinner="dots", spinner_style=C.ACCENT)
            self._status.start()
        elif label != self._status_label:
            self._status.update(f"[{C.MUTED}]{_escape(label)}…[/]")
        self._status_label = label

    def reply_from_reasoning(self, text: str) -> None:
        self._end_reasoning()
        self.text_delta(text)

    def text_delta(self, text: str) -> None:
        self._stop_status()
        self._end_reasoning()
        self._streaming = True
        self.console.out(text, end="", highlight=False)

    def end_text(self) -> None:
        self._stop_status()
        self._end_reasoning()
        if self._streaming:
            self.console.out("")
            self._streaming = False

    def tool_call(self, tool: Tool, args: dict[str, Any]) -> None:
        self._stop_status()
        self._end_reasoning()
        summary = tool.summarize(args)
        self.log.print(
            f"[bold {tool_color(tool.name)}]{icons().ok} {_escape(tool_label(tool.name))}[/] [{C.MUTED}]{_escape(summary)}[/]"
        )

    def tool_result(self, tool: Tool, result: ToolResult) -> None:
        lines = result.output.splitlines()
        if not result.is_error:
            if tool.name == "web_search":
                from rbhcode.tools.web import parse_results, parse_search_meta
                from urllib.parse import urlparse
                hits = parse_results(result.output)
                if hits:
                    lines = [f"{i}. {r.title}  {SEP} {urlparse(r.url).netloc.removeprefix('www.')}"
                             for i, r in enumerate(hits[:5], 1)]
                    if len(hits) > 5:
                        lines.append(f"{SEP} {len(hits) - 5} more results")
                    lines += [f"\u25b2 {note}" for note in parse_search_meta(result.output).notes]
            elif tool.name == "web_fetch":
                body = result.output.partition("\n\n")[2]
                lines = [ln for ln in body.splitlines() if ln.strip()] or lines
        limit = 8 if tool.name == "web_search" and not result.is_error else 14 if tool.name == "todo_write" else 4
        shown = lines[:1] if result.is_error is False and tool.name == "read_file" else lines[:limit]
        style = C.ERROR if result.is_error else C.MUTED
        for line in shown:
            self.log.print(f"  [{C.DIM}]│[/] [{style}]{_escape(line[:160])}[/]")
        if len(lines) > len(shown):
            self.log.print(f"  [{C.DIM}]│ … {len(lines) - len(shown)} more lines[/]")

    def tool_denied(self, tool: Tool | None, message: str) -> None:
        self._stop_status()
        self.log.print(f"  [{C.WARNING}]{icons().denied} {_escape(message)}[/]")

    def info(self, message: str) -> None:
        self._stop_status()
        self.log.print(f"[{C.MUTED}]{_escape(message)}[/]")

    def warn(self, message: str) -> None:
        self._stop_status()
        self.log.print(f"[{C.WARNING}]▲ {_escape(message)}[/]")

    def error(self, message: str) -> None:
        self._stop_status()
        self.log.print(f"[bold {C.ERROR}]{icons().error} Error:[/] {_escape(message)}")

    def show(self, renderable: Any) -> None:
        self._stop_status()
        self.console.print(renderable)


def _escape(text: str) -> str:
    return text.replace("[", r"\[")
