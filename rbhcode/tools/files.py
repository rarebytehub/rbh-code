
from __future__ import annotations

import difflib
import os
from pathlib import Path
from typing import Any

from rbhcode.attachments import sniff_image
from rbhcode.tools.base import IGNORED_DIRS, Permission, Tool, ToolContext, ToolError

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_LINE_CHARS = 2000


def _read_text(path: Path) -> str:
    if not path.exists():
        raise ToolError(f"File not found: {path}")
    if path.is_dir():
        raise ToolError(f"{path} is a directory; use list_dir instead")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ToolError(f"{path} is too large ({path.stat().st_size} bytes)")
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        if sniff_image(data[:64]):
            raise ToolError(f"{path} is an image, not text. The view_image tool opens images when the model can read them.")
        raise ToolError(f"{path} appears to be a binary file")
    return data.decode("utf-8", errors="replace")


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(content)


def unified_diff(old: str, new: str, name: str, max_lines: int = 400) -> str:
    lines = list(
        difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True), f"a/{name}", f"b/{name}"
        )
    )
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"\n... ({len(lines) - max_lines} more diff lines)\n"]
    return "".join(line if line.endswith("\n") else line + "\n" for line in lines)


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "Read a text file from the workspace. Returns lines prefixed with line numbers "
        "(the number and tab are not part of the file). Reads up to 2000 lines by default; "
        "use offset/limit for large files. Always read a file before editing it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path, relative to the workspace or absolute"},
            "offset": {"type": "integer", "description": "1-based line to start from (default 1)"},
            "limit": {"type": "integer", "description": "Maximum number of lines to return (default 2000)"},
        },
        "required": ["path"],
    }

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        path = ctx.resolve_path(args["path"])
        text = _read_text(path)
        ctx.mark_read(path)
        lines = text.splitlines()
        if not lines:
            return "(empty file)"
        offset = max(1, args.get("offset", 1))
        limit = max(1, args.get("limit", 2000))
        if offset > len(lines):
            raise ToolError(f"offset {offset} is beyond the end of the file ({len(lines)} lines)")
        chunk = lines[offset - 1 : offset - 1 + limit]
        out = []
        for n, line in enumerate(chunk, start=offset):
            if len(line) > MAX_LINE_CHARS:
                line = line[:MAX_LINE_CHARS] + " ... [line truncated]"
            out.append(f"{n:>6}\t{line}")
        end = offset + len(chunk) - 1
        if offset > 1 or end < len(lines):
            out.append(f"\n(Showing lines {offset}-{end} of {len(lines)}. Use offset to read more.)")
        return "\n".join(out)


class WriteFileTool(Tool):
    name = "write_file"
    description = (
        "Create a new file or completely overwrite an existing one. Parent directories are created. "
        "Prefer edit_file for changing existing files. An existing file must be read first. "
        "Write the arguments in this order: path first, then content."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path, relative to the workspace or absolute"},
            "content": {"type": "string", "description": "Full file content"},
        },
        "required": ["path", "content"],
    }
    permission = Permission.WRITE

    def preview(self, ctx: ToolContext, args: dict[str, Any]) -> str | None:
        try:
            path = ctx.resolve_path(args["path"], for_write=True)
            old = _read_text(path) if path.exists() else ""
        except ToolError:
            return None
        return unified_diff(old, args["content"], ctx.rel(path))

    def touched_paths(self, ctx: ToolContext, args: dict[str, Any]) -> list[Path]:
        return [ctx.resolve_path(args["path"], for_write=True)]

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        path = ctx.resolve_path(args["path"], for_write=True)
        if path.is_dir():
            raise ToolError(f"{ctx.rel(path)} is a directory")
        existed = path.exists()
        if existed:
            ctx.require_fresh(path)
        ctx.history.record(path)
        _write_text(path, args["content"])
        ctx.mark_read(path)
        return f"{'Updated' if existed else 'Created'} {ctx.rel(path)}"


# Edits must match exactly once. This forces the model to give enough context and avoids changing the wrong place.
def apply_edit(content: str, old: str, new: str, replace_all: bool) -> tuple[str, int]:
    if old == new:
        raise ToolError("old_string and new_string are identical")
    if not old:
        raise ToolError("old_string must not be empty (use write_file to create files)")
    if "\r\n" in content and "\r\n" not in old:
        old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
    count = content.count(old)
    if count == 0:
        raise ToolError(
            "old_string was not found in the file. It must match exactly, including whitespace "
            "and indentation. Re-read the file and try again."
        )
    if count > 1 and not replace_all:
        raise ToolError(
            f"old_string appears {count} times. Include more surrounding context to make it unique, "
            "or set replace_all=true."
        )
    return content.replace(old, new) if replace_all else content.replace(old, new, 1), count


class EditFileTool(Tool):
    name = "edit_file"
    description = (
        "Edit a file by replacing an exact string. old_string must match the file exactly "
        "(including indentation) and be unique unless replace_all is true. Include enough "
        "surrounding lines to make it unique. Do not include line-number prefixes from read_file. "
        "Write the arguments in this order: path first, then old_string, then new_string."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path"},
            "old_string": {"type": "string", "description": "Exact text to replace"},
            "new_string": {"type": "string", "description": "Replacement text"},
            "replace_all": {"type": "boolean", "description": "Replace every occurrence (default false)"},
        },
        "required": ["path", "old_string", "new_string"],
    }
    permission = Permission.WRITE

    def preview(self, ctx: ToolContext, args: dict[str, Any]) -> str | None:
        try:
            path = ctx.resolve_path(args["path"], for_write=True)
            old = _read_text(path)
            new, _ = apply_edit(old, args["old_string"], args["new_string"], args.get("replace_all", False))
        except ToolError:
            return None
        return unified_diff(old, new, ctx.rel(path))

    def touched_paths(self, ctx: ToolContext, args: dict[str, Any]) -> list[Path]:
        return [ctx.resolve_path(args["path"], for_write=True)]

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        path = ctx.resolve_path(args["path"], for_write=True)
        content = _read_text(path)
        ctx.require_fresh(path)
        new, count = apply_edit(content, args["old_string"], args["new_string"], args.get("replace_all", False))
        ctx.history.record(path)
        _write_text(path, new)
        ctx.mark_read(path)
        replaced = count if args.get("replace_all") else 1
        return f"Edited {ctx.rel(path)} ({replaced} replacement{'s' if replaced != 1 else ''})"


class ListDirTool(Tool):
    name = "list_dir"
    description = (
        "List files and directories as a tree. Common build/dependency folders "
        "(node_modules, .git, .venv, ...) are skipped."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Directory (default: workspace root)"},
            "depth": {"type": "integer", "description": "Recursion depth, 1-5 (default 2)"},
        },
        "required": [],
    }
    MAX_ENTRIES = 500

    def summarize(self, args: dict[str, Any]) -> str:
        return self.show_path(args.get("path", "."))

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        root = ctx.resolve_path(args.get("path") or ".")
        if not root.is_dir():
            raise ToolError(f"Not a directory: {args.get('path')}")
        depth = min(max(1, args.get("depth", 2)), 5)
        lines: list[str] = [f"{ctx.rel(root)}/"]
        count = 0

        def walk(d: Path, level: int) -> None:
            nonlocal count
            try:
                entries = sorted(os.scandir(d), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
            except OSError as e:
                lines.append(f"{'  ' * level}[error: {e.strerror}]")
                return
            for entry in entries:
                if count >= self.MAX_ENTRIES:
                    return
                is_dir = entry.is_dir(follow_symlinks=False)
                if is_dir and entry.name in IGNORED_DIRS:
                    continue
                count += 1
                lines.append(f"{'  ' * level}{entry.name}{'/' if is_dir else ''}")
                if is_dir and level < depth:
                    walk(Path(entry.path), level + 1)

        walk(root, 1)
        if count >= self.MAX_ENTRIES:
            lines.append(f"... (stopped after {self.MAX_ENTRIES} entries; list a subdirectory)")
        return "\n".join(lines)
