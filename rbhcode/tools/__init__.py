
from __future__ import annotations

import threading
from typing import Any

from rbhcode.models.base import ToolCall, ToolSpec
from rbhcode.tools.base import (
    Permission,
    Tool,
    ToolContext,
    ToolError,
    ToolResult,
    truncate,
    validate_args,
)
from rbhcode.tools.ask import AskUserTool
from rbhcode.tools.files import EditFileTool, ListDirTool, ReadFileTool, WriteFileTool
from rbhcode.tools.images import ViewImageTool
from rbhcode.tools.git import GitCommitTool, GitDiffTool, GitLogTool, GitStatusTool
from rbhcode.tools.search import GlobTool, GrepTool
from rbhcode.tools.shell import ReadOutputTool, RunCommandTool, StopTool
from rbhcode.tools.skills import UseSkillTool
from rbhcode.tools.testing import RunTestsTool
from rbhcode.tools.todo import TodoWriteTool
from rbhcode.tools.web import WebFetchTool, WebSearchTool


def default_tools(web: bool = True, skills: bool = True) -> list[Tool]:
    tools: list[Tool] = [
        ReadFileTool(),
        ListDirTool(),
        ViewImageTool(),
        GlobTool(),
        GrepTool(),
        EditFileTool(),
        WriteFileTool(),
        RunCommandTool(),
        ReadOutputTool(),
        StopTool(),
        RunTestsTool(),
        GitStatusTool(),
        GitDiffTool(),
        GitLogTool(),
        GitCommitTool(),
        TodoWriteTool(),
        AskUserTool(),
    ]
    if web:
        tools += [WebSearchTool(), WebFetchTool()]
    if skills:
        tools.append(UseSkillTool())
    return tools


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None):
        self._tools: dict[str, Tool] = {}
        self._lock = threading.Lock()
        for tool in tools if tools is not None else default_tools():
            self.register(tool)

    def register(self, tool: Tool) -> None:
        with self._lock:
            if tool.name in self._tools:
                raise ValueError(f"Duplicate tool name: {tool.name}")
            self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        with self._lock:
            self._tools.pop(name, None)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        with self._lock:
            return list(self._tools.values())

    def specs(self, read_only: bool = False) -> list[ToolSpec]:
        allowed = (Permission.READ, Permission.NETWORK)
        return [t.spec() for t in self.all() if not read_only or t.permission in allowed]

    def prepare(self, call: ToolCall) -> tuple[Tool | None, dict[str, Any], str | None]:
        tool = self._tools.get(call.name)
        if tool is None:
            return None, {}, f"Unknown tool '{call.name}'. Available tools: {', '.join(self._tools)}"
        if call.parse_error:
            return tool, {}, call.parse_error
        args, err = validate_args(tool.parameters, call.arguments)
        return tool, args, err

    def run(self, tool: Tool, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            output = tool.run(ctx, args)
            if isinstance(output, ToolResult):
                return ToolResult(truncate(output.output, ctx.config.max_output_chars) or "(no output)",
                                  output.is_error, output.images)
            return ToolResult(truncate(output, ctx.config.max_output_chars) or "(no output)")
        except ToolError as e:
            return ToolResult(f"Error: {e}", is_error=True)
        except (OSError, UnicodeError, ValueError) as e:
            return ToolResult(f"Error: {type(e).__name__}: {e}", is_error=True)
        except Exception as e:
            return ToolResult(f"Internal error in tool '{tool.name}': {type(e).__name__}: {e}", is_error=True)


__all__ = [
    "Permission",
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolRegistry",
    "ToolResult",
    "default_tools",
]
