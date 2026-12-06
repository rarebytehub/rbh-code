
from __future__ import annotations

import atexit
import codecs
import os
import shutil
import signal
import subprocess
import threading
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rbhcode.config import child_environ

MAX_PROCESSES = 8
MAX_BUFFER = 1_000_000
STOP_GRACE = 3.0


# Child commands get a cleaned environment without API keys (unless expose_api_keys is on), so a command or a prompt injection cannot leak them.
def shell_env() -> dict[str, str]:
    env = child_environ()
    env.update({"GIT_PAGER": "cat", "PAGER": "cat", "GIT_TERMINAL_PROMPT": "0", "TERM": "dumb"})
    return env


def shell_popen_args(command: str) -> dict[str, Any]:
    if os.name == "nt":
        return {"args": command, "shell": True, "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"args": [shutil.which("bash") or "/bin/sh", "-c", command], "start_new_session": True}


def signal_group(proc: subprocess.Popen, sig: int) -> None:
    try:
        if os.name == "nt":
            proc.kill() if sig == getattr(signal, "SIGKILL", None) else proc.terminate()
        else:
            os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def stop_process(proc: subprocess.Popen, grace: float = STOP_GRACE) -> int | None:
    if (code := proc.poll()) is not None:
        return code
    signal_group(proc, signal.SIGTERM)
    try:
        return proc.wait(grace)
    except subprocess.TimeoutExpired:
        pass
    if (code := proc.poll()) is not None:
        return code
    signal_group(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
    try:
        return proc.wait(max(grace, 1.0))
    except subprocess.TimeoutExpired:
        return None


@dataclass(eq=False)
class BackgroundProcess:
    id: str
    command: str
    proc: subprocess.Popen
    started: float = field(default_factory=time.monotonic)
    stopped_by_user: bool = False
    _buffer: bytearray = field(default_factory=bytearray)
    _dropped: int = 0
    _read_to: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _changed: threading.Condition | None = None
    _eof: bool = False
    _decoder: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-8")("replace")
    )
    _reader: threading.Thread | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self._changed = threading.Condition(self._lock)
        self._reader = threading.Thread(target=self._pump, daemon=True, name=f"bg-{self.id}")
        self._reader.start()

    @property
    def pid(self) -> int:
        return self.proc.pid

    @property
    def exit_code(self) -> int | None:
        return self.proc.poll()

    @property
    def running(self) -> bool:
        return self.proc.poll() is None

    def _pump(self) -> None:
        stream = self.proc.stdout
        assert stream is not None
        try:
            while chunk := stream.read1(65536):
                with self._lock:
                    self._buffer += chunk
                    excess = len(self._buffer) - MAX_BUFFER
                    if excess > 0:
                        del self._buffer[:excess]
                        self._dropped += excess
                    self._changed.notify_all()
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except (OSError, ValueError):
                pass
            with self._lock:
                self._eof = True
                self._changed.notify_all()

    def read_new(self, wait: float = 0.0) -> tuple[str, int]:
        with self._lock:
            end = self._dropped + len(self._buffer)
            if wait > 0 and end == self._read_to and not self._eof:
                self._changed.wait(wait)
                end = self._dropped + len(self._buffer)
            start = max(self._read_to, self._dropped)
            lost = start - self._read_to
            if lost > 0:
                self._decoder.reset()
            data = bytes(self._buffer[start - self._dropped:])
            self._read_to = end
            text = self._decoder.decode(data, final=self._eof)
        return text, lost

    def wait_output(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        with self._lock:
            while not self._eof and (left := deadline - time.monotonic()) > 0:
                self._changed.wait(left)

    def status(self) -> str:
        code = self.exit_code
        age = time.monotonic() - self.started
        if code is None:
            return f"running · pid {self.pid} · {_age(age)}"
        if self.stopped_by_user:
            return f"stopped (exit code {code})"
        return f"exited with code {code}"


def _age(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes}m {seconds}s" if minutes < 60 else f"{minutes // 60}h {minutes % 60}m"


class ProcessManager:

    def __init__(self) -> None:
        self._procs: dict[str, BackgroundProcess] = {}
        self._lock = threading.Lock()
        self._counter = 0
        self.closed = False
        _MANAGERS.add(self)

    def start(self, command: str, cwd: Path) -> BackgroundProcess:
        with self._lock:
            if self.closed:
                raise RuntimeError("The session is ending; no new background processes.")
            running = [p for p in self._procs.values() if p.running]
            if len(running) >= MAX_PROCESSES:
                ids = ", ".join(p.id for p in running)
                raise RuntimeError(f"Too many background processes are running ({ids}). Stop one with stop(id) first.")
            self._counter += 1
            pid = f"bg{self._counter}"
            proc = subprocess.Popen(
                **shell_popen_args(command), cwd=cwd, env=shell_env(),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            bp = BackgroundProcess(pid, command, proc)
            self._procs[pid] = bp
            return bp

    def get(self, process_id: str) -> BackgroundProcess | None:
        with self._lock:
            return self._procs.get(process_id.strip())

    def all(self) -> list[BackgroundProcess]:
        with self._lock:
            return list(self._procs.values())

    def stop(self, process_id: str) -> BackgroundProcess | None:
        bp = self.get(process_id)
        if bp is None:
            return None
        if bp.running:
            bp.stopped_by_user = True
        stop_process(bp.proc)
        bp.wait_output(1.0)
        if bp._reader is not None and bp._reader is not threading.current_thread():
            bp._reader.join(0.2)
        return bp

    def close(self) -> None:
        with self._lock:
            self.closed = True
            procs = list(self._procs.values())
        for bp in procs:
            if bp.running:
                signal_group(bp.proc, signal.SIGTERM)
        deadline = time.monotonic() + STOP_GRACE
        need_kill: list[BackgroundProcess] = []
        for bp in procs:
            if not bp.running:
                continue
            try:
                bp.proc.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                need_kill.append(bp)
        for bp in need_kill:
            if bp.running:
                signal_group(bp.proc, getattr(signal, "SIGKILL", signal.SIGTERM))
        kill_deadline = time.monotonic() + max(STOP_GRACE, 1.0)
        for bp in need_kill:
            try:
                bp.proc.wait(max(0.0, kill_deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        join_deadline = time.monotonic() + 1.0
        for bp in procs:
            if bp._reader is not None and bp._reader is not threading.current_thread():
                bp._reader.join(max(0.0, join_deadline - time.monotonic()))


_MANAGERS: "weakref.WeakSet[ProcessManager]" = weakref.WeakSet()


def close_all() -> None:
    for manager in list(_MANAGERS):
        try:
            manager.close()
        except Exception:
            pass


atexit.register(close_all)
