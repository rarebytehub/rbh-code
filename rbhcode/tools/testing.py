
from __future__ import annotations

import json
import shlex
import shutil
from pathlib import Path
from typing import Any

from rbhcode.tools.base import Permission, Tool, ToolContext, ToolError
from rbhcode.tools.shell import run_shell

PY_MARKERS = ("pytest.ini", "pyproject.toml", "setup.py", "setup.cfg", "tox.ini", "conftest.py")


def _python(workspace: Path) -> str:
    for venv in (".venv", "venv", "env"):
        for rel in ("bin/python", "Scripts/python.exe"):
            if (workspace / venv / rel).is_file():
                return str(Path(venv) / rel)
    return "python3" if shutil.which("python3") else "python"


def _node_runner(workspace: Path) -> str:
    if (workspace / "pnpm-lock.yaml").exists():
        return "pnpm"
    if (workspace / "yarn.lock").exists():
        return "yarn"
    if (workspace / "bun.lockb").exists() or (workspace / "bun.lock").exists():
        return "bun"
    return "npm"


def detect_test_command(workspace: Path, configured: str | None, path: str | None, name_filter: str | None) -> str:
    q = shlex.quote
    for value in (path, name_filter):
        if value and value.lstrip().startswith("-"):
            raise ToolError("Test paths and filters must not start with '-'")
    if configured:
        return configured + (f" {q(path)}" if path else "")

    pkg = workspace / "package.json"
    if pkg.is_file():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
        except (OSError, json.JSONDecodeError):
            scripts = {}
        if "test" in scripts:
            cmd = f"{_node_runner(workspace)} test"
            return cmd + (f" -- {q(path)}" if path else "")

    if (workspace / "Cargo.toml").is_file():
        return "cargo test" + (f" {q(name_filter)}" if name_filter else "")

    if (workspace / "go.mod").is_file():
        cmd = f"go test {q(path) if path else './...'}"
        return cmd + (f" -run {q(name_filter)}" if name_filter else "")

    has_tests_dir = (workspace / "tests").is_dir() or (workspace / "test").is_dir()
    if any((workspace / m).exists() for m in PY_MARKERS) or has_tests_dir or any(workspace.glob("test_*.py")):
        cmd = f"{_python(workspace)} -m pytest -q"
        if path:
            cmd += f" {q(path)}"
        if name_filter:
            cmd += f" -k {q(name_filter)}"
        return cmd

    makefile = workspace / "Makefile"
    if makefile.is_file() and "\ntest:" in "\n" + makefile.read_text(encoding="utf-8", errors="replace"):
        return "make test"

    raise ToolError(
        "Could not detect a test framework. Set test_command in .rbhcode/config.toml "
        "or run tests with run_command."
    )


class RunTestsTool(Tool):
    name = "run_tests"
    description = (
        "Run the project's tests. Auto-detects pytest, npm/pnpm/yarn/bun, cargo, go test and make "
        "(or uses the configured test_command). Optionally limit to a path and/or a test-name filter."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Test file or directory (e.g. tests/test_api.py)"},
            "filter": {"type": "string", "description": "Test name filter (pytest -k, go -run, cargo test NAME)"},
        },
        "required": [],
    }
    permission = Permission.EXECUTE

    def summarize(self, args: dict[str, Any]) -> str:
        return " ".join(self.show_path(str(args[k])) if k == "path" else str(args[k])
                        for k in ("path", "filter") if args.get(k)) or "all tests"

    def command(self, ctx: ToolContext, args: dict[str, Any]) -> str | None:
        path = args.get("path")
        if path:
            ctx.resolve_path(path.split("::", 1)[0])
        return detect_test_command(ctx.workspace, ctx.config.test_command, path, args.get("filter"))

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        cmd = self.command(ctx, args)
        result = run_shell(cmd, ctx.workspace, timeout=max(ctx.config.shell_timeout, 300), cancel=ctx.cancel)
        if result.timed_out:
            verdict = "TIMED OUT"
        else:
            verdict = "PASSED" if result.exit_code == 0 else "FAILED"
        return f"$ {cmd}\nResult: {verdict}\n\n{result.format(ctx.config.max_output_chars)}"
