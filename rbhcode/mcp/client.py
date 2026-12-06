
from __future__ import annotations

import itertools
import threading
import time
from pathlib import Path
from typing import Any, Callable

from rbhcode import __version__
from rbhcode.mcp.transports import Transport, TransportError

PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_PAGES = 50
METHOD_NOT_FOUND = -32601


class MCPError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class _Pending:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None
        self.error: MCPError | None = None
        self._lock = threading.Lock()

    def resolve(self, result: Any) -> None:
        with self._lock:
            if not self.event.is_set():
                self.result = result
                self.event.set()

    def fail(self, error: MCPError) -> None:
        with self._lock:
            if not self.event.is_set():
                self.error = error
                self.event.set()


class MCPClient:
    def __init__(self, transport: Transport, name: str, roots: list[Path] | None = None):
        self.transport = transport
        self.name = name
        self.roots = roots or []
        self.server_info: dict[str, Any] = {}
        self.capabilities: dict[str, Any] = {}
        self.instructions = ""
        self.protocol_version: str | None = None
        self.closed_reason: str | None = None
        self.on_list_changed: Callable[[str], None] = lambda kind: None
        self.on_closed: Callable[[str], None] = lambda reason: None
        self._ids = itertools.count(1)
        self._pending: dict[int, _Pending] = {}
        self._lock = threading.Lock()
        transport.on_message = self._receive
        transport.on_close = self._lost


    def connect(self, timeout: float) -> None:
        self.transport.start()
        result = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"roots": {"listChanged": False}},
            "clientInfo": {"name": "rbhcode", "title": "RBH Code", "version": __version__},
        }, timeout=timeout)
        if not isinstance(result, dict):
            raise MCPError("the server sent an invalid answer to initialize")
        version = str(result.get("protocolVersion") or "")
        if version not in SUPPORTED_VERSIONS:
            raise MCPError(f"the server speaks MCP {version or '(unknown version)'}, which RBH Code does not support "
                           f"(supported: {', '.join(SUPPORTED_VERSIONS)})")
        self.protocol_version = self.transport.protocol_version = version
        self.server_info = result.get("serverInfo") or {}
        self.capabilities = result.get("capabilities") or {}
        self.instructions = str(result.get("instructions") or "").strip()
        self.notify("notifications/initialized")
        self.transport.listen()

    def close(self) -> None:
        self._lost("closed")
        try:
            self.transport.close()
        except Exception:
            pass

    def _lost(self, reason: str) -> None:
        with self._lock:
            if self.closed_reason is not None:
                return
            self.closed_reason = reason
            pending, self._pending = list(self._pending.values()), {}
        for p in pending:
            p.fail(MCPError(f"connection lost: {reason}"))
        if reason != "closed":
            self.on_closed(reason)


    def request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 60.0,
                cancel: threading.Event | None = None) -> Any:
        pending = _Pending()
        with self._lock:
            if self.closed_reason is not None:
                raise MCPError(f"not connected ({self.closed_reason})")
            request_id = next(self._ids)
            self._pending[request_id] = pending
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        threading.Thread(target=self._deliver, args=(message, pending), daemon=True).start()
        deadline = time.monotonic() + timeout
        while not pending.event.wait(0.1):
            if cancel is not None and cancel.is_set():
                self._abandon(request_id, "cancelled by the user")
                raise KeyboardInterrupt
            if time.monotonic() > deadline:
                self._abandon(request_id, "timed out")
                raise MCPError(f"{method} timed out after {timeout:g}s")
        with self._lock:
            self._pending.pop(request_id, None)
        if pending.error is not None:
            raise pending.error
        return pending.result

    def _deliver(self, message: dict[str, Any], pending: _Pending) -> None:
        try:
            self.transport.send(message)
        except TransportError as e:
            pending.fail(MCPError(str(e)))
        except Exception as e:
            pending.fail(MCPError(f"{type(e).__name__}: {e}"))

    def _abandon(self, request_id: int, reason: str) -> None:
        with self._lock:
            self._pending.pop(request_id, None)
        try:
            self.notify("notifications/cancelled", {"requestId": request_id, "reason": reason})
        except Exception:
            pass

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        with self._lock:
            if self.closed_reason is not None:
                raise MCPError(f"not connected ({self.closed_reason})")
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.transport.send(message)

    def _receive(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if isinstance(method, str):
            if "id" in message:
                threading.Thread(target=self._answer, args=(message,), daemon=True).start()
            elif method.startswith("notifications/") and method.endswith("/list_changed"):
                kind = method[len("notifications/"):-len("/list_changed")]
                if kind in ("tools", "resources", "prompts"):
                    self.on_list_changed(kind)
            return
        if "id" not in message:
            return
        with self._lock:
            pending = self._pending.pop(message["id"], None)
        if pending is None:
            return
        error = message.get("error")
        if isinstance(error, dict):
            text = str(error.get("message") or "error")
            data = error.get("data")
            if isinstance(data, str) and data.strip():
                text += f": {data.strip()}"
            pending.fail(MCPError(text, error.get("code")))
        else:
            pending.resolve(message.get("result"))

    def _answer(self, message: dict[str, Any]) -> None:
        method = message["method"]
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "ping":
            reply["result"] = {}
        elif method == "roots/list":
            reply["result"] = {"roots": [{"uri": root.as_uri(), "name": root.name or str(root)} for root in self.roots]}
        else:
            reply["error"] = {"code": METHOD_NOT_FOUND, "message": f"RBH Code does not support {method}"}
        try:
            self.transport.send(reply)
        except Exception:
            pass


    def _paged(self, method: str, key: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor = None
        for _ in range(MAX_PAGES):
            result = self.request(method, {"cursor": cursor} if cursor else {}) or {}
            items += [i for i in result.get(key) or [] if isinstance(i, dict)]
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return items

    def list_tools(self) -> list[dict[str, Any]]:
        return self._paged("tools/list", "tools")

    def list_resources(self) -> list[dict[str, Any]]:
        return self._paged("resources/list", "resources")

    def list_resource_templates(self) -> list[dict[str, Any]]:
        return self._paged("resources/templates/list", "resourceTemplates")

    def list_prompts(self) -> list[dict[str, Any]]:
        return self._paged("prompts/list", "prompts")

    def call_tool(self, name: str, arguments: dict[str, Any], *, timeout: float,
                  cancel: threading.Event | None = None) -> dict[str, Any]:
        return self.request("tools/call", {"name": name, "arguments": arguments}, timeout=timeout, cancel=cancel) or {}

    def read_resource(self, uri: str, *, timeout: float, cancel: threading.Event | None = None) -> dict[str, Any]:
        return self.request("resources/read", {"uri": uri}, timeout=timeout, cancel=cancel) or {}

    def get_prompt(self, name: str, arguments: dict[str, str], *, timeout: float) -> dict[str, Any]:
        return self.request("prompts/get", {"name": name, "arguments": arguments}, timeout=timeout) or {}
