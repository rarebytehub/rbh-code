
from __future__ import annotations

import shlex
import subprocess
from typing import Any

from rbhcode.config import child_environ
from rbhcode.tools.base import Permission, Tool, ToolContext, ToolError, truncate


def git(ctx: ToolContext, *args: str, check: bool = True) -> str:
    try:
        proc = subprocess.run(
            ["git", "--no-pager", "-c", "core.fsmonitor=false", "-c", "diff.external=", *args],
            cwd=ctx.workspace, capture_output=True, timeout=60,
            env=child_environ({"GIT_TERMINAL_PROMPT": "0"}),
        )
    except FileNotFoundError:
        raise ToolError("git is not installed")
    except subprocess.TimeoutExpired:
        raise ToolError(f"git {args[0]} timed out")
    out = (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip()
    if check and proc.returncode != 0:
        if "not a git repository" in out.lower():
            raise ToolError("The workspace is not a git repository")
        raise ToolError(f"git {' '.join(args)} failed:\n{out}")
    return out


class GitStatusTool(Tool):
    name = "git_status"
    description = "Show the current branch and working tree status (staged, unstaged, untracked files)."
    parameters = {"type": "object", "properties": {}, "required": []}

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        return git(ctx, "status", "--short", "--branch") or "(clean)"


class GitDiffTool(Tool):
    name = "git_diff"
    description = "Show changes in the working tree (or staged changes), optionally limited to a path or vs a ref."
    parameters = {
        "type": "object",
        "properties": {
            "staged": {"type": "boolean", "description": "Show staged changes instead of unstaged"},
            "ref": {"type": "string", "description": "Compare against this commit/branch (e.g. HEAD~1, main)"},
            "path": {"type": "string", "description": "Limit to this file or directory"},
        },
        "required": [],
    }

    def summarize(self, args: dict[str, Any]) -> str:
        return " ".join(str(v) for v in args.values())

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        cmd = ["diff", "--no-ext-diff", "--no-textconv"]
        if args.get("staged"):
            cmd.append("--cached")
        if args.get("ref"):
            ref = args["ref"]
            if ref.startswith("-"):
                raise ToolError("Invalid ref")
            cmd.append(ref)
        cmd.append("--")
        if args.get("path"):
            cmd.append(str(ctx.resolve_path(args["path"])))
        out = git(ctx, *cmd)
        return truncate(out, ctx.config.max_output_chars) if out else "(no changes)"


class GitLogTool(Tool):
    name = "git_log"
    description = "Show recent commits (hash, author, date, subject), optionally for a path."
    parameters = {
        "type": "object",
        "properties": {
            "count": {"type": "integer", "description": "Number of commits (default 10, max 100)"},
            "path": {"type": "string", "description": "Only commits touching this path"},
        },
        "required": [],
    }

    def summarize(self, args: dict[str, Any]) -> str:
        return self.show_path(args.get("path", ""))

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        n = min(max(1, args.get("count", 10)), 100)
        cmd = ["log", f"-n{n}", "--pretty=format:%h %ad %an: %s", "--date=short", "--"]
        if args.get("path"):
            cmd.append(str(ctx.resolve_path(args["path"])))
        return git(ctx, *cmd) or "(no commits)"


class GitCommitTool(Tool):
    name = "git_commit"
    description = (
        "Stage files and create a commit. Pass 'files' to stage specific paths, or all=true to stage "
        "every change (including untracked files). Only commit when the user asks. Never pushes."
    )
    parameters = {
        "type": "object",
        "properties": {
            "message": {"type": "string", "description": "Commit message"},
            "files": {"type": "array", "items": {"type": "string"}, "description": "Paths to stage"},
            "all": {"type": "boolean", "description": "Stage all changes before committing"},
        },
        "required": ["message"],
    }
    permission = Permission.EXECUTE

    def _paths(self, ctx: ToolContext, args: dict[str, Any]) -> list[str]:
        return [str(ctx.resolve_path(str(f))) for f in args.get("files") or []]

    def command(self, ctx: ToolContext, args: dict[str, Any]) -> str | None:
        parts = []
        if args.get("all"):
            parts.append("git add -A")
        elif args.get("files"):
            parts.append("git add -- " + " ".join(shlex.quote(ctx.rel(ctx.resolve_path(p))) for p in args["files"]))
        parts.append(f"git commit -m {shlex.quote(args['message'])}")
        return " && ".join(parts)

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        if not args["message"].strip():
            raise ToolError("Commit message must not be empty")
        if args.get("all"):
            git(ctx, "add", "-A")
        elif args.get("files"):
            git(ctx, "add", "--", *self._paths(ctx, args))
        if not git(ctx, "diff", "--cached", "--name-only"):
            raise ToolError("Nothing staged to commit")
        return git(ctx, "commit", "-m", args["message"])
