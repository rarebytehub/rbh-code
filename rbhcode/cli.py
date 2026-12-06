
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from rich.console import Console

from rbhcode import __version__
from rbhcode.branding import BUILT_BY
from rbhcode.agent import Agent
from rbhcode.attachments import AttachmentError, add_path
from rbhcode.config import OUTSIDE_MODES, PERMISSION_MODES, ConfigError, load_config
from rbhcode.mcp import MCPManager
from rbhcode.models import ProviderError, create_provider
from rbhcode.permissions import PermissionManager
from rbhcode.provider_cli import provider_main
from rbhcode.reasoning import effort_choices
from rbhcode.session import SessionStore
from rbhcode.tools import ToolRegistry, default_tools
from rbhcode.ui import TerminalUI
from rbhcode.updater import update_main

NO_TERMINAL = ("RBH Code needs a terminal for its interactive interface. Run one prompt with "
               "-p \"...\" (or -p - to read it from stdin), or use the browser version: rbhcode web")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="rbhcode",
        description="AI coding agent for your terminal.",
        epilog="Manage providers with: rbhcode provider {list,add,remove,use,models,test} (see --help). "
               "Browser version: rbhcode web (see rbhcode web --help). "
               "Update to the latest release: rbhcode update",
    )
    p.add_argument("prompt", nargs="?", help="Initial prompt for the interactive session")
    p.add_argument("-p", "--print", dest="print_prompt", metavar="PROMPT",
                   help="Run a single prompt non-interactively and exit ('-' reads stdin)")
    p.add_argument("-m", "--model",
                   help="'provider/model', a provider name (uses its default model), or a known model name")
    p.add_argument("--base-url", help="Use any OpenAI-compatible (or Anthropic / Gemini) endpoint for this run; "
                                      "--model is then the model name as the server knows it")
    p.add_argument("--provider-type", choices=("openai", "anthropic", "gemini"),
                   help="API format of --base-url (default: openai)")
    p.add_argument("--api-key-env", metavar="VAR",
                   help="Environment variable with the API key for --base-url (default: RBHCODE_API_KEY)")
    p.add_argument("--mode", choices=PERMISSION_MODES,
                   help="Permission mode: plan (read-only), ask (asks for everything), "
                        "edit (auto-edits, asks before commands; default), auto (never asks)")
    p.add_argument("--outside", choices=OUTSIDE_MODES,
                   help="Files outside the workspace: deny (default, no access), ask (asks you first), "
                        "allow (full access, never asks)")
    p.add_argument("-C", "--cwd", default=".", help="Workspace directory (default: current directory)")
    p.add_argument("-c", "--continue", dest="resume", action="store_true",
                   help="Resume the most recent session for this workspace")
    p.add_argument("--list", "--chats", dest="list_chats", action="store_true",
                   help="List the saved chats of this workspace (id, time, title) and exit")
    p.add_argument("--session", metavar="ID",
                   help="Resume a saved chat by id (see /chats, or the chats panel with F2 in the TUI)")
    p.add_argument("-a", "--attach", action="append", default=[], metavar="FILE",
                   help="Attach an image or text file to the first message (repeatable)")
    p.add_argument("--max-steps", type=int, help="Maximum tool-use steps per message (0 = unlimited, the default)")
    p.add_argument("--reasoning-effort", choices=effort_choices(),
                   help="How hard the model thinks: auto (model default), none, minimal, low, medium, high, xhigh, max")
    p.add_argument("--no-web", action="store_true", help="Disable the web_search and web_fetch tools")
    p.add_argument("--no-skills", action="store_true", help="Disable skills (the use_skill tool and /<skill> commands)")
    p.add_argument("--no-mcp", action="store_true", help="Do not start the MCP servers from the config for this run")
    p.add_argument("--theme", help="TUI color theme (e.g. rbh-code, tokyo-night, nord, dracula, catppuccin)")
    p.add_argument("--version", action="version", version=f"RBH Code {__version__}\n{BUILT_BY}")
    return p.parse_args(argv)


def print_chats(args: argparse.Namespace) -> int:
    import time

    from rbhcode.session import list_sessions

    workspace = Path(args.cwd).expanduser().resolve()
    sessions = list_sessions(workspace)
    if not sessions:
        print(f"No saved chats in {workspace}")
        return 0
    print(f"Saved chats in {workspace}\n")
    for s in sessions:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(s.updated))
        print(f"  {s.id:<10} {when}  {s.title}")
    print("\nResume one with: rbhcode --session <id>   (or: rbhcode web --session <id>)")
    return 0


def build_agent(args: argparse.Namespace, ui, approver=None) -> Agent:
    config = load_config(
        Path(args.cwd),
        {
            "model": args.model,
            "permission_mode": args.mode,
            "outside_access": args.outside,
            "max_steps": args.max_steps,
            "reasoning_effort": args.reasoning_effort,
            "web": False if args.no_web else None,
            "skills": False if args.no_skills else None,
            "base_url": args.base_url,
            "provider_type": args.provider_type,
            "api_key_env": args.api_key_env,
        },
    )
    for warning in config.warnings:
        ui.warn(warning)
    provider = create_provider(config.resolve_model(), config)
    permissions = PermissionManager(
        config.permission_mode,
        approver=approver,
        allowed_commands=config.allowed_commands,
        allowed_domains=config.web_allowed_domains,
    )
    agent = Agent(config, provider, ToolRegistry(default_tools(web=config.web, skills=config.skills)), permissions, ui)
    if config.mcp_servers and not getattr(args, "no_mcp", False):
        manager = MCPManager(config.mcp_servers, config.workspace)
        manager.start()
        agent.attach_mcp(manager)
    return agent


def stop_on_termination(agent: Agent) -> None:
    import os
    import signal

    def handler(signum, _frame) -> None:
        agent.shutdown()
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    for name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None and signal.getsignal(sig) in (signal.SIG_DFL, None):
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "provider":
        sys.exit(provider_main(argv[1:]))
    if argv and argv[0] == "update":
        sys.exit(update_main(argv[1:]))
    if argv and argv[0] == "web":
        from rbhcode.server import run_web

        sys.exit(run_web(argv[1:]))
    args = parse_args(argv)
    if args.list_chats:
        sys.exit(print_chats(args))
    print_mode = args.print_prompt is not None
    console = Console(highlight=False)
    ui = TerminalUI(console, Console(stderr=True, highlight=False) if print_mode else console)
    if not print_mode and not (sys.stdin.isatty() and sys.stdout.isatty()):
        ui.error(NO_TERMINAL)
        sys.exit(2)

    try:
        agent = build_agent(args, ui)
    except (ConfigError, ProviderError) as e:
        ui.error(str(e))
        sys.exit(2)
    stop_on_termination(agent)
    try:
        _main(args, agent, ui, print_mode)
    finally:
        agent.shutdown()


def _main(args: argparse.Namespace, agent: Agent, ui: TerminalUI, print_mode: bool) -> None:
    config, provider = agent.config, agent.provider
    attachments = []
    for name in args.attach:
        try:
            attachments.append(add_path(name))
        except AttachmentError as e:
            ui.error(str(e))
            sys.exit(2)

    if print_mode:
        prompt = sys.stdin.read() if args.print_prompt == "-" else args.print_prompt
        if not prompt.strip():
            ui.error("Empty prompt")
            sys.exit(2)
        agent.run(prompt, attachments)
        provider.close()
        sys.exit(1 if agent.last_error else 0)

    session = SessionStore(config.workspace)
    resumed = False
    if args.session:
        messages = session.open(args.session)
        if messages is None:
            ui.error(f"No saved chat '{args.session}' in this workspace.")
            sys.exit(2)
        agent.messages = messages
        agent.restore_todos()
        agent.restore_context()
        resumed = True
    elif args.resume:
        found = SessionStore.latest(config.workspace)
        if found:
            session, agent.messages = found
            agent.restore_todos()
            agent.restore_context()
            resumed = True
        else:
            ui.info("No previous session found; starting fresh.")

    from rbhcode.tui import run_tui

    run_tui(agent, session, initial_prompt=args.prompt, resumed=resumed, theme=args.theme or config.theme, mascot=config.mascot,
            initial_attachments=attachments)
    agent.provider.close()
