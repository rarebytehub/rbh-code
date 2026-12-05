
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Collection

from rich.syntax import Syntax
from rich.text import Text

from rbhcode.branding import BUILT_BY
from rbhcode.config import OUTSIDE_MODES, PERMISSION_MODES, ConfigError
from rbhcode.models import NO_MODEL_ID, ProviderError, create_provider
from rbhcode.models.unset import NO_MODEL_HINT
from rbhcode.provider_cli import provider_table
from rbhcode.provider_store import ProviderStore
from rbhcode.reasoning import (
    AUTO,
    LEVELS,
    canonical_effort,
    default_text,
    resolve_effort,
    updated_model_efforts,
)
from rbhcode.security_prompts import build_prompt, split_flags
from rbhcode.skills import Skill, create_skill, discover_skills, skill_prompt
from rbhcode.tools.base import ToolError
from rbhcode.tools.git import git

if TYPE_CHECKING:
    from rbhcode.agent import Agent
    from rbhcode.session import SessionStore
    from rbhcode.ui import UI

EXIT = object()


@dataclass(frozen=True)
class CommandInfo:
    name: str
    args: str
    description: str


COMMANDS: list[CommandInfo] = [
    CommandInfo("model", "[name] [--save | --list <provider>]",
                "Show or switch model (provider or provider/model); --list shows a provider's models"),
    CommandInfo("mode", "[plan|ask|edit|auto]", "Show or set the permission mode"),
    CommandInfo("outside", "[deny|ask|allow]", "Show or set access to files outside the workspace"),
    CommandInfo("effort", "[auto|level]",
                "Show or set how hard the current model thinks (reasoning effort)"),
    CommandInfo("new", "", "Start a new chat (the current one stays saved)"),
    CommandInfo("compact", "", "Summarize the conversation to free context"),
    CommandInfo("undo", "", "Revert file changes made in the last agent turn"),
    CommandInfo("diff", "", "Show uncommitted changes (outside git: this session's edits)"),
    CommandInfo("init", "", "Generate an AGENTS.md describing this project"),
    CommandInfo("test", "[path]", "Run tests and fix failures"),
    CommandInfo("debug", "<problem>", "Debug an error or failing behaviour"),
    CommandInfo("review", "[focus]", "Check only your uncommitted changes for bugs (needs Git; no Git? use /secure --report)"),
    CommandInfo("commit", "[notes]", "Commit changes with a generated message"),
    CommandInfo("web", "<question>", "Research a question on the web, with sources"),
    CommandInfo("secure", "[--report] [path or focus]",
                "Just /secure checks the whole project and fixes issues; add --report for a report only, or a path/topic to narrow it"),
    CommandInfo("rename", "<title>", "Rename the current chat"),
    CommandInfo("chats", "", "Show saved chats (F2 toggles the chats panel)"),
    CommandInfo("clear-chats", "", "Delete every saved chat from every project (asks first)"),
    CommandInfo("todos", "", "Show the agent's current todo list"),
    CommandInfo("providers", "", "Add and manage providers: server URL, API key, models (TUI: F4)"),
    CommandInfo("mcp", "[tools | prompts | prompt <server> <name> | reconnect]",
                "MCP servers: status, their tools and prompts, reconnect"),
    CommandInfo("skills", "[reload | new <name> [description]]", "List skills, reload them, or create a new one"),
    CommandInfo("skill", "<name> [request]", "Run a skill (or type /<skill-name> directly)"),
    CommandInfo("tools", "", "List available tools"),
    CommandInfo("help", "", "Show commands and keyboard shortcuts"),
    CommandInfo("about", "", "About RBH Code and who built it"),
    CommandInfo("exit", "", "Quit"),
]

PROMPTS: dict[str, str] = {
    "init": (
        "Analyze this codebase and create (or improve, if it exists) an AGENTS.md file at the "
        "workspace root for future coding agents. Include: a short project overview, how to build, "
        "run, lint and test (exact commands), architecture and key directories, and code-style "
        "conventions you observe. Keep it concise and factual; only document what you verified."
    ),
    "review": (
        "Review the current uncommitted changes (use git_status and git_diff, including staged). "
        "Look for bugs, edge cases, security issues, missing tests and style inconsistencies. "
        "Report findings ordered by severity with file:line references. Do not modify files.{args}"
    ),
    "commit": (
        "Look at git_status and git_diff (staged and unstaged), then create a git commit of the "
        "relevant changes with a concise, conventional commit message that explains why. "
        "Match the style of recent commits (git_log). Do not push.{args}"
    ),
    "test": (
        "Run the project's tests with run_tests.{args} If any fail, investigate the root cause, "
        "fix it, and re-run until they pass. Then summarize what failed and what you changed."
    ),
    "debug": (
        "Debug this problem: {args}\n\nFollow a disciplined process: reproduce it first, read the "
        "full error, form a hypothesis from evidence, inspect the relevant code, apply the minimal "
        "root-cause fix, and verify by re-running. Explain the cause briefly."
    ),
    "web": (
        "Research this on the web: {args}\n\nUse web_search to find authoritative, up-to-date sources "
        "(official documentation first; try `site` and `recency` when they help, and rephrase if a search "
        "finds little), read the most relevant ones with web_fetch, and answer concisely. End with a "
        "short list of the URLs you used, and say so if you found no reliable source. "
        "Do not modify files unless I ask."
    ),
}
ARG_REQUIRED = {
    "debug": "Usage: /debug <description of the problem or failing command>",
    "web": "Usage: /web <question to research>",
}


def skill_commands(workspace, taken: Collection[str] = ()) -> list[CommandInfo]:
    from rbhcode.skills import discover_skills_cached

    builtin = {c.name for c in COMMANDS} | set(PROMPTS) | set(taken)
    return [CommandInfo(s.name, s.argument_hint, f"Skill: {s.description}") for s in discover_skills_cached(workspace).user_visible()
            if s.name not in builtin]


def help_text() -> str:
    lines = ["Commands:"]
    for c in COMMANDS:
        usage = f"/{c.name} {c.args}".rstrip()
        lines.append(f"  {usage:<34} {c.description}")
    lines.append("")
    lines.append("Skills: /skills lists them; run one with /<skill-name> [request]. Add your own in .rbhcode/skills/<name>/SKILL.md.")
    lines.append("Paste or drop an image to attach it; in the browser, @path mentions a project file.")
    lines.append("End a line with \\ to continue it.")
    lines.append("Ctrl+C interrupts the agent.")
    lines.append("")
    lines.append(BUILT_BY)
    return "\n".join(lines)


HELP = help_text()


class CommandHandler:
    def __init__(self, agent: "Agent", ui: "UI", session: "SessionStore"):
        self.agent = agent
        self.ui = ui
        self.session = session
        self.handlers: dict[str, Callable[[str], object]] = {
            "help": self._help,
            "model": self._model,
            "providers": self._providers,
            "provider": self._providers,
            "mode": self._mode,
            "outside": self._outside,
            "effort": self._effort,
            "new": self._new,
            "chats": self._chats,
            "clear-chats": self._clear_chats,
            "rename": self._rename,
            "compact": self._compact,
            "undo": self._undo,
            "diff": self._diff,
            "tools": self._tools,
            "mcp": self._mcp,
            "skills": self._skills,
            "skill": self._skill,
            "todos": self._todos,
            "about": self._about,
            "exit": lambda _: EXIT,
            "quit": lambda _: EXIT,
        }

    def handle(self, line: str) -> object:
        name, _, args = line.strip()[1:].partition(" ")
        name, args = name.lower(), args.strip()
        # A read-only turn only follows /secure --report.
        self.agent.report_only_next = False
        if name == "secure":
            return self._secure(args)
        if name in PROMPTS:
            if name in ARG_REQUIRED and not args:
                self.ui.warn(ARG_REQUIRED[name])
                return None
            if name == "web" and self.agent.registry.get("web_search") is None:
                self.ui.warn("Web access is disabled (web = false in the config, or --no-web).")
                return None
            if name == "review" and not self._has_changes_to_review():
                return None
            suffix = f" Focus: {args}" if args and name not in ARG_REQUIRED else ""
            if name == "test" and args:
                suffix = f" Limit to: {args}."
            return PROMPTS[name].format(args=args if name in ARG_REQUIRED else suffix)
        handler = self.handlers.get(name)
        if handler is None:
            skill = self._skills_on() and discover_skills(self.agent.config.workspace).get(name)
            if skill:
                return self._run_skill(skill, args)
            self.ui.warn(f"Unknown command /{name}. Type /help for a list.")
            return None
        return handler(args)

    def _secure(self, args: str) -> str | None:
        report_only, scope, unknown = split_flags(args)
        if unknown:
            self.ui.warn(f"Unknown option {unknown}. Usage: /secure [--report] [path or focus]")
            return None
        if not report_only and self.agent.permissions.mode == "plan":
            self.ui.info("Plan mode is read-only, so /secure runs as a report (--report). "
                         "Switch with /mode ask or /mode edit to let it apply fixes.")
            report_only = True
        self.agent.report_only_next = report_only
        return build_prompt(report_only, scope)

    def _has_changes_to_review(self) -> bool:
        try:
            changes = git(self.agent.ctx, "status", "--porcelain")
        except ToolError as e:
            if "not installed" in str(e):
                self.ui.warn("/review needs Git, which is not installed. Use /secure --report to check the whole project instead.")
                return False
            if "not a git repository" in str(e).lower():
                self.ui.warn("/review checks your uncommitted Git changes, but this folder is not a Git repository. "
                             "Use /secure --report to check the whole project instead.")
                return False
            return True
        if not changes:
            self.ui.info("You have no uncommitted changes to review. Use /secure --report to check the whole project instead.")
            return False
        return True


    def _skills_on(self) -> bool:
        return self.agent.config.skills

    def _run_skill(self, skill: Skill, args: str) -> str | None:
        if not skill.user_invocable:
            self.ui.warn(f"The skill '{skill.name}' is only used by the agent itself; it cannot be run with /{skill.name}.")
            return None
        self.ui.info(f"Running skill {skill.name}" + (f"  \u00b7  {skill.path}" if skill.source == "user" else ""))
        return skill_prompt(skill, args)

    def _skill(self, args: str) -> str | None:
        if not self._skills_on():
            self.ui.warn("Skills are disabled (skills = false in the config, or --no-skills).")
            return None
        name, _, rest = args.partition(" ")
        if not name:
            self.ui.warn("Usage: /skill <name> [request]   (/skills lists the available skills)")
            return None
        found = discover_skills(self.agent.config.workspace)
        skill = found.get(name)
        if skill is None:
            names = ", ".join(s.name for s in found.user_visible())
            self.ui.warn(f"No skill named '{name}'." + (f" Available: {names}" if names else " None are installed; /skills new <name> creates one."))
            return None
        return self._run_skill(skill, rest)

    def _skills(self, args: str) -> None:
        if not self._skills_on():
            self.ui.warn("Skills are disabled (skills = false in the config, or --no-skills).")
            return
        verb, _, rest = args.strip().partition(" ")
        verb = verb.lower()
        if verb in ("reload", "refresh"):
            self.agent.refresh_system_prompt()
            found = discover_skills(self.agent.config.workspace)
            self.ui.info(f"Reloaded: {len(found)} skill{'s' if len(found) != 1 else ''} found.")
            for warning in found.warnings:
                self.ui.warn(f"Skills: {warning}")
        elif verb in ("new", "create"):
            name, _, description = rest.strip().partition(" ")
            if not name:
                self.ui.warn("Usage: /skills new <name> [description]")
                return
            try:
                path = create_skill(self.agent.config.workspace, name, description)
            except ValueError as e:
                self.ui.warn(str(e))
                return
            self.agent.refresh_system_prompt()
            self.ui.info(f"Created {path}. Edit it, then use it with /{name.lower()} (or let the agent pick it up by itself).")
            if name.lower() in {c.name for c in COMMANDS} | set(PROMPTS):
                self.ui.warn(f"/{name.lower()} is a built-in command; run this skill with /skill {name.lower()} instead.")
        elif verb in ("", "list", "ls"):
            self._list_skills()
        else:
            self.ui.warn("Usage: /skills [reload | new <name> [description]]")

    def _list_skills(self) -> None:
        found = discover_skills(self.agent.config.workspace)
        if not found:
            self.ui.info("No skills yet. Create one with /skills new <name> [description], or add a folder with a SKILL.md to "
                         ".rbhcode/skills/ (this project) or ~/.config/rbhcode/skills/ (all projects).")
        else:
            builtin = {c.name for c in COMMANDS} | set(PROMPTS)
            lines = []
            for s in found:
                notes = []
                if not s.user_invocable:
                    notes.append("agent only")
                if not s.model_invocable:
                    notes.append("manual only")
                if s.name in builtin:
                    notes.append(f"run with /skill {s.name}")
                tail = f"  ({', '.join(notes)})" if notes else ""
                hint = f" {s.argument_hint}" if s.argument_hint else ""
                text = s.description if len(s.description) <= 110 else s.description[:109].rstrip() + "\u2026"
                lines.append(f"  /{s.name}{hint}  [{s.source}]{tail}\n      {text}")
            self.ui.show(Text("\n".join(lines)))
        for warning in found.warnings:
            self.ui.warn(f"Skills: {warning}")

    def _todos(self, _: str) -> None:
        from rbhcode.tools.todo import format_todos

        self.ui.show(Text(format_todos(self.agent.ctx.todos)))

    def _about(self, _: str) -> None:
        from rbhcode import __version__
        from rbhcode.branding import about_renderable

        self.ui.show(about_renderable(__version__, tui=getattr(self.ui, "clickable_output", False)))

    def _help(self, _: str) -> None:
        self.ui.show(Text(HELP))

    def _model(self, args: str) -> None:
        if not args:
            if self.agent.provider.id == NO_MODEL_ID:
                self.ui.info(NO_MODEL_HINT)
            else:
                self.ui.info(f"Current model: {self.agent.provider.id} ({self.agent.provider.config.base_url})")
            return
        tokens = args.split()
        if "--list" in tokens:
            rest = [t for t in tokens if t != "--list"]
            if len(rest) != 1 or rest[0].startswith("--"):
                self.ui.warn("Usage: /model --list <provider>")
                return
            self._list_provider_models(rest[0])
            return
        save = "--save" in tokens
        tokens = [t for t in tokens if t != "--save"]
        if len(tokens) != 1:
            self.ui.warn("Usage: /model <provider | provider/model> [--save | --list <provider>]")
            return
        try:
            provider = create_provider(tokens[0], self.agent.config)
            if save:
                ProviderStore().set_default_model(provider.id)
        except (ConfigError, ProviderError, OSError) as e:
            self.ui.error(str(e))
            return
        self.agent.provider.close()
        self.agent.provider = provider
        self.ui.info(f"Switched to {provider.id}" + (" (saved as default)" if save else ""))

    def _providers(self, _: str) -> None:
        try:
            store = ProviderStore()
        except ConfigError as e:
            self.ui.error(str(e))
            return
        self.ui.show(provider_table(self.agent.config.providers, self.agent.provider.id, store))
        self.ui.info(
            "Switch with /model provider[/model]. Add providers from a shell: rbhcode provider add --help "
            "(in the full-screen UI, press F4 for a form)"
        )

    def list_models(self, name: str) -> list[str]:
        if name not in self.agent.config.providers:
            raise ConfigError(f"Unknown provider '{name}'")
        provider = create_provider(f"{name}/_", self.agent.config)
        try:
            return [f"{name}/{m}" for m in provider.list_models()]
        finally:
            provider.close()

    def _list_provider_models(self, provider: str) -> None:
        try:
            models = self.list_models(provider.split("/", 1)[0])
        except (ConfigError, ProviderError) as e:
            self.ui.error(str(e))
            return
        if models:
            self.ui.show(Text("\n".join(f"  {m}" for m in models)))
        else:
            self.ui.info("The server reported no models.")

    def _mode(self, args: str) -> None:
        if not args:
            self.ui.info(f"Permission mode: {self.agent.permissions.mode}")
            return
        if args not in PERMISSION_MODES:
            self.ui.error(f"Unknown mode '{args}'. Choose from: {', '.join(PERMISSION_MODES)}")
            return
        self.agent.permissions.mode = args
        self.agent.refresh_system_prompt()
        self.ui.info(f"Permission mode set to {args}")

    def _outside(self, args: str) -> None:
        cfg = self.agent.config
        if not args:
            self.ui.info(f"Outside-workspace access: {cfg.outside_access}")
            self.ui.info("deny = never, ask = asks you first, allow = full access without asking. Set it with /outside <mode>.")
            return
        if args not in OUTSIDE_MODES:
            self.ui.error(f"Unknown option '{args}'. Choose from: {', '.join(OUTSIDE_MODES)}")
            return
        cfg.outside_access = args
        self.agent.ctx.outside_granted.clear()
        self.agent.refresh_system_prompt()
        note = " (auto mode never asks, so ask acts like deny there)" if args == "ask" and self.agent.permissions.mode == "auto" else ""
        self.ui.info(f"Outside-workspace access set to {args}{note}")

    def _effort(self, args: str) -> None:
        provider = self.agent.provider
        info = provider.effort_info()
        if not args:
            levels = ", ".join(info["levels"]) if info["levels"] else "not supported"
            current = info["effective"] or "auto"
            default = info["default_text"] or "the model default"
            detail = f" (model default: {default})" if info["supported"] else ""
            self.ui.info(f"Reasoning effort for {provider.id}: {current}{detail}; supported: {levels}")
            if info["supported"]:
                self.ui.info("Set it with /effort <level> (for this model) or /effort auto.")
            else:
                self.ui.info("This model does not expose a reasoning effort setting.")
            return
        try:
            choice = canonical_effort(args)
        except ValueError:
            self.ui.warn(f"Unknown reasoning effort '{args}'. Choose auto or {', '.join(LEVELS)}.")
            return
        choice = choice or AUTO
        support = provider.effort_support
        effective = None if choice == AUTO else resolve_effort(choice, support)
        if choice != AUTO and effective is None:
            self.ui.warn(f"{provider.id} has no reasoning effort setting.")
            return
        pc = provider.config
        overrides = updated_model_efforts(
            pc.model_efforts, provider.model, choice, effective, provider_name=pc.name,
            provider_effort=pc.reasoning_effort, global_effort=self.agent.config.reasoning_effort)
        saved = True
        try:
            if overrides != pc.model_efforts:
                pc = ProviderStore().upsert(pc.name, {"model_efforts": overrides})
                self.agent.config.providers[pc.name] = pc
        except (ConfigError, ProviderError, OSError):
            pc.model_efforts = overrides
            saved = False
        try:
            replacement = create_provider(provider.id, self.agent.config)
        except (ConfigError, ProviderError, OSError) as e:
            self.ui.error(str(e))
            return
        provider.close()
        self.agent.provider = replacement
        note = "" if saved else " (this session only)"
        now = replacement.effort_info()
        if choice == AUTO:
            using = f", now using {now['effective']}" if now["effective"] else ""
            self.ui.info(f"Reasoning effort for {replacement.id}: auto{using} "
                         f"(model default: {default_text(support) or 'the model default'}){note}.")
        else:
            self.ui.info(f"Reasoning effort for {replacement.id}: {now['effective'] or effective}{note}.")

    def _new(self, _: str) -> None:
        self.agent.reset()
        self.session.new()
        self.ui.info("Started a new conversation.")

    def _chats(self, _: str) -> None:
        from rbhcode.session import list_all_sessions

        sessions = list_all_sessions()
        if not sessions:
            self.ui.info("No saved chats yet.")
            return
        home = str(self.session.workspace)
        groups: dict[str, list] = {}
        for s in sessions:
            groups.setdefault(s.workspace, []).append(s)
        lines = []
        for workspace, chats in groups.items():
            first = chats[0]
            tag = "  (current)" if workspace == home else "  (missing)" if first.folder == "missing" else ""
            lines.append(f"{first.workspace_name}{tag}")
            for s in chats:
                here = workspace == self.session.chat_workspace and s.id == self.session.id
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(s.updated))
                lines.append(f" {'*' if here else ' '} {s.id:<10} {when}  {s.title}")
            lines.append("")
        self.ui.show(Text("\n".join(lines).rstrip()))
        self.ui.info("Open one from the chats panel (F2). From a shell: rbhcode --session <id> "
                     "(chats of the project you start in).")

    def _clear_chats(self, _: str) -> None:
        self.ui.warn("Clearing all chats needs confirmation — use the chats panel (F2), "
                     "Ctrl+P → Clear all chats…, or Clear all chats in the browser.")

    def _rename(self, args: str) -> None:
        if not args:
            self.ui.warn("Usage: /rename <new title>")
            return
        self.session.set_title(args)
        try:
            if self.session.saved:
                self.session.rename(self.session.id, self.session.title)
        except OSError as e:
            self.ui.error(f"Could not rename: {e}")
            return
        self.ui.info(f"Chat renamed to: {self.session.title}")

    def _compact(self, _: str) -> None:
        try:
            if self.agent.compact():
                self.ui.info("Compacted. The new context size shows after the next reply.")
            else:
                self.ui.info("Nothing to compact.")
        except ProviderError as e:
            self.ui.error(str(e))
        except KeyboardInterrupt:
            self.ui.warn("Compaction cancelled.")

    def _undo(self, _: str) -> None:
        restored = self.agent.history.undo_last()
        if not restored:
            self.ui.info("No file changes to undo.")
            return
        for path in restored:
            self.agent.ctx.read_state.pop(path, None)
            self.ui.info(f"Restored {self.agent.ctx.rel(path)}")
        names = ", ".join(self.agent.ctx.rel(p) for p in restored)
        self.agent.pending_notes.append(
            f"[Note: the user reverted your most recent file changes to: {names}. Re-read files before editing.]"
        )

    def _diff(self, _: str) -> None:
        try:
            stat = git(self.agent.ctx, "diff", "HEAD", "--stat")
            diff = git(self.agent.ctx, "diff", "HEAD", "--no-ext-diff")
        except ToolError as e:
            if "not a git repository" in str(e).lower():
                self._session_diff()
            else:
                self.ui.error(str(e))
            return
        if not diff:
            self.ui.info("No uncommitted changes to tracked files.")
            return
        self.ui.show(Text(stat))
        self.ui.show(Syntax(diff, "diff", theme="ansi_dark", word_wrap=True))

    def _session_diff(self) -> None:
        stat, diff = self.agent.history.session_diff(self.agent.ctx.rel)
        if not diff:
            self.ui.info("This folder is not a git repository, and no files have been changed in this session.")
            return
        self.ui.info("Not a git repository: showing the files changed in this session.")
        self.ui.show(Text(stat))
        self.ui.show(Syntax(diff, "diff", theme="ansi_dark", word_wrap=True))


    def _mcp(self, args: str) -> str | None:
        manager = self.agent.mcp
        if manager is None or not manager.servers:
            self.ui.info("No MCP servers are configured. Add one to your config file, e.g.\n"
                         "  [mcp_servers.github]\n  url = \"https://api.githubcopilot.com/mcp/\"\n"
                         "  headers = { Authorization = \"Bearer ${GITHUB_TOKEN}\" }\n"
                         "or a local one:  [mcp_servers.files]  command = \"npx\"  "
                         "args = [\"-y\", \"@modelcontextprotocol/server-filesystem\", \".\"]")
            return None
        verb, _, rest = args.strip().partition(" ")
        verb, rest = verb.lower(), rest.strip()
        if verb in ("", "status", "list"):
            self._mcp_status(manager)
        elif verb == "tools":
            self._mcp_tools(manager, rest)
        elif verb == "prompts":
            self._mcp_prompts(manager, rest)
        elif verb == "prompt":
            return self._mcp_prompt(manager, rest)
        elif verb == "reconnect":
            if rest and rest not in manager.servers:
                self.ui.warn(f"No MCP server named '{rest}'. Configured: {', '.join(manager.servers)}")
                return None
            if rest and not manager.servers[rest].config.enabled:
                self.ui.warn(f"{rest} is turned off in the config (enabled = false).")
                return None
            names = manager.reconnect(rest or None)
            self.ui.info(f"Reconnecting {', '.join(names) or 'nothing (no enabled servers)'}; /mcp shows the result.")
        else:
            self.ui.warn("Usage: /mcp [tools [server] | prompts [server] | prompt <server> <name> [arg=value ...] | "
                         "reconnect [server]]")
        return None

    def _mcp_status(self, manager) -> None:
        from rich.table import Table

        table = Table(box=None, pad_edge=False, show_header=True, header_style="bold")
        for column in ("server", "transport", "status", "tools", "resources", "prompts"):
            table.add_column(column)
        for state in manager.servers.values():
            status = state.status + (f": {state.error}" if state.error else "")
            ready = state.status == "ready"
            table.add_row(state.name, state.config.transport, status,
                          *(str(len(x)) if ready else "-" for x in (state.tools, state.resources, state.prompts)))
        self.ui.show(table)

    def _mcp_tools(self, manager, server: str) -> None:
        lines = []
        for state in manager.servers.values():
            if server and state.name != server or state.status != "ready":
                continue
            for tool in state.tools:
                summary = str(tool.get("description") or "").strip().split("\n")[0][:110]
                lines.append(f"  {state.name} · {tool.get('name')}" + (f"  {summary}" if summary else ""))
        self.ui.show(Text("\n".join(lines) or "No MCP tools are available (see /mcp for each server's status)."))

    def _mcp_prompts(self, manager, server: str) -> None:
        lines = []
        for state in manager.servers.values():
            if server and state.name != server or state.status != "ready":
                continue
            for prompt in state.prompts:
                arguments = " ".join(f"{a.get('name')}=…" + ("" if a.get("required") else "?")
                                     for a in prompt.get("arguments") or [] if isinstance(a, dict))
                summary = str(prompt.get("description") or "").strip().split("\n")[0][:100]
                lines.append(f"  /mcp prompt {state.name} {prompt.get('name')} {arguments}".rstrip()
                             + (f"\n      {summary}" if summary else ""))
        self.ui.show(Text("\n".join(lines) or "No MCP prompts are available."))

    def _mcp_prompt(self, manager, rest: str) -> str | None:
        import shlex

        try:
            words = shlex.split(rest)
        except ValueError as e:
            self.ui.warn(f"Could not read the arguments: {e}")
            return None
        if len(words) < 2:
            self.ui.warn("Usage: /mcp prompt <server> <name> [arg=value ...]   (/mcp prompts lists them)")
            return None
        server, name, pairs = words[0], words[1], words[2:]
        if any("=" not in p for p in pairs):
            self.ui.warn("Prompt arguments are written as name=value (quote values with spaces).")
            return None
        try:
            text = manager.get_prompt(server, name, dict(p.split("=", 1) for p in pairs))
        except ToolError as e:
            self.ui.warn(str(e))
            return None
        if not text.strip():
            self.ui.warn(f"The prompt '{name}' from {server} is empty.")
            return None
        return text

    def _tools(self, _: str) -> None:
        self.ui.show(Text("\n".join(f"  {t.name:<14} [{t.permission.value}]" for t in self.agent.registry.all())))
