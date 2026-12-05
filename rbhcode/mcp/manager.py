
from __future__ import annotations

import atexit
import base64
import hashlib
import json
import re
import threading
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from rbhcode.config import MCPServerConfig
from rbhcode.mcp.client import MCPClient, MCPError
from rbhcode.mcp.transports import Transport, make_transport
from rbhcode.tools.base import Permission, Tool, ToolContext, ToolError

if TYPE_CHECKING:
    from rbhcode.tools import ToolRegistry

TOOL_PREFIX = "mcp__"
MAX_NAME = 64
MAX_DESCRIPTION = 2000


def tool_name(server: str, tool: str) -> str:
    name = f"{TOOL_PREFIX}{server}__{re.sub(r'[^A-Za-z0-9_-]', '_', tool)}"
    if len(name) > MAX_NAME:
        name = name[:MAX_NAME - 9] + "_" + hashlib.sha1(name.encode()).hexdigest()[:8]
    return name


def _byte_size(data: Any) -> str:
    try:
        return f"{len(base64.b64decode(str(data or ''), validate=False))} bytes"
    except (ValueError, TypeError):
        return "undecodable data"


def format_content(blocks: list[Any]) -> str:
    parts: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            parts.append(str(block.get("text", "")))
        elif kind in ("image", "audio"):
            parts.append(f"[{kind}: {block.get('mimeType', 'unknown type')}, {_byte_size(block.get('data'))} (not shown)]")
        elif kind == "resource":
            parts.append(format_resource(block.get("resource") or {}))
        elif kind == "resource_link":
            label = block.get("title") or block.get("name") or ""
            parts.append(f"[resource: {block.get('uri', '')}{' - ' + label if label else ''}] "
                         "(read it with mcp_read_resource)")
        else:
            parts.append(json.dumps(block, ensure_ascii=False))
    return "\n\n".join(p for p in parts if p)


def format_resource(resource: dict[str, Any]) -> str:
    uri = resource.get("uri", "")
    if "text" in resource:
        return f"--- {uri} ---\n{resource['text']}" if uri else str(resource["text"])
    return f"[{uri}: binary content, {resource.get('mimeType', 'unknown type')}, {_byte_size(resource.get('blob'))} (not shown)]"


def format_tool_result(result: dict[str, Any]) -> tuple[str, bool]:
    text = format_content(result.get("content") or [])
    structured = result.get("structuredContent")
    if structured is not None and not text.strip():
        text = json.dumps(structured, ensure_ascii=False, indent=2)
    return text or "(no output)", bool(result.get("isError"))


@dataclass(eq=False)
class ServerState:
    config: MCPServerConfig
    status: str = "starting"
    error: str = ""
    client: MCPClient | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)
    resources: list[dict[str, Any]] = field(default_factory=list)
    templates: list[dict[str, Any]] = field(default_factory=list)
    prompts: list[dict[str, Any]] = field(default_factory=list)
    done: threading.Event = field(default_factory=threading.Event)

    @property
    def name(self) -> str:
        return self.config.name

    def can(self, capability: str) -> bool:
        return self.client is not None and capability in self.client.capabilities


class MCPManager:
    def __init__(self, servers: dict[str, MCPServerConfig], workspace: Path,
                 transport_factory: Callable[[MCPServerConfig], Transport] | None = None):
        self.workspace = workspace
        self._factory = transport_factory or (lambda cfg: make_transport(cfg, workspace))
        self.servers: dict[str, ServerState] = {}
        for name, cfg in servers.items():
            state = ServerState(cfg, status="starting" if cfg.enabled else "disabled")
            if not cfg.enabled:
                state.done.set()
            self.servers[name] = state
        self._lock = threading.Lock()
        self.version = 0
        self._synced = -1
        self._registry: "ToolRegistry | None" = None
        self._registered: set[str] = set()
        self.closed = False
        self.on_change: Callable[[], None] = lambda: None
        _MANAGERS.add(self)


    def start(self) -> None:
        for state in self.servers.values():
            if state.config.enabled:
                threading.Thread(target=self._connect, args=(state,), daemon=True, name=f"mcp-{state.name}").start()

    def _connect(self, state: ServerState) -> None:
        client = None
        try:
            client = MCPClient(self._factory(state.config), state.name, roots=[self.workspace])
            client.on_list_changed = lambda kind: self._list_changed(state, kind)
            client.on_closed = lambda reason: self._lost(state, reason)
            client.connect(state.config.startup_timeout)
            state.client = client
            self._refresh(state, ("tools", "resources", "prompts"))
            if self.closed:
                client.close()
                return
            state.status, state.error = "ready", ""
        except Exception as e:
            reason = str(e) or type(e).__name__
            transport = getattr(client, "transport", None)
            tail = transport.stderr_tail() if transport is not None and hasattr(transport, "stderr_tail") else ""
            if tail and tail not in reason:
                reason += f" ({tail})"
            state.status, state.error, state.client = "failed", reason[:600], None
            if client is not None:
                client.close()
        finally:
            self._bump()
            state.done.set()

    def _refresh(self, state: ServerState, kinds: tuple[str, ...]) -> None:
        client = state.client
        if client is None:
            return
        if "tools" in kinds:
            state.tools = client.list_tools() if state.can("tools") else []
        if "resources" in kinds:
            state.resources = self._optional(client.list_resources) if state.can("resources") else []
            state.templates = self._optional(client.list_resource_templates) if state.can("resources") else []
        if "prompts" in kinds:
            state.prompts = self._optional(client.list_prompts) if state.can("prompts") else []

    @staticmethod
    def _optional(fetch: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
        try:
            return fetch()
        except MCPError:
            return []

    def _list_changed(self, state: ServerState, kind: str) -> None:
        def refresh() -> None:
            try:
                self._refresh(state, (kind,))
            except MCPError:
                return
            self._bump()

        threading.Thread(target=refresh, daemon=True).start()

    def _lost(self, state: ServerState, reason: str) -> None:
        if not self.closed and state.status == "ready":
            state.status, state.error = "failed", f"disconnected: {reason}"[:600]
            state.client = None
            self._bump()

    def _bump(self) -> None:
        with self._lock:
            self.version += 1
        try:
            self.on_change()
        except Exception:
            pass

    def wait_ready(self) -> None:
        for state in self.servers.values():
            state.done.wait(state.config.startup_timeout + 5)

    def starting(self) -> list[str]:
        return [s.name for s in self.servers.values() if s.status == "starting"]

    def reconnect(self, name: str | None = None) -> list[str]:
        names = [n for n in ([name] if name else self.servers) if self.servers[n].config.enabled]
        for n in names:
            state = self.servers[n]
            if state.client is not None:
                state.client.close()
            state.client, state.status, state.error = None, "starting", ""
            state.tools, state.resources, state.templates, state.prompts = [], [], [], []
            state.done.clear()
            self._bump()
            threading.Thread(target=self._connect, args=(state,), daemon=True, name=f"mcp-{n}").start()
        return names

    def close(self) -> None:
        self.closed = True
        for state in self.servers.values():
            if state.client is not None:
                state.client.close()
                state.client = None
            if state.status in ("ready", "starting"):
                state.status = "stopped"


    def build_tools(self) -> list[Tool]:
        tools: list[Tool] = []
        taken: set[str] = set()
        for state in self.servers.values():
            if state.status != "ready":
                continue
            for spec in state.tools:
                tool = MCPTool(self, state, spec)
                if tool.name not in taken:
                    taken.add(tool.name)
                    tools.append(tool)
        if any(s.status == "ready" and s.can("resources") for s in self.servers.values()):
            tools += [ListResourcesTool(self), ReadResourceTool(self)]
        return tools

    def sync(self, registry: "ToolRegistry") -> bool:
        with self._lock:
            version = self.version
        if version == self._synced and registry is self._registry:
            return False
        if registry is not self._registry:
            self._registry, self._registered = registry, set()
        for name in self._registered:
            registry.unregister(name)
        tools = [t for t in self.build_tools() if registry.get(t.name) is None]
        for tool in tools:
            registry.register(tool)
        self._registered = {t.name for t in tools}
        self._synced = version
        return True

    def instructions(self) -> list[tuple[str, str]]:
        return [(s.name, s.client.instructions) for s in self.servers.values()
                if s.status == "ready" and s.client is not None and s.client.instructions]

    def ready_client(self, server: str) -> tuple[ServerState, MCPClient]:
        state = self.servers.get(server)
        if state is None:
            raise ToolError(f"No MCP server named '{server}'. Configured: {', '.join(self.servers) or 'none'}")
        if state.status != "ready" or state.client is None:
            raise ToolError(f"MCP server '{server}' is {state.status}" + (f": {state.error}" if state.error else ""))
        return state, state.client

    def get_prompt(self, server: str, name: str, arguments: dict[str, str]) -> str:
        state, client = self.ready_client(server)
        try:
            result = client.get_prompt(name, arguments, timeout=state.config.tool_timeout)
        except MCPError as e:
            raise ToolError(f"{server}: {e}") from e
        texts = [format_content([m.get("content") or {}]) for m in result.get("messages") or [] if isinstance(m, dict)]
        return "\n\n".join(t for t in texts if t.strip())


class MCPTool(Tool):

    permission = Permission.EXECUTE
    parallel_safe = False

    def __init__(self, manager: MCPManager, state: ServerState, spec: dict[str, Any]):
        self.manager = manager
        self.server = state.name
        self.tool = str(spec.get("name", ""))
        self.name = tool_name(self.server, self.tool)  # type: ignore[misc]
        description = str(spec.get("description") or spec.get("title") or self.tool).strip()
        if len(description) > MAX_DESCRIPTION:
            description = description[:MAX_DESCRIPTION - 1] + "…"
        self.description = f"[MCP server '{self.server}'] {description}"  # type: ignore[misc]
        schema = spec.get("inputSchema") if isinstance(spec.get("inputSchema"), dict) else {}
        self.parameters = {"type": "object", "properties": {}, **schema}  # type: ignore[misc]
        allowed = state.config.auto_approve
        self.auto_approved = "*" in allowed or self.tool in allowed

    def approval_scope(self, args: dict[str, Any]) -> str | None:
        return f"{self.server}/{self.tool}"

    def summarize(self, args: dict[str, Any]) -> str:
        text = json.dumps(args, ensure_ascii=False, separators=(", ", ": "))
        return text if len(text) <= 160 else text[:159] + "…"

    def preview(self, ctx: ToolContext, args: dict[str, Any]) -> str | None:
        return f"MCP server: {self.server}\nTool: {self.tool}\nArguments:\n" + json.dumps(args, ensure_ascii=False, indent=2)

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        state, client = self.manager.ready_client(self.server)
        try:
            result = client.call_tool(self.tool, args, timeout=state.config.tool_timeout, cancel=ctx.cancel)
        except MCPError as e:
            raise ToolError(f"{self.server}: {e}") from e
        text, is_error = format_tool_result(result)
        if is_error:
            raise ToolError(text)
        return text


class ListResourcesTool(Tool):
    name = "mcp_resources"
    description = ("List the resources (documents, files, data) that connected MCP servers offer, with their URIs. "
                   "Read one with mcp_read_resource.")
    parameters = {
        "type": "object",
        "properties": {"server": {"type": "string", "description": "Only this MCP server (default: all)"}},
    }
    permission = Permission.READ

    def __init__(self, manager: MCPManager):
        self.manager = manager

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        wanted = args.get("server")
        lines: list[str] = []
        for state in self.manager.servers.values():
            if state.status != "ready" or not state.can("resources") or (wanted and state.name != wanted):
                continue
            for r in state.resources:
                detail = " · ".join(str(x) for x in (r.get("title") or r.get("name"), r.get("mimeType"),
                                                     r.get("description")) if x)
                lines.append(f"{state.name}: {r.get('uri', '')}" + (f"  ({detail})" if detail else ""))
            for t in state.templates:
                lines.append(f"{state.name}: template {t.get('uriTemplate', '')}"
                             + (f"  ({t.get('description')})" if t.get("description") else ""))
        if wanted and wanted not in self.manager.servers:
            raise ToolError(f"No MCP server named '{wanted}'")
        return "\n".join(lines) or "No resources are offered."


class ReadResourceTool(Tool):
    name = "mcp_read_resource"
    description = "Read a resource from an MCP server by its URI (see mcp_resources)."
    parameters = {
        "type": "object",
        "properties": {
            "server": {"type": "string", "description": "The MCP server that offers the resource"},
            "uri": {"type": "string", "description": "The resource URI"},
        },
        "required": ["server", "uri"],
    }
    permission = Permission.READ

    def __init__(self, manager: MCPManager):
        self.manager = manager

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        state, client = self.manager.ready_client(args["server"])
        try:
            result = client.read_resource(args["uri"], timeout=state.config.tool_timeout, cancel=ctx.cancel)
        except MCPError as e:
            raise ToolError(f"{state.name}: {e}") from e
        contents = [c for c in result.get("contents") or [] if isinstance(c, dict)]
        return "\n\n".join(format_resource(c) for c in contents) or "(empty)"


_MANAGERS: "weakref.WeakSet[MCPManager]" = weakref.WeakSet()


@atexit.register
def close_all() -> None:
    for manager in list(_MANAGERS):
        try:
            manager.close()
        except Exception:
            pass
