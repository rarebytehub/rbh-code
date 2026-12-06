
from __future__ import annotations

import copy
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from rbhcode.reasoning import AUTO, LEVELS, canonical_effort

PERMISSION_MODES = ("plan", "ask", "edit", "auto")
MODE_CYCLE = ("edit", "plan", "ask", "auto")
DEFAULT_MODE = "edit"
OUTSIDE_MODES = ("deny", "ask", "allow")
DEFAULT_OUTSIDE = "deny"
PROVIDER_API_TYPES = ("openai", "anthropic", "gemini")
ADHOC_PROVIDER = "custom"
WEB_SEARCH_PROVIDERS = ("auto", "duckduckgo", "brave", "tavily", "searxng")
NATIVE_WEB_SEARCH_MODES = ("auto", "on", "off")
UPDATE_MODES = ("install", "notify", "off")


class ConfigError(Exception):
    pass


BUILTIN_PROVIDERS: dict[str, dict[str, Any]] = {
    "anthropic": {
        "type": "anthropic",
        "base_url": "https://api.anthropic.com",
        "api_key_env": "ANTHROPIC_API_KEY",
        "default_model": "claude-sonnet-5-5",
        "context_window": 1_000_000,
    },
    "openai": {
        "type": "openai",
        "base_url": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY",
        "default_model": "gpt-6.2-sol",
        "max_tokens_param": "max_completion_tokens",
    },
    "gemini": {
        "type": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "api_key_env": "GEMINI_API_KEY",
        "default_model": "gemini-4-hydrogen",
    },
    "openrouter": {
        "type": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key_env": "OPENROUTER_API_KEY",
        "default_model": "anthropic/claude-sonnet-5.5",
    },
    "deepseek": {
        "type": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "api_key_env": "DEEPSEEK_API_KEY",
        "default_model": "deepseek-v4-pro",
    },
    "xai": {
        "type": "openai",
        "base_url": "https://api.x.ai/v1",
        "api_key_env": "XAI_API_KEY",
        "default_model": "grok-4.7",
    },
    "mistral": {
        "type": "openai",
        "base_url": "https://api.mistral.ai/v1",
        "api_key_env": "MISTRAL_API_KEY",
        "default_model": "mistral-large-4",
        "stream_usage": False,
    },
    "groq": {
        "type": "openai",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "GROQ_API_KEY",
        "default_model": "openai/gpt-oss-120b",
    },
    "ollama": {
        "type": "openai",
        "base_url": "http://localhost:11434/v1",
        "default_model": "qwen3.8:27b",
    },
    "lmstudio": {
        "type": "openai",
        "base_url": "http://localhost:1234/v1",
        "stream_usage": False,
    },
}

MODEL_PREFIXES: list[tuple[str, str]] = [
    ("claude", "anthropic"),
    ("gpt", "openai"),
    ("o1", "openai"),
    ("o3", "openai"),
    ("o4", "openai"),
    ("gemini", "gemini"),
    ("deepseek", "deepseek"),
    ("grok", "xai"),
    ("mistral", "mistral"),
    ("codestral", "mistral"),
]

_FIELD_TYPES: dict[str, tuple[type, ...]] = {
    "model": (str,),
    "permission_mode": (str,),
    "outside_access": (str,),
    "max_steps": (int,),
    "max_tokens": (int,),
    "temperature": (int, float),
    "reasoning_effort": (str,),
    "context_window": (int,),
    "shell_timeout": (int,),
    "max_output_chars": (int,),
    "test_command": (str,),
    "allowed_commands": (list,),
    "theme": (str,),
    "auto_copy": (bool,),
    "mascot": (bool,),
    "web": (bool,),
    "skills": (bool,),
    "web_search_provider": (str,),
    "searxng_url": (str,),
    "native_web_search": (str,),
    "web_allowed_domains": (list,),
    "completion_gate": (bool,),
    "completion_gate_max_nudges": (int,),
    "diagnostics": (bool,),
    "diagnostics_timeout": (int,),
    "diagnostics_commands": (dict,),
    "parallel_tools": (bool,),
    "max_parallel_tools": (int,),
    "loop_detection": (bool,),
    "loop_warn_after": (int,),
    "loop_stop_after": (int,),
    "ask_user": (bool,),
    "max_questions": (int,),
    "expose_api_keys": (bool,),
    "auto_update": (str,),
}

RETIRED_KEYS = {
    "ui": "RBH Code always uses its full-screen interface (rbhcode web for the browser)",
    "icons": "status icons are chosen automatically",
}

_PROVIDER_FIELD_TYPES: dict[str, tuple[type, ...]] = {
    "type": (str,),
    "base_url": (str,),
    "api_key_env": (str,),
    "api_key": (str,),
    "default_model": (str,),
    "models": (list,),
    "context_window": (int,),
    "timeout": (int, float),
    "stream_usage": (bool,),
    "max_tokens_param": (str,),
    "headers": (dict,),
    "extra_body": (dict,),
    "reasoning_effort": (str,),
    "model_efforts": (dict,),
    "model_vision": (dict,),
}

PROJECT_SAFE_KEYS = {
    "model",
    "max_steps",
    "max_tokens",
    "temperature",
    "reasoning_effort",
    "context_window",
    "shell_timeout",
    "test_command",
}


def validate_effort(value: Any, where: str) -> str | None:
    try:
        return canonical_effort(value)
    except ValueError:
        raise ConfigError(
            f"{where}: reasoning effort must be '{AUTO}' or one of: {', '.join(LEVELS)}"
        ) from None

_ALWAYS_PROTECTED_ENV = frozenset({"RBHCODE_API_KEY", "TAVILY_API_KEY", "BRAVE_API_KEY", "BRAVE_SEARCH_API_KEY"})
_protected_env: set[str] = set(_ALWAYS_PROTECTED_ENV)
_expose_api_keys = False

PROVIDER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"}


def child_environ(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    if not _expose_api_keys:
        for name in _protected_env:
            env.pop(name, None)
    if extra:
        env.update(extra)
    return env


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(Path.home(), ".config")
    return Path(base) / "rbhcode"


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(Path.home(), ".local", "share")
    return Path(base) / "rbhcode"


def user_config_file() -> Path:
    return config_dir() / "config.toml"


def providers_file() -> Path:
    return config_dir() / "providers.toml"


_KEY_JUNK = re.compile(r"[\s\u00a0\u200b-\u200f\u2060\ufeff\x00-\x1f\x7f]+")
_KEY_PREFIX = re.compile(r"^(?:export\s+)?(?:[A-Za-z_][A-Za-z0-9_]*\s*=|authorization\s*:\s*)?\s*(?:bearer\s+)?", re.I)


def clean_api_key(raw: str | None) -> str:
    key = (raw or "").strip()
    if not key:
        return ""
    key = _KEY_PREFIX.sub("", key, count=1) if re.match(r"^(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\s*=|^(?:authorization\s*:|bearer\s)", key, re.I) else key
    key = key.strip().strip("\"'`")
    return _KEY_JUNK.sub("", key)


@dataclass
class ProviderConfig:
    name: str
    type: str
    base_url: str
    api_key_env: str | None = None
    api_key: str | None = None
    default_model: str | None = None
    models: list[str] = field(default_factory=list)
    context_window: int | None = None
    timeout: float = 600.0
    stream_usage: bool = True
    max_tokens_param: str = "max_tokens"
    headers: dict[str, str] = field(default_factory=dict)
    extra_body: dict[str, Any] = field(default_factory=dict)
    reasoning_effort: str | None = None
    model_efforts: dict[str, str] = field(default_factory=dict)
    model_vision: dict[str, bool] = field(default_factory=dict)
    builtin: bool = field(default=False, compare=False)

    def __post_init__(self) -> None:
        self.api_key_env = self.api_key_env or None
        self.api_key = self.api_key or None
        self.default_model = self.default_model or None
        if isinstance(self.models, list) and all(isinstance(m, str) for m in self.models):
            self.models = list(dict.fromkeys(m.strip() for m in self.models if m.strip()))
        if self.reasoning_effort is not None and not str(self.reasoning_effort).strip():
            self.reasoning_effort = None
        elif self.reasoning_effort is not None:
            self.reasoning_effort = validate_effort(self.reasoning_effort, f"Provider '{self.name}'")
        if isinstance(self.model_efforts, dict):
            cleaned: dict[str, str] = {}
            for model, value in self.model_efforts.items():
                if not isinstance(model, str) or not isinstance(value, str):
                    raise ConfigError(
                        f"Provider '{self.name}': model_efforts must map model names to effort levels")
                model = model.strip()
                if not model:
                    continue
                if not str(value).strip():
                    continue
                effort = validate_effort(value, f"Provider '{self.name}', model '{model}'")
                if effort is not None:
                    cleaned[model] = effort
            self.model_efforts = cleaned
        if isinstance(self.model_vision, dict):
            self.model_vision = {(m.strip() if isinstance(m, str) else m): v for m, v in self.model_vision.items()
                                 if not (isinstance(m, str) and not m.strip())}

    def resolve_api_key(self) -> str | None:
        if self.api_key:
            return clean_api_key(self.api_key) or None
        if self.api_key_env:
            return clean_api_key(os.environ.get(self.api_key_env)) or None
        return None

    @property
    def requires_key(self) -> bool:
        return self.api_key_env is not None or self.api_key is not None

    def resolve_headers(self) -> dict[str, str]:
        return {k: expand_env(str(v)) for k, v in self.headers.items()}

    def auth_status(self) -> str:
        if self.api_key:
            return "stored key"
        if self.api_key_env:
            return f"{self.api_key_env} set" if os.environ.get(self.api_key_env) else f"{self.api_key_env} missing"
        return "no key"

    def validate(self) -> None:
        if not PROVIDER_NAME_RE.match(self.name):
            raise ConfigError(
                f"Invalid provider name '{self.name}': use letters, digits, '.', '_' or '-' (no '/')"
            )
        if self.type not in PROVIDER_API_TYPES:
            raise ConfigError(f"Provider '{self.name}': type must be one of {PROVIDER_API_TYPES}")
        parsed = urlparse(self.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ConfigError(f"Provider '{self.name}': base_url must be an http(s) URL, got '{self.base_url}'")
        if self.timeout <= 0 or (self.context_window is not None and self.context_window <= 0):
            raise ConfigError(f"Provider '{self.name}': timeout and context_window must be positive")
        for k, v in self.headers.items():
            if not isinstance(v, str):
                raise ConfigError(f"Provider '{self.name}': header '{k}' must be a string")
        if not isinstance(self.models, list) or not all(isinstance(m, str) for m in self.models):
            raise ConfigError(f"Provider '{self.name}': models must be a list of strings")
        if self.reasoning_effort is not None:
            validate_effort(self.reasoning_effort, f"Provider '{self.name}'")
        if not isinstance(self.model_efforts, dict):
            raise ConfigError(f"Provider '{self.name}': model_efforts must be a table of model = effort")
        for model, effort in self.model_efforts.items():
            if not isinstance(model, str) or not isinstance(effort, str):
                raise ConfigError(f"Provider '{self.name}': model_efforts must map model names to effort levels")
            validate_effort(effort, f"Provider '{self.name}', model '{model}'")
        if not isinstance(self.model_vision, dict) or not all(
                isinstance(m, str) and isinstance(v, bool) for m, v in self.model_vision.items()):
            raise ConfigError(f"Provider '{self.name}': model_vision must be a table of model = true/false")

    def insecure_transport(self) -> bool:
        parsed = urlparse(self.base_url)
        return parsed.scheme == "http" and parsed.hostname not in _LOCAL_HOSTS and self.requires_key


MCP_TRANSPORTS = ("stdio", "http", "sse")
MCP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_MCP_FIELD_TYPES: dict[str, tuple[type, ...]] = {
    "type": (str,),
    "command": (str,),
    "args": (list,),
    "env": (dict,),
    "cwd": (str,),
    "url": (str,),
    "headers": (dict,),
    "enabled": (bool,),
    "auto_approve": (list,),
    "startup_timeout": (int, float),
    "tool_timeout": (int, float),
}


def expand_env(value: str) -> str:
    return _ENV_REF.sub(lambda m: os.environ.get(m.group(1), ""), value)


@dataclass
class MCPServerConfig:

    name: str
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    type: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    auto_approve: list[str] = field(default_factory=list)
    startup_timeout: float = 30.0
    tool_timeout: float = 120.0

    @property
    def transport(self) -> str:
        return self.type or ("stdio" if self.command else "http")

    def validate(self, source: Path | str) -> None:
        where = f"{source}: mcp_servers.{self.name}"
        if not MCP_NAME_RE.match(self.name):
            raise ConfigError(f"{where}: the name may use letters, digits, '-' and '_' (at most 32)")
        if bool(self.command) == bool(self.url):
            raise ConfigError(f"{where}: set either 'command' (a local server) or 'url' (a remote one)")
        if self.type is not None and self.type not in MCP_TRANSPORTS:
            raise ConfigError(f"{where}: type must be one of {MCP_TRANSPORTS}")
        if (self.transport == "stdio") != bool(self.command):
            raise ConfigError(f"{where}: type '{self.transport}' needs {'command' if self.transport == 'stdio' else 'url'}")
        if self.url:
            parsed = urlparse(self.url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ConfigError(f"{where}: url must be an http(s) URL")
        for key in ("args", "auto_approve"):
            if not all(isinstance(v, str) for v in getattr(self, key)):
                raise ConfigError(f"{where}: '{key}' must be a list of strings")
        for key in ("env", "headers"):
            if not all(isinstance(k, str) and isinstance(v, str) for k, v in getattr(self, key).items()):
                raise ConfigError(f"{where}: '{key}' must map names to strings")
        if self.startup_timeout <= 0 or self.tool_timeout <= 0:
            raise ConfigError(f"{where}: timeouts must be positive")


def apply_mcp_servers(servers: dict[str, MCPServerConfig], specs: Any, source: Path) -> None:
    if not isinstance(specs, dict):
        raise ConfigError(f"{source}: 'mcp_servers' must be a table")
    for name, spec in specs.items():
        if not isinstance(spec, dict):
            raise ConfigError(f"{source}: mcp_servers.{name} must be a table")
        unknown = set(spec) - set(_MCP_FIELD_TYPES)
        if unknown:
            raise ConfigError(f"{source}: mcp_servers.{name} has unknown keys {sorted(unknown)}; "
                              f"valid keys: {', '.join(_MCP_FIELD_TYPES)}")
        for key, value in spec.items():
            _check_type(f"mcp_servers.{name}.{key}", value, _MCP_FIELD_TYPES[key], source)
        server = MCPServerConfig(name=name, **spec)
        server.validate(source)
        servers[name] = server


def builtin_providers() -> dict[str, ProviderConfig]:
    return {n: ProviderConfig(name=n, builtin=True, **copy.deepcopy(p)) for n, p in BUILTIN_PROVIDERS.items()}


@dataclass
class Config:
    workspace: Path
    model: str | None = None
    permission_mode: str = DEFAULT_MODE
    outside_access: str = DEFAULT_OUTSIDE
    max_steps: int = 0
    max_tokens: int = 32768
    temperature: float | None = None
    reasoning_effort: str = AUTO
    context_window: int = 128_000
    shell_timeout: int = 120
    max_output_chars: int = 0
    test_command: str | None = None
    allowed_commands: list[str] = field(default_factory=list)
    theme: str | None = None
    auto_copy: bool = True
    mascot: bool = True
    web: bool = True
    skills: bool = True
    web_search_provider: str = "auto"
    searxng_url: str | None = None
    native_web_search: str = "auto"
    web_allowed_domains: list[str] = field(default_factory=list)
    completion_gate: bool = True
    completion_gate_max_nudges: int = 3
    diagnostics: bool = True
    diagnostics_timeout: int = 30
    diagnostics_commands: dict[str, str] = field(default_factory=dict)
    parallel_tools: bool = True
    max_parallel_tools: int = 8
    loop_detection: bool = True
    loop_warn_after: int = 3
    loop_stop_after: int = 5
    ask_user: bool = True
    max_questions: int = 3
    expose_api_keys: bool = False
    auto_update: str = "install"
    providers: dict[str, ProviderConfig] = field(default_factory=dict)
    mcp_servers: dict[str, MCPServerConfig] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def resolve_model(self) -> str | None:
        if self.model:
            return qualify_model(self.model, self.providers)
        for name, pc in self.providers.items():
            if pc.default_model and pc.requires_key and pc.resolve_api_key():
                return f"{name}/{pc.default_model}"
        return None


def qualify_model(model: str, providers: dict[str, ProviderConfig]) -> str:
    model = model.strip()
    provider, sep, rest = model.partition("/")
    if provider in providers:
        if sep and rest:
            return model
        default = providers[provider].default_model
        if default:
            return f"{provider}/{default}"
        raise ConfigError(f"Provider '{provider}' has no default_model; use '{provider}/<model-name>'")
    for prefix, name in MODEL_PREFIXES:
        if model.startswith(prefix) and name in providers:
            return f"{name}/{model}"
    raise ConfigError(
        f"Cannot determine provider for model '{model}'. Use 'provider/model', "
        f"where provider is one of: {', '.join(sorted(providers))}"
    )


def read_toml(path: Path) -> dict[str, Any]:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"Failed to read config {path}: {e}") from e


def _apply(cfg: Config, data: dict[str, Any], source: Path, trusted: bool) -> None:
    for key, value in data.items():
        if key == "providers":
            if not trusted:
                cfg.warnings.append(f"{source}: 'providers' ignored (only allowed in user config)")
                continue
            apply_providers(cfg.providers, value, source, cfg.warnings)
            continue
        if key == "mcp_servers":
            # A project config must never start programs or contact servers.
            if not trusted:
                cfg.warnings.append(f"{source}: 'mcp_servers' ignored (only allowed in your user config, "
                                    f"{user_config_file()})")
                continue
            apply_mcp_servers(cfg.mcp_servers, value, source)
            continue
        if key in RETIRED_KEYS:
            cfg.warnings.append(f"{source}: '{key}' is no longer used ({RETIRED_KEYS[key]}); you can remove it")
            continue
        if key not in _FIELD_TYPES:
            cfg.warnings.append(f"{source}: unknown key '{key}' ignored")
            continue
        if not trusted and key not in PROJECT_SAFE_KEYS:
            cfg.warnings.append(f"{source}: '{key}' ignored (not allowed in project config)")
            continue
        _check_type(key, value, _FIELD_TYPES[key], source)
        if key in ("allowed_commands", "web_allowed_domains") and not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{source}: '{key}' must be a list of strings")
        if key == "diagnostics_commands":
            if not all(isinstance(k, str) and k.startswith(".") and isinstance(v, str) for k, v in value.items()):
                raise ConfigError(f"{source}: 'diagnostics_commands' must map extensions like \".ts\" to command strings")
            value = {k.lower(): v for k, v in value.items()}
        setattr(cfg, key, value)


def _check_type(key: str, value: Any, types: tuple[type, ...], source: Path) -> None:
    if bool in types:
        ok = isinstance(value, bool)
    else:
        ok = isinstance(value, types) and not isinstance(value, bool)
    if not ok:
        expected = " or ".join(t.__name__ for t in types)
        raise ConfigError(f"{source}: '{key}' must be {expected}, got {type(value).__name__}")


def apply_providers(
    providers: dict[str, ProviderConfig], specs: Any, source: Path, warnings: list[str] | None = None
) -> None:
    if not isinstance(specs, dict):
        raise ConfigError(f"{source}: 'providers' must be a table")
    for name, spec in specs.items():
        if not isinstance(spec, dict):
            raise ConfigError(f"{source}: providers.{name} must be a table")
        unknown = set(spec) - set(_PROVIDER_FIELD_TYPES)
        if unknown:
            raise ConfigError(
                f"{source}: providers.{name} has unknown keys {sorted(unknown)}; "
                f"valid keys: {', '.join(_PROVIDER_FIELD_TYPES)}"
            )
        for key, value in spec.items():
            _check_type(f"providers.{name}.{key}", value, _PROVIDER_FIELD_TYPES[key], source)
        if name in providers:
            pc = copy.deepcopy(providers[name])
            for key, value in spec.items():
                setattr(pc, key, value)
            pc.__post_init__()
        else:
            missing = {"type", "base_url"} - set(spec)
            if missing:
                raise ConfigError(f"{source}: new provider '{name}' needs {sorted(missing)}")
            pc = ProviderConfig(name=name, **spec)
        pc.validate()
        if warnings is not None and pc.insecure_transport():
            warnings.append(f"Provider '{name}' sends its API key over plain http to {pc.base_url}")
        providers[name] = pc


def _warn_if_exposed(path: Path, data: dict[str, Any], warnings: list[str]) -> None:
    has_key = any(isinstance(s, dict) and s.get("api_key") for s in (data.get("providers") or {}).values())
    if has_key and os.name != "nt" and path.stat().st_mode & 0o077:
        warnings.append(f"{path} contains API keys but is readable by other users; run: chmod 600 {path}")


def _adhoc_provider(cfg: Config, base_url: str | None, provider_type: str | None, api_key_env: str | None) -> None:
    base_url = base_url or os.environ.get("RBHCODE_BASE_URL")
    if not base_url:
        if provider_type or api_key_env:
            raise ConfigError("--provider-type/--api-key-env require --base-url")
        return
    if api_key_env is None and os.environ.get("RBHCODE_API_KEY"):
        api_key_env = "RBHCODE_API_KEY"
    pc = ProviderConfig(
        name=ADHOC_PROVIDER,
        type=provider_type or os.environ.get("RBHCODE_PROVIDER_TYPE") or "openai",
        base_url=base_url,
        api_key_env=api_key_env,
    )
    pc.validate()
    if pc.insecure_transport():
        cfg.warnings.append(f"The API key will be sent over plain http to {base_url}")
    cfg.providers[ADHOC_PROVIDER] = pc
    if not cfg.model:
        raise ConfigError("--base-url requires a model name (--model NAME or RBHCODE_MODEL)")
    if not cfg.model.startswith(f"{ADHOC_PROVIDER}/"):
        cfg.model = f"{ADHOC_PROVIDER}/{cfg.model}"


# Remembers which environment variables (API keys) must be hidden from commands the agent runs.
def _register_protected_env(cfg: Config) -> None:
    global _expose_api_keys
    _protected_env.clear()
    _protected_env.update(_ALWAYS_PROTECTED_ENV)
    _protected_env.update(p.api_key_env for p in cfg.providers.values() if p.api_key_env)
    _expose_api_keys = cfg.expose_api_keys


# Order of priority, lowest to highest: built in defaults, user config, project config, environment, command line.
# The project config is untrusted because a cloned repo can contain it, so it can only set safe keys.
def load_config(workspace: Path, overrides: dict[str, Any] | None = None) -> Config:
    overrides = dict(overrides or {})
    adhoc = {k: overrides.pop(k, None) for k in ("base_url", "provider_type", "api_key_env")}
    workspace = workspace.expanduser().resolve()
    if not workspace.is_dir():
        raise ConfigError(f"Workspace is not a directory: {workspace}")
    cfg = Config(workspace=workspace, providers=builtin_providers())
    for path in (user_config_file(), providers_file()):
        if path.is_file():
            data = read_toml(path)
            _warn_if_exposed(path, data, cfg.warnings)
            _apply(cfg, data, path, trusted=True)
    project_file = workspace / ".rbhcode" / "config.toml"
    if project_file.is_file():
        _apply(cfg, read_toml(project_file), project_file, trusted=False)
    if os.environ.get("RBHCODE_MODEL"):
        cfg.model = os.environ["RBHCODE_MODEL"]
    for key, value in overrides.items():
        if value is not None:
            setattr(cfg, key, value)
    _adhoc_provider(cfg, **adhoc)
    if cfg.permission_mode not in PERMISSION_MODES:
        raise ConfigError(f"Invalid permission_mode '{cfg.permission_mode}'; use one of {PERMISSION_MODES}")
    if cfg.outside_access not in OUTSIDE_MODES:
        raise ConfigError(f"Invalid outside_access '{cfg.outside_access}'; use one of {OUTSIDE_MODES}")
    cfg.reasoning_effort = validate_effort(cfg.reasoning_effort, "reasoning_effort") or AUTO
    if cfg.max_steps < 0:
        raise ConfigError("max_steps must be 0 (unlimited) or positive")
    if cfg.max_tokens < 1 or cfg.shell_timeout < 1:
        raise ConfigError("max_tokens and shell_timeout must be positive")
    if cfg.max_output_chars < 0:
        raise ConfigError("max_output_chars must be 0 (no limit) or positive")
    if cfg.max_questions < 0:
        raise ConfigError("max_questions must be 0 or more")
    for key in ("completion_gate_max_nudges", "diagnostics_timeout", "max_parallel_tools", "loop_warn_after"):
        if getattr(cfg, key) < 1:
            raise ConfigError(f"{key} must be at least 1")
    if cfg.loop_stop_after <= cfg.loop_warn_after:
        raise ConfigError("loop_stop_after must be greater than loop_warn_after")
    if cfg.max_tokens > cfg.context_window // 2:
        cfg.warnings.append(
            f"max_tokens ({cfg.max_tokens}) is more than half of context_window ({cfg.context_window}): the "
            "reply shares the window with the prompt, so a huge max_tokens does not give longer answers. "
            "For local models (Ollama) use 4096-16384 and set context_window to the server's real size."
        )
    if cfg.web_search_provider not in WEB_SEARCH_PROVIDERS:
        raise ConfigError(
            f"Invalid web_search_provider '{cfg.web_search_provider}'; use one of {WEB_SEARCH_PROVIDERS}"
        )
    if cfg.native_web_search not in NATIVE_WEB_SEARCH_MODES:
        raise ConfigError(
            f"Invalid native_web_search '{cfg.native_web_search}'; use one of {NATIVE_WEB_SEARCH_MODES}"
        )
    if cfg.auto_update not in UPDATE_MODES:
        raise ConfigError(f"Invalid auto_update '{cfg.auto_update}'; use one of {UPDATE_MODES}")
    if cfg.searxng_url:
        parsed = urlparse(cfg.searxng_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ConfigError(f"searxng_url must be an http(s) URL, got '{cfg.searxng_url}'")
    if cfg.test_command and project_file.is_file() and "test_command" in read_toml(project_file):
        cfg.warnings.append(
            f"{project_file} sets test_command ({cfg.test_command!r}); it runs when the agent runs the tests "
            "(you are asked first unless the mode is auto). Check it before approving."
        )
    _register_protected_env(cfg)
    return cfg
