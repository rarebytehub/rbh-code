
from __future__ import annotations

import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rbhcode.tools.base import Permission, Tool, ToolContext, ToolError, truncate
from rbhcode.tools.processes import BackgroundProcess, shell_env, shell_popen_args, signal_group

MAX_TIMEOUT = 600
STARTUP_WAIT = 2.0
MAX_WAIT = 60
READ_LIMIT = 16_000


@dataclass
class ShellResult:
    exit_code: int | None
    output: str
    timed_out: bool = False

    def format(self, limit: int) -> str:
        body = truncate(self.output.rstrip(), limit) or "(no output)"
        status = "[timed out - process killed]" if self.timed_out else f"[exit code: {self.exit_code}]"
        return f"{body}\n{status}"


def _kill(proc: subprocess.Popen[bytes]) -> None:
    signal_group(proc, getattr(signal, "SIGKILL", signal.SIGTERM))


# Runs a command in its own process group, so a timeout or cancel kills every child process too.
# stdin is closed so interactive programs cannot hang the agent.
def run_shell(command: str, cwd: Path, timeout: float, cancel: threading.Event | None = None) -> ShellResult:
    proc = subprocess.Popen(
        **shell_popen_args(command), cwd=cwd, env=shell_env(),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    chunks: list[bytes] = []

    def pump() -> None:
        try:
            while data := proc.stdout.read1(65536):
                chunks.append(data)
        except (OSError, ValueError):
            pass

    reader = threading.Thread(target=pump, daemon=True, name="run-shell-reader")
    reader.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while proc.poll() is None:
            if time.monotonic() >= deadline:
                timed_out = True
                break
            if cancel is not None and cancel.is_set():
                raise KeyboardInterrupt
            time.sleep(0.05)
        if not timed_out:
            # Wait only briefly for output: a child left behind can keep the pipe open.
            reader.join(1.0)
    except BaseException:
        _kill(proc)
        proc.wait()
        raise
    _kill(proc)
    proc.wait()
    # Never wait without a limit.
    reader.join(1.0)
    return ShellResult(
        None if timed_out else proc.returncode,
        b"".join(chunks).decode("utf-8", errors="replace"),
        timed_out=timed_out,
    )


class RunCommandTool(Tool):
    name = "run_command"
    description = (
        "Run a shell command in the workspace root (bash on Unix) and return its combined output and "
        "exit code. Each call starts a fresh shell, so use 'cd dir && cmd' for other directories. "
        "stdin is closed: never run interactive programs or editors. "
        "For servers, watchers and other long-running commands set background: true: the call returns at "
        "once with an id; then use read_output(id) to see new output and stop(id) when done. Background "
        "processes are stopped automatically when the session ends. "
        "Prefer dedicated tools for reading, searching and editing files. If a command may print a lot "
        "(test suites, builds, installs, logs), redirect its output to a temp file and print only the exit "
        "code and the last lines, e.g. log=$(mktemp); CMD >\"$log\" 2>&1; echo \"exit: $?\"; tail -n 30 \"$log\"."
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The command to execute"},
            "timeout": {"type": "integer", "description": f"Timeout in seconds (max {MAX_TIMEOUT}); not used with background"},
            "background": {"type": "boolean", "description": "Run in the background (servers, watchers) and return an id at once"},
        },
        "required": ["command"],
    }
    permission = Permission.EXECUTE

    def command(self, ctx: ToolContext, args: dict[str, Any]) -> str | None:
        return args["command"]

    def summarize(self, args: dict[str, Any]) -> str:
        summary = super().summarize(args)
        return f"{summary}  (background)" if args.get("background") else summary

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        if args.get("background"):
            return self._start_background(ctx, args["command"])
        timeout = min(max(1, args.get("timeout") or ctx.config.shell_timeout), MAX_TIMEOUT)
        result = run_shell(args["command"], ctx.workspace, timeout, ctx.cancel)
        return result.format(ctx.config.max_output_chars)

    def _start_background(self, ctx: ToolContext, command: str) -> str:
        try:
            bp = ctx.processes.start(command, ctx.workspace)
        except RuntimeError as e:
            raise ToolError(str(e)) from e
        deadline = time.monotonic() + STARTUP_WAIT
        while bp.running and time.monotonic() < deadline:
            if ctx.cancel is not None and ctx.cancel.is_set():
                ctx.processes.stop(bp.id)
                raise KeyboardInterrupt
            time.sleep(0.05)
        if not bp.running:
            bp.wait_output(1.0)
        output, lost = bp.read_new()
        head = f"Background process {bp.id} ({bp.status()}): {command}"
        if not bp.running:
            head = f"Background process {bp.id} already {bp.status()}: {command}"
        tail = ("Use read_output(\"{id}\") for new output and stop(\"{id}\") to end it; it is stopped automatically "
                "when the session ends.").format(id=bp.id) if bp.running else ""
        return "\n".join(p for p in (head, _shown_output(output, lost, "Output so far"), tail) if p)


def _shown_output(text: str, lost: int, label: str = "New output") -> str:
    notes = []
    if lost:
        notes.append(f"{lost} earlier bytes were dropped (buffer limit)")
    if len(text) > READ_LIMIT:
        notes.append(f"{len(text) - READ_LIMIT} older characters skipped")
        text = text[-READ_LIMIT:]
    text = text.rstrip()
    if not text:
        return f"{label}: (none)"
    note = f" [{'; '.join(notes)}]" if notes else ""
    return f"{label}{note}:\n{text}"


def _lookup(ctx: ToolContext, process_id: str) -> BackgroundProcess:
    bp = ctx.processes.get(process_id)
    if bp is None:
        known = ", ".join(f"{p.id} ({p.status()})" for p in ctx.processes.all())
        raise ToolError(f"No background process '{process_id}'. " + (f"Known: {known}" if known else
                        "None were started; use run_command with background: true."))
    return bp


class ReadOutputTool(Tool):
    name = "read_output"
    description = (
        "Read the new output of a background process started with run_command(background: true), and whether "
        "it is still running. Each call returns only what arrived since the previous read. Use `wait` to give a "
        "server time to start or a build time to progress (returns as soon as new output arrives)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The process id returned by run_command, e.g. bg1"},
            "wait": {"type": "integer", "description": f"Seconds to wait for new output (0-{MAX_WAIT}, default 0)"},
        },
        "required": ["id"],
    }
    permission = Permission.READ

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        bp = _lookup(ctx, args["id"])
        deadline = time.monotonic() + min(max(0, args.get("wait") or 0), MAX_WAIT)
        output, lost = bp.read_new()
        while not output and bp.running and (left := deadline - time.monotonic()) > 0:
            if ctx.cancel is not None and ctx.cancel.is_set():
                raise KeyboardInterrupt
            output, more = bp.read_new(min(0.5, left))
            lost += more
        if not bp.running:
            bp.wait_output(0.5)
            rest, more = bp.read_new()
            output, lost = output + rest, lost + more
        return f"Process {bp.id}: {bp.status()}\n{_shown_output(output, lost)}"


class StopTool(Tool):
    name = "stop"
    description = (
        "Stop a background process started with run_command(background: true), together with everything it "
        "started. Returns its last unread output and exit code."
    )
    parameters = {
        "type": "object",
        "properties": {"id": {"type": "string", "description": "The process id returned by run_command, e.g. bg1"}},
        "required": ["id"],
    }
    # Only ends a process the agent itself started.
    permission = Permission.READ
    parallel_safe = False

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        bp = _lookup(ctx, args["id"])
        was_running = bp.running
        ctx.processes.stop(bp.id)
        output, lost = bp.read_new()
        head = f"Stopped {bp.id} ({bp.status()})" if was_running else f"Process {bp.id} had already {bp.status()}"
        return f"{head}\n{_shown_output(output, lost, 'Last output')}"
