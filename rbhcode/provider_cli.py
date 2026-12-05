
from __future__ import annotations

import argparse
import getpass
import sys
import time
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from rbhcode.config import PROVIDER_API_TYPES, ConfigError, ProviderConfig, load_config, qualify_model
from rbhcode.models import ProviderError, TextDelta, create_provider
from rbhcode.models.base import Message
from rbhcode.provider_store import ProviderStore
from rbhcode.reasoning import effort_choices

EXAMPLES = """\
examples:
  rbhcode provider add ollama --model qwen3.8:27b
  rbhcode provider add vllm --base-url http://gpu-box:8000/v1 --model Qwen/Qwen3-Coder-30B-A3B-Instruct
  rbhcode provider add together --base-url https://api.together.xyz/v1 \\
      --api-key-env TOGETHER_API_KEY --model Qwen/Qwen3-Coder-30B-A3B-Instruct
  rbhcode provider add work --base-url https://llm.corp/v1 --api-key   # prompts for the key
  rbhcode provider use together            # make it the default
  rbhcode provider add ollama --base-url http://gpu-box:11434/v1 --add-model qwen3-coder:30b
  rbhcode provider models ollama           # list models the server offers
  rbhcode provider test vllm               # send a test request
"""


def provider_table(providers: dict[str, ProviderConfig], current: str | None, store: ProviderStore) -> Table:
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for col in ("", "name", "type", "base url", "default model", "auth", "source"):
        table.add_column(col, overflow="fold")
    current_provider = (current or "").split("/", 1)[0]
    for name, pc in providers.items():
        if name in store.providers:
            source = "modified" if pc.builtin else "custom"
        else:
            source = "built-in" if pc.builtin else "config.toml"
        auth = pc.auth_status()
        auth_style = "red" if auth.endswith("missing") else "green" if "set" in auth or "stored" in auth else "dim"
        table.add_row(
            "*" if name == current_provider else "",
            escape(name),
            pc.type,
            escape(pc.base_url),
            escape(pc.default_model or "-"),
            f"[{auth_style}]{auth}[/]",
            source,
        )
    return table


def _parse_headers(values: list[str] | None) -> dict[str, str] | None:
    if not values:
        return None
    headers = {}
    for item in values:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ConfigError(f"Invalid --header '{item}', expected KEY=VALUE")
        headers[key.strip()] = value.strip()
    return headers


def _read_secret() -> str:
    if sys.stdin.isatty():
        key = getpass.getpass("API key (input hidden): ")
    else:
        key = sys.stdin.readline()
    key = key.strip()
    if not key:
        raise ConfigError("No API key entered")
    return key


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="rbhcode provider",
        description="Manage model providers (stored in ~/.config/rbhcode/providers.toml).",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="action", required=True)

    sub.add_parser("list", help="List configured providers")

    add = sub.add_parser("add", help="Add a provider, or update fields of an existing one")
    add.add_argument("name", help="Provider name used in 'name/model' (e.g. ollama, together, work)")
    add.add_argument("--base-url", help="API base URL, e.g. http://localhost:11434/v1")
    add.add_argument("--type", choices=PROVIDER_API_TYPES, help="API format (default: openai-compatible)")
    add.add_argument("--model", dest="default_model", help="Default model for this provider")
    add.add_argument("--add-model", action="append", metavar="NAME",
                     help="Remember another model name for the picker (repeatable)")
    auth = add.add_mutually_exclusive_group()
    auth.add_argument("--api-key-env", help="Environment variable holding the API key (recommended)")
    auth.add_argument("--api-key", action="store_true",
                      help="Prompt for an API key and store it in providers.toml (chmod 600)")
    auth.add_argument("--no-key", action="store_true", help="The endpoint needs no API key")
    add.add_argument("--header", action="append", metavar="KEY=VALUE",
                     help="Extra HTTP header; values may use ${ENV_VAR}. Repeatable")
    add.add_argument("--context-window", type=int, help="Context window in tokens (for auto-compaction)")
    add.add_argument("--reasoning-effort", choices=effort_choices(),
                     help="Reasoning effort for models of this provider (default: auto, the model's own default)")
    add.add_argument("--timeout", type=float, help="Request timeout in seconds")
    add.add_argument("--max-tokens-param", help="Name of the max-tokens field (e.g. max_completion_tokens)")
    add.add_argument("--no-stream-usage", action="store_true",
                     help="Don't request token usage in streams (for servers that reject stream_options)")
    add.add_argument("--default", action="store_true", help="Also make this the default provider")

    rm = sub.add_parser("remove", help="Remove a custom provider (built-ins revert to defaults)")
    rm.add_argument("name")

    use = sub.add_parser("use", help="Set the default provider/model")
    use.add_argument("model", help="'provider' (uses its default model) or 'provider/model'")

    models = sub.add_parser("models", help="List models offered by a provider's API")
    models.add_argument("name")

    test = sub.add_parser("test", help="Send a short test request")
    test.add_argument("model", help="'provider' or 'provider/model'")
    return p


def _add(args: argparse.Namespace, store: ProviderStore, console: Console) -> None:
    existing = store.effective_providers()
    is_new = args.name not in existing
    fields: dict = {}
    if args.base_url:
        fields["base_url"] = args.base_url
    elif is_new:
        raise ConfigError(f"'{args.name}' is a new provider: --base-url is required")
    if args.type or is_new:
        fields["type"] = args.type or "openai"
    if args.default_model:
        fields["default_model"] = args.default_model
    if args.add_model:
        known = existing[args.name].models if args.name in existing else []
        fields["models"] = list(dict.fromkeys([*known, *(m.strip() for m in args.add_model if m.strip())]))
    if args.api_key_env:
        fields.update(api_key_env=args.api_key_env, api_key="")
    elif args.api_key:
        fields["api_key"] = _read_secret()
    elif args.no_key:
        fields.update(api_key_env="", api_key="")
    headers = _parse_headers(args.header)
    if headers:
        fields["headers"] = headers
    if args.context_window is not None:
        fields["context_window"] = args.context_window
    if args.reasoning_effort:
        fields["reasoning_effort"] = args.reasoning_effort
    if args.timeout is not None:
        fields["timeout"] = args.timeout
    if args.max_tokens_param:
        fields["max_tokens_param"] = args.max_tokens_param
    if args.no_stream_usage:
        fields["stream_usage"] = False
    if not fields and not args.default:
        raise ConfigError("Nothing to change; pass at least one option (see --help)")

    pc = store.upsert(args.name, fields) if fields else existing[args.name]
    console.print(f"{'Added' if is_new else 'Updated'} provider [bold]{args.name}[/] ({pc.type}, {pc.base_url})")
    if pc.insecure_transport():
        console.print("[yellow]Warning: the API key will be sent over plain http to a non-local host.[/]")
    if args.default:
        _use(args.name, store, console)
    else:
        model = pc.default_model or "<model>"
        console.print(f"[dim]Use it with: rbhcode -m {args.name}/{model}   or   /model {args.name}/{model}[/]")


def _use(model: str, store: ProviderStore, console: Console) -> None:
    resolved = qualify_model(model, store.effective_providers())
    store.set_default_model(resolved)
    console.print(f"Default model set to [bold]{resolved}[/]")


def _test(model: str, console: Console) -> None:
    config = load_config(Path.cwd())
    config.max_tokens = 64
    provider = create_provider(model, config)
    console.print(f"Testing [bold]{provider.id}[/] at {provider.config.base_url} ...")
    start = time.monotonic()
    reply = ""
    try:
        for event in provider.stream("You are a connectivity test.", [Message("user", "Reply with exactly: OK")], []):
            if isinstance(event, TextDelta):
                reply += event.text
    finally:
        provider.close()
    elapsed = time.monotonic() - start
    console.print(f"[green]Success[/] in {elapsed:.1f}s - reply: {escape(repr(reply.strip()[:200]))}")


def provider_main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    console = Console(highlight=False)
    try:
        store = ProviderStore()
        if args.action == "list":
            try:
                current = load_config(Path.cwd()).resolve_model()
            except ConfigError:
                current = None
            console.print(provider_table(store.effective_providers(), current, store))
            console.print(f"\n[dim]Default model: {current or 'none'}   ·   store: {store.path}[/]")
        elif args.action == "add":
            _add(args, store, console)
        elif args.action == "remove":
            if store.remove(args.name):
                console.print(f"Removed {args.name} from {store.path}")
            else:
                console.print(f"[yellow]'{args.name}' is not in {store.path}[/]")
                return 1
        elif args.action == "use":
            _use(args.model, store, console)
        elif args.action == "models":
            config = load_config(Path.cwd())
            name = args.name.split("/", 1)[0]
            if name not in config.providers:
                raise ConfigError(f"Unknown provider '{name}'")
            provider = create_provider(f"{name}/_", config)
            try:
                for model_id in provider.list_models():
                    console.print(model_id, markup=False)
            finally:
                provider.close()
        elif args.action == "test":
            _test(args.model, console)
    except (ConfigError, ProviderError) as e:
        console.print(f"[bold red]Error:[/] {escape(str(e))}")
        return 1
    return 0
