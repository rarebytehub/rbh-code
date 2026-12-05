
from __future__ import annotations

import glob
import os
import re
import shlex
from pathlib import Path
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from rbhcode.tools.base import Permission, Tool, ToolContext, ToolError


class Decision(Enum):
    ALLOW = "allow"
    ALLOW_ALWAYS = "allow_always"
    DENY = "deny"


@dataclass
class ApprovalRequest:
    tool: Tool
    args: dict[str, Any]
    summary: str
    command: str | None
    preview: str | None
    dangerous: bool
    remember_label: str | None


@dataclass
class Verdict:
    allowed: bool
    reason: str = ""
    feedback: str | None = None
    user_denied: bool = False
    decision: str | None = None
    detail: str | None = None


Approver = Callable[[ApprovalRequest], tuple[Decision, str | None]]

# Commands that are always refused in every mode, even in auto mode. These can destroy the machine.
_BLOCKED = [
    (re.compile(r"\brm\s+(-[^\s]*\s+)*-[^\s]*[rRf][^\s]*\s+(-[^\s]*\s+)*(/|/\*|~|~/|\$HOME|\$\{HOME\})/?(\s|$|[;&|])"),
     "recursive delete of the root or home directory"),
    (re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;?\s*:"), "fork bomb"),
    (re.compile(r"\bmkfs(\.\w+)?\b"), "filesystem formatting"),
    (re.compile(r"\bdd\b.*\bof=/dev/(sd|hd|nvme|disk|mmcblk|vd)"), "raw disk write"),
    (re.compile(r">\s*/dev/(sd|hd|nvme|disk|mmcblk|vd)"), "raw disk write"),
    (re.compile(r"\bchmod\s+(-[^\s]+\s+)*-R\s+[0-7]*7[0-7]*\s+/(\s|$)"), "recursive chmod of /"),
]

# Risky but sometimes needed. These always ask the user, and 'always allow' is never offered for them.
_DANGEROUS = [
    (re.compile(r"\brm\s+(.*\s)?-[^\s]*[rRf]"), "forced/recursive delete"),
    (re.compile(r"\bsudo\b|\bsu\s|\bdoas\b"), "privilege escalation"),
    (re.compile(r"\bgit\s+push\b"), "git push"),
    (re.compile(r"\bgit\s+reset\s+--hard\b"), "git reset --hard"),
    (re.compile(r"\bgit\s+clean\s+.*-[^\s]*f"), "git clean"),
    (re.compile(r"\bgit\s+(checkout|restore)\s+(.*\s)?(\.|--)(\s|$)"), "discarding git changes"),
    (re.compile(r"\bgit\s+branch\s+.*-D\b"), "force-deleting a branch"),
    (re.compile(r"(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b"), "piping a download into a shell"),
    (re.compile(r"\b(chmod|chown)\s+(.*\s)?-R\b"), "recursive permission change"),
    (re.compile(r"\b(shutdown|reboot|halt|poweroff)\b"), "system power control"),
    (re.compile(r"\bkill(all)?\s+-9\b"), "force-kill processes"),
]

# Read-only commands that run without asking. Any flag that can write files or run other programs is rejected below.
_SAFE_COMMANDS = {
    "ls", "pwd", "cat", "head", "tail", "wc", "echo", "which", "whoami", "date", "file", "stat",
    "du", "df", "tree", "grep", "rg", "egrep", "fgrep", "diff", "basename", "dirname",
    "realpath", "uname", "true", "false", "type", "nl",
}
_SAFE_GIT = {"status", "diff", "log", "show", "blame", "rev-parse", "ls-files", "shortlog", "describe"}
_SAFE_GIT_BRANCH_FLAGS = {"-a", "-r", "-v", "-vv", "--list", "--show-current", "--all"}
_FIND_UNSAFE = {"-exec", "-execdir", "-delete", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
_UNSAFE_FLAGS = {
    "--pre", "--pre-glob", "--hostname-bin", "--ext-diff", "--textconv", "--no-index", "--open-files-in-pager",
    "--output", "--exec-path", "--upload-pack", "--receive-pack", "--config", "--config-env",
}
_FOLLOW_LINK_FLAGS = {"-R", "--dereference-recursive", "--follow", "-L", "-follow"}
_UNSAFE_FLAG_PREFIXES = tuple(f"{flag}=" for flag in _UNSAFE_FLAGS)
_WRITING_SHORT_FLAGS = {"tree": {"-o"}, "file": {"-C", "-m"}, "du": {"--files0-from"}, "wc": {"--files0-from"}}
_OUTSIDE_VALUE = re.compile(r"(?:^|[=:,])[/~]")
_SHORT_FLAG_PATH = re.compile(r"^-[A-Za-z][/~]")
_HARMLESS_REDIRECTS = re.compile(r"\d?>&\d|\d?>\s*/dev/null")
_SEGMENT_SPLIT = re.compile(r"\|\||&&|[|;\n]")


_GIT_GLOBAL_OPTS = re.compile(r"\bgit\s+(?:(?:-[Cc]\s+\S+|-[pP]|--[A-Za-z][\w-]*(?:=\S+)?)\s+)+")


# Also check the command with quotes removed and git global options dropped, so they cannot hide a dangerous command.
def _normalized_variants(command: str) -> list[str]:
    unquoted = command.replace('"', "").replace("'", "")
    variants = [command, unquoted]
    for text in (command, unquoted):
        stripped = _GIT_GLOBAL_OPTS.sub("git ", text)
        if stripped not in variants:
            variants.append(stripped)
    return variants


def blocked_reason(command: str) -> str | None:
    for text in _normalized_variants(command):
        for pattern, reason in _BLOCKED:
            if pattern.search(text):
                return reason
    return None


def dangerous_reason(command: str) -> str | None:
    for text in _normalized_variants(command):
        for pattern, reason in _DANGEROUS:
            if pattern.search(text):
                return reason
    return None


# Splits a command on |, ;, && and ||. Returns None if the command has anything we cannot reason about
# (redirects, $(...), backticks, background &). None means the command is never auto approved.
def split_segments(command: str) -> list[list[str]] | None:
    cleaned = _HARMLESS_REDIRECTS.sub(" ", command)
    if any(tok in cleaned for tok in ("$(", "`", "<(", ">(", ">", "<")):
        return None
    if re.search(r"(?<!&)&(?!&)", cleaned):
        return None
    segments = []
    for raw in _SEGMENT_SPLIT.split(cleaned):
        if not raw.strip():
            continue
        try:
            tokens = shlex.split(raw)
        except ValueError:
            return None
        if tokens:
            segments.append(tokens)
    return segments or None


# Treats variables, backslashes, absolute paths, ~ and '..' as possible escapes from the workspace. We cannot safely resolve them.
def _token_escapes_workspace(token: str) -> bool:
    if "$" in token or "\\" in token:
        return True
    if token.startswith(("/", "~")) or _OUTSIDE_VALUE.search(token) or _SHORT_FLAG_PATH.match(token):
        return True
    return ".." in re.split(r"[/=:,]", token)


_BRACE = re.compile(r"\{([^{}]*)\}")
_GLOB_CHARS = re.compile(r"[*?\[]")
MAX_EXPANSIONS = 64


# Bash expands {a,b} before running, so each expansion must be checked as its own path. Gives up (None) if it grows too large.
def expand_braces(token: str) -> list[str] | None:
    results = [token]
    for _ in range(16):
        changed = False
        nxt: list[str] = []
        for item in results:
            m = _BRACE.search(item)
            if m and ("," in m.group(1) or ".." in m.group(1)):
                changed = True
                parts = m.group(1).split(",") if "," in m.group(1) else [m.group(1)]
                nxt.extend(item[: m.start()] + part + item[m.end():] for part in parts)
            else:
                nxt.append(item)
            if len(nxt) > MAX_EXPANSIONS:
                return None
        results = nxt
        if not changed:
            break
    return results


def _is_bare_command_name(cmd: str) -> bool:
    return bool(cmd) and not any(ch in cmd for ch in "/\\~$=") and not cmd.startswith(".")


def _segment_is_safe(tokens: list[str]) -> bool:
    cmd, rest = tokens[0], tokens[1:]
    if rest == ["--version"] and _is_bare_command_name(cmd):
        return True
    if any(t in _UNSAFE_FLAGS or t.startswith(_UNSAFE_FLAG_PREFIXES) or t in _FOLLOW_LINK_FLAGS for t in rest):
        return False
    if any(t in _WRITING_SHORT_FLAGS.get(cmd, ()) or t.startswith(tuple(f"{f}=" for f in _WRITING_SHORT_FLAGS.get(cmd, ())))
           for t in rest):
        return False
    for t in rest:
        expanded = expand_braces(t)
        if expanded is None or any(_token_escapes_workspace(e) for e in expanded):
            return False
    if cmd in _SAFE_COMMANDS:
        return True
    if cmd == "find":
        return not any(t in _FIND_UNSAFE for t in rest)
    if cmd == "git" and rest:
        sub = rest[0]
        if sub in _SAFE_GIT:
            return True
        if sub == "branch":
            return all(t in _SAFE_GIT_BRANCH_FLAGS for t in rest[1:])
    return False


def is_read_only_command(command: str) -> bool:
    segments = split_segments(command)
    return segments is not None and all(_segment_is_safe(s) for s in segments)


def _stays_inside(candidate: str, root: Path) -> bool:
    path = root / candidate
    try:
        if _GLOB_CHARS.search(candidate):
            # Bash expands patterns first, so every matched file must be inside the workspace too.
            return all(Path(m).resolve().is_relative_to(root) for m in glob.glob(str(path)))
        return not os.path.lexists(path) or path.resolve().is_relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return False


# Resolves symlinks and globs so a link inside the project cannot point to a file outside it.
def paths_stay_inside(command: str, workspace: Path) -> bool:
    segments = split_segments(command)
    if segments is None:
        return False
    root = workspace.resolve()
    for tokens in segments:
        for token in tokens[1:]:
            if token.startswith("-"):
                # --file=link/secret: the value after = is a path too.
                token = token.partition("=")[2] if "=" in token else ""
            if not token:
                continue
            expanded = expand_braces(token)
            if expanded is None:
                return False
            if not all(_stays_inside(e, root) for e in expanded):
                return False
    return True


def _matches_prefix(tokens: list[str], prefixes: set[str]) -> bool:
    joined = " ".join(tokens)
    return any(joined == p or joined.startswith(p + " ") for p in prefixes)


# The prefix is what 'always allow this session' remembers, for example 'npm test'. Returns None when a prefix would be too broad.
def command_prefix(command: str) -> str | None:
    segments = split_segments(command)
    if not segments or len(segments) != 1:
        return None
    tokens = segments[0]
    if tokens[0] == "git" and len(tokens) > 1 and tokens[1].startswith("-"):
        # git -c or git -C can be followed by any subcommand, so never remember it as a whole.
        return None
    if len(tokens) > 1 and not tokens[1].startswith("-"):
        return f"{tokens[0]} {tokens[1]}"
    return tokens[0]


def domain_matches(host: str, domains: set[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(d == "*" or host == d or host.endswith("." + d) for d in domains)


class PermissionManager:
    def __init__(self, mode: str, approver: Approver | None, allowed_commands: list[str] | None = None,
                 allowed_domains: list[str] | None = None):
        self.mode = mode
        self.approver = approver
        self.allowed_prefixes: set[str] = {p.strip() for p in allowed_commands or [] if p.strip()}
        self.session_prefixes: set[str] = set()
        self.session_scopes: set[str] = set()
        self.session_allow_writes = False
        self.allowed_domains: set[str] = {d.strip().lower().rstrip(".") for d in allowed_domains or [] if d.strip()}
        self.session_domains: set[str] = set()
        # Set for one turn by /secure --report: write, command and MCP tools are hidden and refused in any mode.
        self.report_only = False

    @property
    def read_only(self) -> bool:
        return self.mode == "plan" or self.report_only

    def _host_allowed(self, host: str | None) -> bool:
        return host is None or self.mode in ("edit", "auto") or domain_matches(
            host, self.allowed_domains | self.session_domains)

    def network_pre_approved(self, tool: Tool, args: dict[str, Any]) -> bool:
        if tool.permission != Permission.NETWORK:
            return False
        try:
            return self._host_allowed(tool.network_host(args))
        except ToolError:
            return False

    def _check_network(self, tool: Tool, args: dict[str, Any]) -> Verdict:
        try:
            host = tool.network_host(args)
        except ToolError as e:
            return Verdict(False, f"Error: {e}")
        if self._host_allowed(host):
            return Verdict(True)
        if self.approver is None:
            return Verdict(
                False,
                f"Fetching from {host} needs approval, but the session is non-interactive. The user can add "
                "the domain to web_allowed_domains in the config, or re-run with --mode edit or --mode auto.",
            )
        request = ApprovalRequest(
            tool=tool, args=args, summary=tool.summarize(args), command=None, preview=None, dangerous=False,
            remember_label=f"always allow fetching from {host} this session",
        )
        decision, feedback = self.approver(request)
        detail = request.command or request.summary or None
        if decision == Decision.DENY:
            return Verdict(False, "The user denied this action.", feedback=feedback, user_denied=True,
                           decision=decision.value, detail=detail)
        if decision == Decision.ALLOW_ALWAYS:
            self.session_domains.add(host)
        return Verdict(True, decision=decision.value, detail=detail)

    def _auto_allowed_command(self, command: str, workspace: Path | None = None) -> bool:
        if workspace is not None and not paths_stay_inside(command, workspace):
            return False
        if is_read_only_command(command):
            return True
        segments = split_segments(command)
        prefixes = self.allowed_prefixes | self.session_prefixes
        return bool(segments) and all(
            _segment_is_safe(s) or _matches_prefix(s, prefixes) for s in segments
        )

    # Main permission gate. Order matters:
    # 1. Read tools pass. 2. Network tools check the domain. 3. Plan or report mode refuses all changes.
    # 4. Blocked commands are refused even in auto mode. 5. Safe commands pass. 6. Anything else asks the user.
    def check(self, tool: Tool, args: dict[str, Any], ctx: ToolContext) -> Verdict:
        if tool.permission == Permission.READ:
            return Verdict(True)
        if tool.permission == Permission.NETWORK:
            return self._check_network(tool, args)
        if self.report_only:
            return Verdict(False, "This run is read-only (report only): you cannot change files or run commands. "
                                  "Describe the recommended fix in the report instead.")
        if self.mode == "plan":
            return Verdict(False, "Plan mode is read-only: present a plan instead of making changes.")

        try:
            command = tool.command(ctx, args) if tool.permission == Permission.EXECUTE else None
        except ToolError as e:
            return Verdict(False, f"Error: {e}")
        dangerous: str | None = None
        remember: str | None = None

        scope = tool.approval_scope(args) if tool.permission == Permission.EXECUTE and command is None else None
        # An MCP tool can do anything its server can, so it is treated like a command.
        if scope is not None:
            if self.mode == "auto" or getattr(tool, "auto_approved", False) or scope in self.session_scopes:
                return Verdict(True)
            remember = f"always allow {scope} this session"
        elif command is not None:
            reason = blocked_reason(command)
            if reason:
                return Verdict(False, f"Blocked: this command was refused for safety ({reason}).")
            if self.mode == "auto":
                return Verdict(True)
            dangerous = dangerous_reason(command)
            if not dangerous:
                if self._auto_allowed_command(command, ctx.workspace):
                    return Verdict(True)
                prefix = command_prefix(command)
                remember = f"always allow '{prefix}' commands this session" if prefix else None
        else:
            if self.mode in ("edit", "auto") or self.session_allow_writes:
                return Verdict(True)
            remember = "allow all file edits this session"

        if self.approver is None:
            return Verdict(
                False,
                "Permission required but running non-interactively. The user can re-run with "
                "--mode edit (edits) or --mode auto (edits and commands).",
            )
        request = ApprovalRequest(
            tool=tool,
            args=args,
            summary=tool.summarize(args),
            command=command,
            preview=tool.preview(ctx, args),
            dangerous=dangerous is not None,
            remember_label=None if dangerous else remember,
        )
        decision, feedback = self.approver(request)
        detail = request.command or request.summary or None
        if decision == Decision.DENY:
            return Verdict(False, "The user denied this action.", feedback=feedback, user_denied=True,
                           decision=decision.value, detail=detail)
        if decision == Decision.ALLOW_ALWAYS and request.remember_label:
            if scope is not None:
                self.session_scopes.add(scope)
            elif command is None:
                self.session_allow_writes = True
            else:
                prefix = command_prefix(command)
                if prefix:
                    self.session_prefixes.add(prefix)
        return Verdict(True, decision=decision.value, detail=detail)
