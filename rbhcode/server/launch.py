
from __future__ import annotations

import argparse
import secrets
import socket
import webbrowser

from rich.console import Console
from rich.text import Text

from rbhcode import __version__
from rbhcode.branding import brand_name
from rbhcode.config import ConfigError
from rbhcode.models import ProviderError
from rbhcode.palette import LOGO, SEP, C
from rbhcode.session import SessionStore
from rbhcode.ui import TerminalUI
from rbhcode.updater import start_background

DEFAULT_PORT = 8765
MIN_TOKEN_LENGTH = 24
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def pick_port(host: str, start: int, tries: int = 30) -> int:
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
            except OSError:
                continue
            return port
    raise OSError(f"No free port between {start} and {start + tries - 1}.")


def parse_web_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    p = argparse.ArgumentParser(
        prog="rbhcode web",
        description="Run RBH Code in your browser. All other options (-m, --mode, -C, -c, --session, ...) work as usual.",
    )
    p.add_argument("--host", default="127.0.0.1", help="Address to listen on (default: 127.0.0.1, this machine only)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Port (default: {DEFAULT_PORT}, or the next free one)")
    p.add_argument("--no-open", action="store_true", help="Do not open the browser automatically")
    p.add_argument("--token", help="Use this access token instead of a random one")
    return p.parse_known_args(argv)


def run_web(argv: list[str]) -> int:
    from rbhcode.cli import build_agent, parse_args, print_chats

    web, rest = parse_web_args(argv)
    args = parse_args(rest)
    if args.list_chats:
        return print_chats(args)

    console = Console(highlight=False)
    bridge_ui = None
    try:
        from rbhcode.server.api import create_app
        from rbhcode.server.bridge import WebBridge
        from rbhcode.server.runtime import Runtime
        import uvicorn
    except ImportError as e:
        console.print(f"[bold {C.ERROR}]The web version needs FastAPI and uvicorn, which should be installed with rbhcode:[/] reinstall with pip install -e .  ({e})")
        return 2

    bridge_ui = WebBridge()
    terminal = TerminalUI(console)
    try:
        agent = build_agent(args, bridge_ui, approver=bridge_ui.approve)
    except (ConfigError, ProviderError) as e:
        terminal.error(str(e))
        return 2
    config = agent.config

    session = SessionStore(config.workspace)
    resumed = False
    if args.session:
        messages = session.open(args.session)
        if messages is None:
            terminal.error(f"No saved chat '{args.session}' in this workspace.")
            return 2
        agent.messages, resumed = messages, True
        agent.restore_todos()
        agent.restore_context()
    elif args.resume:
        found = SessionStore.latest(config.workspace)
        if found:
            session, agent.messages = found
            agent.restore_todos()
            agent.restore_context()
            resumed = True

    runtime = Runtime(agent, session, bridge_ui)
    runtime.warnings = list(config.warnings)

    host = web.host
    if web.token is not None and len(web.token) < MIN_TOKEN_LENGTH:
        terminal.error(f"--token must be at least {MIN_TOKEN_LENGTH} characters long.")
        return 2
    token = web.token or secrets.token_urlsafe(32)
    try:
        port = pick_port(host, web.port)
    except OSError as e:
        terminal.error(str(e))
        return 2
    allow = set() if host in LOOPBACK else {"*"}
    app = create_app(runtime, token, port=port, allow_hosts=allow)

    shown_host = "localhost" if host in ("127.0.0.1", "::1") else host
    url = f"http://{shown_host}:{port}/"
    link = f"{url}?token={token}"
    title = Text(no_wrap=True)
    title.append(f"{LOGO} RBH Code web", style=f"bold {C.PRIMARY}")
    title.append(f"  {SEP}  v{__version__}  {SEP}  ", style=C.DIM)
    title.append_text(brand_name())
    console.print()
    console.print(title)
    console.print(f"  [{C.DIM}]model [/] [bold]{agent.provider.id}[/]")
    console.print(f"  [{C.DIM}]mode  [/] {agent.permissions.mode}")
    console.print(f"  [{C.DIM}]folder[/] {config.workspace}")
    if resumed:
        console.print(f"  [{C.DIM}]chat  [/] resumed {session.id} ({len(agent.messages)} messages)")
    console.print(f"\n  Open [bold {C.PRIMARY}]{link}[/]")
    console.print(f"  [{C.DIM}]The link holds the access token. Anyone who has it can run commands in this folder.[/]")
    if host not in LOOPBACK:
        console.print(f"  [bold {C.WARNING}]▲ Listening on {host}: other machines can reach this server over plain HTTP. "
                      f"Keep the token secret and prefer an SSH tunnel.[/]")
    console.print(f"  [{C.DIM}]Ctrl+C stops the server.[/]\n")

    start_background(config.auto_update, lambda outcome: console.print(f"[{C.DIM}]{outcome.message()}[/]"))

    if not web.no_open:
        try:
            webbrowser.open(link)
        except Exception:
            pass
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning", access_log=False, server_header=False,
                    ws_max_size=1024 * 1024)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            runtime.close()
        except Exception:
            pass
    return 0
