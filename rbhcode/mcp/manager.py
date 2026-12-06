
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
    _connecting: MCPClient | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)
    resources: list[dict[str, Any]] = field(default_factory=list)
    templates: list[dict[str, Any]] = field(default_factory=list)
    prompts: list[dict[str, Any]] = field(default_factory=list)
    done: threading.Event = field(default_factory=threading.Event)
    generation: int = 0

    @property
    def name(self) -> str:
        return self.config.name

    def can(self, capability: str) -> bool:
        client = self.client
        return client is not None and capability in client.capabilities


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
        self._sync_lock = threading.Lock()
        self.version = 0
        self._synced = -1
        self._registry: "ToolRegistry | None" = None
        self._registered: set[str] = set()
        self.closed = False
        self.on_change: Callable[[], None] = lambda: None
        _MANAGERS.add(self)


    def start(self) -> None:
        to_start: list[tuple[ServerState, int]] = []
        with self._lock:
            if self.closed:
                return
            for state in self.servers.values():
                if state.config.enabled:
                    state.generation += 1
                    state.done.clear()
                    to_start.append((state, state.generation))
        for state, generation in to_start:
            threading.Thread(
                target=self._connect,
                args=(state, generation),
                daemon=True,
                name=f"mcp-{state.name}",
            ).start()

    def _connect(self, state: ServerState, generation: int) -> None:
        with self._lock:
            if self.closed or state.generation != generation:
                return
        client: MCPClient | None = None
        stale_client: MCPClient | None = None
        changed = False
        cleared = False
        try:
            candidate = MCPClient(self._factory(state.config), state.name, roots=[self.workspace])
            candidate.on_list_changed = lambda kind, g=generation: self._list_changed(state, kind, g)
            candidate.on_closed = lambda reason, g=generation: self._lost(state, reason, g)
            with self._lock:
                if self.closed or state.generation != generation:
                    stale_client = candidate
                else:
                    state._connecting = candidate
                    client = candidate
            if client is not None:
                client.connect(state.config.startup_timeout)
                fetched = self._fetch(client, ("tools", "resources", "prompts"))
                with client._lock:
                    closed_reason = client.closed_reason
                if closed_reason is not None:
                    raise MCPError(f"disconnected: {closed_reason}")
                with self._lock:
                    if state._connecting is client:
                        state._connecting = None
                    cleared = True
                    with client._lock:
                        closed_reason = client.closed_reason
                    if self.closed or state.generation != generation:
                        stale_client = client
                    elif closed_reason is not None:
                        stale_client = client
                        state.status = "failed"
                        state.error = f"disconnected: {closed_reason}"[:600]
                        state.client = None
                        self.version += 1
                        state.done.set()
                        changed = True
                    else:
                        state.client = client
                        state.tools = fetched.get("tools", [])
                        state.resources = fetched.get("resources", [])
                        state.templates = fetched.get("templates", [])
                        state.prompts = fetched.get("prompts", [])
                        state.status = "ready"
                        state.error = ""
                        self.version += 1
                        state.done.set()
                        changed = True
        except Exception as e:
            reason = str(e) or type(e).__name__
            transport = getattr(client, "transport", None)
            tail = transport.stderr_tail() if transport is not None and hasattr(transport, "stderr_tail") else ""
            if tail and tail not in reason:
                reason += f" ({tail})"
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            with self._lock:
                if state._connecting is client:
                    state._connecting = None
                cleared = True
                if state.generation == generation:
                    if not self.closed:
                        state.status = "failed"
                        state.error = reason[:600]
                        state.client = None
                        self.version += 1
                        changed = True
                    state.done.set()
        finally:
            if client is not None and not cleared:
                with self._lock:
                    if state._connecting is client:
                        state._connecting = None
        if stale_client is not None:
            try:
                stale_client.close()
            except Exception:
                pass
        if changed:
            self._notify_change()

    def _fetch(self, client: MCPClient, kinds: tuple[str, ...]) -> dict[str, list[dict[str, Any]]]:
        caps = client.capabilities
        fetched: dict[str, list[dict[str, Any]]] = {}
        if "tools" in kinds:
            fetched["tools"] = client.list_tools() if "tools" in caps else []
        if "resources" in kinds:
            fetched["resources"] = self._optional(client.list_resources) if "resources" in caps else []
            fetched["templates"] = self._optional(client.list_resource_templates) if "resources" in caps else []
        if "prompts" in kinds:
            fetched["prompts"] = self._optional(client.list_prompts) if "prompts" in caps else []
        return fetched

    @staticmethod
    def _optional(fetch: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
        try:
            return fetch()
        except MCPError:
            return []

    def _list_changed(self, state: ServerState, kind: str, generation: int | None = None) -> None:
        def refresh() -> None:
            with self._lock:
                if self.closed or state.status != "ready" or state.client is None:
                    return
                if generation is not None and state.generation != generation:
                    return
                client = state.client
                expected_gen = state.generation
            try:
                fetched = self._fetch(client, (kind,))
            except MCPError:
                return
            changed = False
            with self._lock:
                if (
                    not self.closed
                    and state.status == "ready"
                    and state.client is client
                    and state.generation == expected_gen
                ):
                    if "tools" in fetched:
                        state.tools = fetched["tools"]
                    if "resources" in fetched:
                        state.resources = fetched["resources"]
                    if "templates" in fetched:
                        state.templates = fetched["templates"]
                    if "prompts" in fetched:
                        state.prompts = fetched["prompts"]
                    self.version += 1
                    changed = True
            if changed:
                self._notify_change()

        threading.Thread(target=refresh, daemon=True).start()

    def _lost(self, state: ServerState, reason: str, generation: int | None = None) -> None:
        client: MCPClient | None = None
        changed = False
        with self._lock:
            if self.closed or state.status != "ready":
                return
            if generation is not None and state.generation != generation:
                return
            client = state.client
            state.status = "failed"
            state.error = f"disconnected: {reason}"[:600]
            state.client = None
            self.version += 1
            changed = True
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if changed:
            self._notify_change()

    def _notify_change(self) -> None:
        try:
            self.on_change()
        except Exception:
            pass

    def wait_ready(self) -> None:
        for state in self.servers.values():
            state.done.wait(state.config.startup_timeout + 5)

    def starting(self) -> list[str]:
        with self._lock:
            return [s.name for s in self.servers.values() if s.status == "starting"]

    def reconnect(self, name: str | None = None) -> list[str]:
        to_close: list[MCPClient] = []
        to_start: list[tuple[ServerState, int]] = []
        names: list[str] = []
        with self._lock:
            if self.closed:
                return []
            target_names = [name] if name else list(self.servers)
            for n in target_names:
                state = self.servers[n]
                if not state.config.enabled:
                    continue
                names.append(n)
                if state.client is not None:
                    to_close.append(state.client)
                if state._connecting is not None:
                    if state._connecting is not state.client:
                        to_close.append(state._connecting)
                    state._connecting = None
                state.generation += 1
                state.client = None
                state.status = "starting"
                state.error = ""
                state.tools = []
                state.resources = []
                state.templates = []
                state.prompts = []
                state.done.clear()
                to_start.append((state, state.generation))
            if names:
                self.version += 1
        for client in to_close:
            try:
                client.close()
            except Exception:
                pass
        if names:
            self._notify_change()
        for state, generation in to_start:
            threading.Thread(
                target=self._connect,
                args=(state, generation),
                daemon=True,
                name=f"mcp-{state.name}",
            ).start()
        return names

    def close(self) -> None:
        to_close: list[MCPClient] = []
        with self._lock:
            if self.closed:
                return
            self.closed = True
            for state in self.servers.values():
                state.generation += 1
                if state.client is not None:
                    to_close.append(state.client)
                    state.client = None
                if state._connecting is not None:
                    if state._connecting not in to_close:
                        to_close.append(state._connecting)
                    state._connecting = None
                if state.status in ("ready", "starting"):
                    state.status = "stopped"
                state.done.set()
            self.version += 1
        for client in to_close:
            try:
                client.close()
            except Exception:
                pass


    def _build_tools_locked(self) -> list[Tool]:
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

    def build_tools(self) -> list[Tool]:
        with self._lock:
            return self._build_tools_locked()

    def sync(self, registry: "ToolRegistry") -> bool:
        with self._sync_lock:
            with self._lock:
                version = self.version
                if version == self._synced and registry is self._registry:
                    return False
                built = self._build_tools_locked()
            if registry is not self._registry:
                self._registry, self._registered = registry, set()
            for name in self._registered:
                registry.unregister(name)
            tools = [t for t in built if registry.get(t.name) is None]
            for tool in tools:
                registry.register(tool)
            self._registered = {t.name for t in tools}
            self._synced = version
            return True

    def instructions(self) -> list[tuple[str, str]]:
        with self._lock:
            return [(s.name, s.client.instructions) for s in self.servers.values()
                    if s.status == "ready" and s.client is not None and s.client.instructions]

    def ready_client(self, server: str) -> tuple[ServerState, MCPClient]:
        with self._lock:
            state = self.servers.get(server)
            if state is None:
                raise ToolError(f"No MCP server named '{server}'. Configured: {', '.join(self.servers) or 'none'}")
            client = state.client
            if state.status != "ready" or client is None:
                raise ToolError(f"MCP server '{server}' is {state.status}" + (f": {state.error}" if state.error else ""))
            return state, client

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
        snapshots: list[tuple[str, list[dict[str, Any]], list[dict[str, Any]]]] = []
        with self.manager._lock:
            if wanted and wanted not in self.manager.servers:
                raise ToolError(f"No MCP server named '{wanted}'")
            for state in self.manager.servers.values():
                if state.status != "ready" or not state.can("resources") or (wanted and state.name != wanted):
                    continue
                snapshots.append((state.name, list(state.resources), list(state.templates)))
        lines: list[str] = []
        for server_name, resources, templates in snapshots:
            for r in resources:
                detail = " · ".join(str(x) for x in (r.get("title") or r.get("name"), r.get("mimeType"),
                                                     r.get("description")) if x)
                lines.append(f"{server_name}: {r.get('uri', '')}" + (f"  ({detail})" if detail else ""))
            for t in templates:
                lines.append(f"{server_name}: template {t.get('uriTemplate', '')}"
                             + (f"  ({t.get('description')})" if t.get("description") else ""))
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
