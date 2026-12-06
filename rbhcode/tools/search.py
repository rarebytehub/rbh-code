
from __future__ import annotations

import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from rbhcode.tools.base import IGNORED_DIRS, Tool, ToolContext, ToolError

MAX_GREP_FILE_BYTES = 2 * 1024 * 1024


def _inside(path: Path, boundary: Path) -> bool:
    try:
        return path.resolve().is_relative_to(boundary)
    except (OSError, RuntimeError, ValueError):
        return False


def _fence(ctx: ToolContext, root: Path) -> Path:
    return ctx.workspace if root.is_relative_to(ctx.workspace) else root


def iter_files(root: Path, boundary: Path | None = None) -> Iterator[Path]:
    fence = (boundary or root).resolve()
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root, capture_output=True, timeout=30,
        )
        if proc.returncode == 0:
            for rel in proc.stdout.decode("utf-8", errors="replace").split("\0"):
                if rel:
                    p = root / rel
                    if p.is_file() and _inside(p, fence):
                        yield p
            return
    except (OSError, subprocess.TimeoutExpired):
        pass
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.is_file() and _inside(p, fence):
                yield p


@lru_cache(maxsize=128)
def glob_to_regex(pattern: str) -> re.Pattern[str]:
    i, out, n = 0, [], len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i : i + 3] == "**/":
                out.append("(?:.*/)?")
                i += 3
                continue
            if pattern[i : i + 2] == "**":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pattern.find("]", i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                body = pattern[i + 1 : j].replace("\\", "\\\\")
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = j
        elif c == "{":
            j = pattern.find("}", i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                alts = pattern[i + 1 : j].split(",")
                out.append("(?:" + "|".join(glob_to_regex(a).pattern[:-2] for a in alts) + ")")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    try:
        return re.compile("".join(out) + r"\Z")
    except re.error as e:
        raise ToolError(f"Invalid glob pattern {pattern!r}: {e}") from e


def glob_match(rel_path: str, pattern: str) -> bool:
    target = rel_path if "/" in pattern else rel_path.rsplit("/", 1)[-1]
    return glob_to_regex(pattern).match(target) is not None


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


class GlobTool(Tool):
    name = "glob"
    description = (
        "Find files by name pattern, e.g. '**/*.py', 'src/**/*.ts', '*.{js,jsx}'. Patterns without "
        "'/' match file names at any depth. Respects .gitignore. Results sorted by most recently modified."
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Glob pattern"},
            "path": {"type": "string", "description": "Directory to search (default: workspace root)"},
        },
        "required": ["pattern"],
    }
    MAX_RESULTS = 200

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        root = ctx.resolve_path(args.get("path") or ".")
        if not root.is_dir():
            raise ToolError(f"Not a directory: {args.get('path')}")
        pattern = args["pattern"].removeprefix("./")
        glob_to_regex(pattern)
        matches = [p for p in iter_files(root, _fence(ctx, root)) if glob_match(p.relative_to(root).as_posix(), pattern)]
        if not matches:
            return "No files found."
        matches.sort(key=_mtime, reverse=True)
        lines = [ctx.rel(p) for p in matches[: self.MAX_RESULTS]]
        if len(matches) > self.MAX_RESULTS:
            lines.append(f"... ({len(matches) - self.MAX_RESULTS} more; narrow the pattern)")
        return "\n".join(lines)


class GrepTool(Tool):
    name = "grep"
    description = (
        "Search file contents with a regular expression (Python syntax). Returns 'path:line: text' "
        "matches. Use 'include' to filter files by glob, e.g. '*.py'. Respects .gitignore."
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Regular expression"},
            "path": {"type": "string", "description": "File or directory to search (default: workspace root)"},
            "include": {"type": "string", "description": "Glob filter for file names, e.g. '*.py'"},
            "ignore_case": {"type": "boolean", "description": "Case-insensitive search"},
            "files_only": {"type": "boolean", "description": "Only list matching file paths"},
            "max_results": {"type": "integer", "description": "Maximum matches (default 100)"},
        },
        "required": ["pattern"],
    }

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            regex = re.compile(args["pattern"], re.IGNORECASE if args.get("ignore_case") else 0)
        except re.error as e:
            raise ToolError(f"Invalid regular expression: {e}")
        include = args.get("include")
        if include:
            glob_to_regex(include)
        root = ctx.resolve_path(args.get("path") or ".")
        if not root.exists():
            raise ToolError(f"Path not found: {args.get('path') or '.'}")
        if not root.is_file() and not root.is_dir():
            raise ToolError(f"Not a regular file or directory: {args.get('path') or '.'}")
        limit = min(max(1, args.get("max_results", 100)), 1000)
        files = [root] if root.is_file() else iter_files(root, _fence(ctx, root))

        results: list[str] = []
        truncated = False
        for path in files:
            if include and not glob_match(path.relative_to(root).as_posix() if path != root else path.name, include):
                continue
            try:
                if path.stat().st_size > MAX_GREP_FILE_BYTES:
                    continue
                data = path.read_bytes()
            except OSError:
                continue
            if b"\0" in data[:8192]:
                continue
            text = data.decode("utf-8", errors="replace")
            for lineno, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    if len(results) >= limit:
                        truncated = True
                        break
                    if args.get("files_only"):
                        results.append(ctx.rel(path))
                        break
                    snippet = line.strip()
                    if len(snippet) > 300:
                        snippet = snippet[:300] + "..."
                    results.append(f"{ctx.rel(path)}:{lineno}: {snippet}")
            if truncated:
                break
        if not results:
            return "No matches found."
        if truncated:
            results.append(f"... (stopped at {limit} results; refine the pattern or path)")
        return "\n".join(results)
