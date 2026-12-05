
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

from rbhcode.config import child_environ
from rbhcode.tools.base import ToolContext
from rbhcode.tools.shell import _kill, run_shell

MAX_LINES = 20
MAX_LINE_CHARS = 300
MAX_PARSE_BYTES = 2_000_000
RUFF_RULES = "E9,F63,F7,F82"

_ARGV_CHECKERS: dict[str, tuple[str, list[str]]] = {
    ".js": ("node --check", ["node", "--check", "{file}"]),
    ".mjs": ("node --check", ["node", "--check", "{file}"]),
    ".cjs": ("node --check", ["node", "--check", "{file}"]),
    ".sh": ("bash -n", ["bash", "-n", "{file}"]),
    ".bash": ("bash -n", ["bash", "-n", "{file}"]),
    ".go": ("gofmt", ["gofmt", "-e", "-l", "{file}"]),
    ".rb": ("ruby -c", ["ruby", "-c", "{file}"]),
    ".php": ("php -l", ["php", "-l", "{file}"]),
}


class _Outcome:

    def __init__(self, name: str, problems: list[str] | None = None, skipped: str | None = None,
                 counted: bool = True):
        self.counted = counted
        self.name = name
        self.problems = problems or []
        self.skipped = skipped


def _clip(lines: list[str]) -> list[str]:
    lines = [ln.rstrip()[:MAX_LINE_CHARS] for ln in lines
             if ln.strip() and not ln.lstrip().startswith("at ") and not ln.startswith("Node.js v")]
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES] + [f"... ({len(lines) - MAX_LINES} more)"]
    return lines


def _run_argv(argv: list[str], cwd: Path, timeout: float, cancel) -> tuple[int | None, str]:
    popen: dict = {"start_new_session": True} if os.name != "nt" else {}
    proc = subprocess.Popen(
        argv, cwd=cwd, env=child_environ(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, **popen
    )
    deadline = time.monotonic() + timeout
    try:
        while True:
            if time.monotonic() >= deadline:
                _kill(proc)
                proc.communicate()
                return None, ""
            try:
                out, _ = proc.communicate(timeout=0.2)
                return proc.returncode, out.decode("utf-8", errors="replace")
            except subprocess.TimeoutExpired:
                if cancel is not None and cancel.is_set():
                    raise KeyboardInterrupt
    except BaseException:
        _kill(proc)
        proc.wait()
        raise


def _python(path: Path, rel: str, ctx: ToolContext) -> _Outcome:
    if path.stat().st_size > MAX_PARSE_BYTES:
        return _Outcome("python syntax", skipped="file too large")
    try:
        ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=rel)
    except SyntaxError as e:
        where = f"{rel}:{e.lineno or '?'}:{e.offset or 0}"
        return _Outcome("python syntax", [f"{where}: {type(e).__name__}: {e.msg}"])
    except (ValueError, RecursionError) as e:
        return _Outcome("python syntax", [f"{rel}: {type(e).__name__}: {e}"])
    ruff = shutil.which("ruff")
    if ruff:
        code, out = _run_argv(
            [ruff, "check", "--no-cache", "--select", RUFF_RULES, "--output-format", "concise", rel],
            ctx.workspace, ctx.config.diagnostics_timeout, ctx.cancel,
        )
        if code == 1:
            lines = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith(("Found ", "[*]", "No fixes"))]
            if lines:
                return _Outcome("ruff", lines)
        return _Outcome("python syntax + ruff")
    return _Outcome("python syntax")


def _json(path: Path, rel: str, ctx: ToolContext) -> _Outcome:
    if path.stat().st_size > MAX_PARSE_BYTES:
        return _Outcome("json", skipped="file too large")
    try:
        json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError as e:
        return _Outcome("json", [f"{rel}:{e.lineno}:{e.colno}: {e.msg}"])
    return _Outcome("json")


def _toml(path: Path, rel: str, ctx: ToolContext) -> _Outcome:
    try:
        tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
    except tomllib.TOMLDecodeError as e:
        return _Outcome("toml", [f"{rel}: {e}"])
    return _Outcome("toml")


_INPROCESS = {".py": _python, ".json": _json, ".toml": _toml}


def _custom(command: str, rel: str, ctx: ToolContext) -> _Outcome:
    quoted = f'"{rel}"' if os.name == "nt" else "'" + rel.replace("'", "'\\''") + "'"
    cmd = command.replace("{file}", quoted)
    name = command.split()[0] if command.split() else "custom"
    result = run_shell(cmd, ctx.workspace, ctx.config.diagnostics_timeout, ctx.cancel)
    if result.timed_out:
        return _Outcome(name, skipped=f"timed out after {ctx.config.diagnostics_timeout}s")
    if result.exit_code == 0:
        return _Outcome(name)
    if result.exit_code in (126, 127):
        return _Outcome(name, skipped="command not found")
    return _Outcome(name, _clip(result.output.splitlines()) or [f"{name} exited with code {result.exit_code}"],
                    counted=False)


def _argv(ext: str, rel: str, ctx: ToolContext) -> _Outcome | None:
    name, template = _ARGV_CHECKERS[ext]
    exe = shutil.which(template[0])
    if exe is None:
        return None
    argv = [exe] + [rel if a == "{file}" else a for a in template[1:]]
    code, out = _run_argv(argv, ctx.workspace, ctx.config.diagnostics_timeout, ctx.cancel)
    if code is None:
        return _Outcome(name, skipped=f"timed out after {ctx.config.diagnostics_timeout}s")
    if code == 0:
        return _Outcome(name)
    return _Outcome(name, _clip(out.splitlines()) or [f"{name} exited with code {code}"], counted=False)


def check(path: Path, ctx: ToolContext) -> _Outcome | None:
    ext = path.suffix.lower()
    rel = ctx.rel(path)
    if rel.startswith("-"):
        rel = f"./{rel}"
    custom = ctx.config.diagnostics_commands.get(ext)
    if custom:
        return _custom(custom, rel, ctx)
    if ext in _INPROCESS:
        return _INPROCESS[ext](path, rel, ctx)
    if ext in _ARGV_CHECKERS:
        return _argv(ext, rel, ctx)
    return None


def run_diagnostics(path: Path, ctx: ToolContext) -> str | None:
    if not ctx.config.diagnostics or not path.is_file():
        return None
    try:
        outcome = check(path, ctx)
    except KeyboardInterrupt:
        raise
    except Exception:
        return None
    if outcome is None or outcome.skipped and not outcome.problems:
        return None
    rel = ctx.rel(path)
    if not outcome.problems:
        return f"Diagnostics ({outcome.name}): no problems in {rel}"
    if outcome.counted:
        count = len([p for p in outcome.problems if not p.startswith("... (")])
        head = f"{count} problem{'s' if count != 1 else ''} in {rel}"
    else:
        head = f"problems found in {rel}"
    body = "\n".join(f"  {p}" for p in outcome.problems)
    return (
        f"Diagnostics ({outcome.name}): {head}\n{body}\n"
        "Fix these before moving on."
    )
