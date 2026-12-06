
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import urljoin, urlsplit

import httpx

from rbhcode.config import MCPServerConfig, child_environ, expand_env
from rbhcode.tools.processes import stop_process

STDERR_TAIL = 4000


class TransportError(Exception):
    pass


class Transport(ABC):
    def __init__(self) -> None:
        self.on_message: Callable[[dict[str, Any]], None] = lambda message: None
        self.on_close: Callable[[str], None] = lambda reason: None
        self.protocol_version: str | None = None
        self.closed = False
        self._close_reported = False
        self._report_lock = threading.Lock()
        self._close_lock = threading.Lock()

    @abstractmethod
    def start(self) -> None: ...

    @abstractmethod
    def send(self, message: dict[str, Any]) -> None:
        pass

    def listen(self) -> None:
        pass

    @abstractmethod
    def close(self) -> None: ...

    def _dispatch(self, payload: Any) -> None:
        for message in payload if isinstance(payload, list) else [payload]:
            if isinstance(message, dict):
                try:
                    self.on_message(message)
                except Exception:
                    pass

    def _report_close(self, reason: str) -> None:
        with self._report_lock:
            if self._close_reported:
                return
            self._close_reported = True
        self.on_close(reason)


class StdioTransport(Transport):
    def __init__(self, config: MCPServerConfig, workspace: Path):
        super().__init__()
        self.config = config
        self.workspace = workspace
        self.proc: subprocess.Popen[bytes] | None = None
        self._write_lock = threading.Lock()
        self._stderr = ""
        self._out_thread: threading.Thread | None = None
        self._err_thread: threading.Thread | None = None

    def start(self) -> None:
        cfg = self.config
        command = expand_env(cfg.command or "")
        exe = shutil.which(command) or command
        env = child_environ({k: expand_env(v) for k, v in cfg.env.items()})
        cwd = Path(os.path.expanduser(expand_env(cfg.cwd))) if cfg.cwd else self.workspace
        if not cwd.is_absolute():
            cwd = self.workspace / cwd
        extra: dict[str, Any] = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                                 else {"start_new_session": True})
        with self._close_lock:
            if self.closed:
                raise TransportError("the connection is closed")
        try:
            proc = subprocess.Popen(
                [exe, *(expand_env(a) for a in cfg.args)], cwd=cwd, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **extra,
            )
        except OSError as e:
            raise TransportError(f"could not start '{command}': {e}") from e
        out_thread = threading.Thread(target=self._read, daemon=True, name=f"mcp-{cfg.name}-out")
        err_thread = threading.Thread(target=self._read_stderr, daemon=True, name=f"mcp-{cfg.name}-err")
        with self._close_lock:
            if self.closed:
                aborted = True
            else:
                self.proc = proc
                self._out_thread = out_thread
                self._err_thread = err_thread
                out_thread.start()
                err_thread.start()
                aborted = False
        if aborted:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except (OSError, ValueError):
                pass
            self._stop_proc(proc)
            for s in (proc.stdout, proc.stderr):
                if s:
                    try:
                        s.close()
                    except (OSError, ValueError):
                        pass
            raise TransportError("the connection is closed")

    def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        stdout = self.proc.stdout
        try:
            try:
                for raw in stdout:
                    line = raw.strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except ValueError:
                        continue
                    self._dispatch(payload)
            except (OSError, ValueError):
                pass
        finally:
            try:
                stdout.close()
            except OSError:
                pass
        if not self.closed:
            code = self.proc.poll()
            if code is None:
                try:
                    code = self.proc.wait(1)
                except subprocess.TimeoutExpired:
                    code = None
            detail = f" (exit code {code})" if code is not None else ""
            tail = self.stderr_tail()
            self._report_close(f"the server process ended{detail}" + (f": {tail}" if tail else ""))

    def _read_stderr(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        stderr = self.proc.stderr
        try:
            for raw in stderr:
                self._stderr = (self._stderr + raw.decode("utf-8", errors="replace"))[-STDERR_TAIL:]
        except (OSError, ValueError):
            pass
        finally:
            try:
                stderr.close()
            except OSError:
                pass

    def stderr_tail(self, lines: int = 6) -> str:
        return " | ".join(ln.strip() for ln in self._stderr.strip().splitlines()[-lines:] if ln.strip())

    def send(self, message: dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None or self.closed:
            raise TransportError("the server is not running")
        data = (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with self._write_lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (OSError, ValueError) as e:
                raise TransportError(f"the server process is gone ({e})") from e

    @staticmethod
    def _stop_proc(proc: subprocess.Popen[bytes]) -> None:
        try:
            proc.wait(1.0)
        except subprocess.TimeoutExpired:
            pass
        stop_process(proc, grace=2.0)

    def close(self) -> None:
        with self._close_lock:
            if self.closed:
                return
            self.closed = True
            proc = self.proc
            out_thread = self._out_thread
            err_thread = self._err_thread
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except (OSError, ValueError):
            pass
        if threading.current_thread() is out_thread:
            threading.Thread(
                target=self._stop_proc,
                args=(proc,),
                daemon=True,
                name=f"mcp-{self.config.name}-stop",
            ).start()
            return
        self._stop_proc(proc)
        if out_thread is not None:
            out_thread.join(0.2)
        elif proc.stdout:
            try:
                proc.stdout.close()
            except (OSError, ValueError):
                pass
        if err_thread is not None:
            err_thread.join(0.2)
        elif proc.stderr:
            try:
                proc.stderr.close()
            except (OSError, ValueError):
                pass


def iter_sse(lines: Iterable[str]) -> Iterator[tuple[str, str]]:
    event, data = "message", []
    for line in lines:
        if line == "":
            if data:
                yield event, "\n".join(data)
            event, data = "message", []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "event":
            event = value or "message"
        elif name == "data":
            data.append(value)
    if data:
        yield event, "\n".join(data)


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    default = {"http": 80, "https": 443}.get(parts.scheme)
    return parts.scheme, (parts.hostname or "").lower(), parts.port or default


def _http_client(config: MCPServerConfig, client: httpx.Client | None) -> httpx.Client:
    if client is not None:
        return client
    timeout = httpx.Timeout(config.tool_timeout + 15, connect=min(config.startup_timeout, 30))
    return httpx.Client(timeout=timeout, follow_redirects=True)


def _http_error(response: httpx.Response) -> TransportError:
    try:
        body = response.read().decode("utf-8", errors="replace").strip()
    except Exception:
        body = ""
    hint = " (check the token in 'headers')" if response.status_code in (401, 403) else ""
    return TransportError(f"HTTP {response.status_code}{hint}" + (f": {body[:300]}" if body else ""))


class HTTPTransport(Transport):

    def __init__(self, config: MCPServerConfig, client: httpx.Client | None = None):
        super().__init__()
        self.config = config
        self.url = expand_env(config.url or "")
        self.client = _http_client(config, client)
        self.session_id: str | None = None
        self._stop = threading.Event()

    def _headers(self, accept: str) -> dict[str, str]:
        headers = {"Accept": accept, **{k: expand_env(v) for k, v in self.config.headers.items()}}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        return headers

    def start(self) -> None:
        pass

    def send(self, message: dict[str, Any]) -> None:
        if self.closed:
            raise TransportError("the connection is closed")
        session_ended = False
        try:
            with self.client.stream("POST", self.url, json=message,
                                    headers=self._headers("application/json, text/event-stream")) as r:
                if sid := r.headers.get("mcp-session-id"):
                    self.session_id = sid
                if r.status_code == 404 and self.session_id and message.get("method") != "initialize":
                    self.session_id = None
                    session_ended = True
                elif r.status_code >= 400:
                    raise _http_error(r)
                else:
                    kind = r.headers.get("content-type", "")
                    if r.status_code == 202 or "id" not in message:
                        r.read()
                    elif "text/event-stream" in kind:
                        for _event, data in iter_sse(r.iter_lines()):
                            if self.closed:
                                break
                            if data.strip():
                                self._dispatch(json.loads(data))
                    elif "json" in kind:
                        body = r.read()
                        if body.strip():
                            self._dispatch(json.loads(body))
        except httpx.HTTPError as e:
            raise TransportError(f"cannot reach {self.url}: {e}") from e
        except ValueError as e:
            raise TransportError(f"the server sent something that is not JSON ({e})") from e
        except RuntimeError as e:
            if self.closed:
                raise TransportError("the connection is closed") from e
            raise
        if session_ended:
            self._report_close("the server ended the session (HTTP 404); use /mcp reconnect")
            raise TransportError("the server ended the session")

    def listen(self) -> None:
        if self.closed:
            return
        threading.Thread(target=self._listen, daemon=True, name=f"mcp-{self.config.name}-get").start()

    def _listen(self) -> None:
        failures = 0
        while not self.closed and not self._stop.is_set() and failures < 3:
            try:
                with self.client.stream("GET", self.url, headers=self._headers("text/event-stream"),
                                        timeout=httpx.Timeout(None, connect=15)) as r:
                    if r.status_code in (404, 405) or r.status_code >= 400:
                        return
                    for _event, data in iter_sse(r.iter_lines()):
                        if self.closed or self._stop.is_set():
                            return
                        if data.strip():
                            self._dispatch(json.loads(data))
                failures = 0
            except (httpx.HTTPError, ValueError):
                failures += 1
            except RuntimeError:
                return
            if not self.closed and not self._stop.is_set():
                self._stop.wait(1.0 + failures)

    def close(self) -> None:
        with self._close_lock:
            if self.closed:
                return
            self.closed = True
            self._stop.set()
            headers = self._headers("application/json") if self.session_id else None
            self.session_id = None
        if headers is not None:
            try:
                self.client.delete(self.url, headers=headers, timeout=5)
            except (httpx.HTTPError, RuntimeError):
                pass
        try:
            self.client.close()
        except Exception:
            pass


class SSETransport(Transport):

    def __init__(self, config: MCPServerConfig, client: httpx.Client | None = None):
        super().__init__()
        self.config = config
        self.url = expand_env(config.url or "")
        self.client = _http_client(config, client)
        self.endpoint: str | None = None
        self._ready = threading.Event()
        self._error = ""

    def _headers(self, accept: str) -> dict[str, str]:
        return {"Accept": accept, **{k: expand_env(v) for k, v in self.config.headers.items()}}

    def start(self) -> None:
        threading.Thread(target=self._stream, daemon=True, name=f"mcp-{self.config.name}-sse").start()
        if not self._ready.wait(self.config.startup_timeout):
            raise TransportError(f"no endpoint announced by {self.url} within {self.config.startup_timeout:g}s")
        if not self.endpoint:
            raise TransportError(self._error or f"{self.url} closed the stream")

    def _stream(self) -> None:
        if self.closed:
            self._ready.set()
            return
        reason = "the server closed the event stream"
        try:
            with self.client.stream("GET", self.url, headers=self._headers("text/event-stream"),
                                    timeout=httpx.Timeout(None, connect=min(self.config.startup_timeout, 30))) as r:
                if r.status_code >= 400:
                    raise _http_error(r)
                for event, data in iter_sse(r.iter_lines()):
                    if self.closed:
                        break
                    if event == "endpoint":
                        endpoint = urljoin(self.url, data.strip())
                        if _origin(endpoint) != _origin(self.url):
                            self._error = f"{self.url} announced an endpoint on a different server; refused"
                            raise TransportError(self._error)
                        self.endpoint = endpoint
                        self._ready.set()
                    elif data.strip():
                        try:
                            self._dispatch(json.loads(data))
                        except ValueError:
                            continue
        except (httpx.HTTPError, TransportError) as e:
            reason = str(e) or type(e).__name__
            self._error = f"cannot reach {self.url}: {reason}"
        except RuntimeError as e:
            if not self.closed:
                reason = str(e) or type(e).__name__
                self._error = f"cannot reach {self.url}: {reason}"
        finally:
            self._ready.set()
            if not self.closed:
                self._report_close(reason)

    def send(self, message: dict[str, Any]) -> None:
        if self.closed or not self.endpoint:
            raise TransportError("the connection is closed")
        try:
            r = self.client.post(self.endpoint, json=message, headers=self._headers("application/json"))
        except httpx.HTTPError as e:
            raise TransportError(f"cannot reach {self.endpoint}: {e}") from e
        except RuntimeError as e:
            if self.closed:
                raise TransportError("the connection is closed") from e
            raise
        if r.status_code >= 400:
            raise _http_error(r)

    def close(self) -> None:
        with self._close_lock:
            if self.closed:
                return
            self.closed = True
            self._ready.set()
        try:
            self.client.close()
        except Exception:
            pass


def make_transport(config: MCPServerConfig, workspace: Path, client: httpx.Client | None = None) -> Transport:
    if config.transport == "stdio":
        return StdioTransport(config, workspace)
    if config.transport == "sse":
        return SSETransport(config, client)
    return HTTPTransport(config, client)
