
from __future__ import annotations

import ipaddress
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse, urlunparse

from rbhcode.config import Config, ConfigError, ProviderConfig, builtin_providers
from rbhcode.models import ProviderError, TextDelta, provider_class
from rbhcode.models.base import Message, Provider
from rbhcode.provider_store import ProviderStore

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"}


def _is_private_host(host: str | None) -> bool:
    if not host:
        return False
    if host in _LOCAL_HOSTS or host.endswith(".local") or "." not in host:
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


_PARTIAL_SCHEME = re.compile(r"^(?:h|ht|htt|https?)(?::|:/|://)?$", re.I)


def normalize_base_url(url: str, api_type: str = "openai") -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if _PARTIAL_SCHEME.match(url):
        return ""
    if "://" not in url:
        host = urlparse("//" + url).hostname
        url = ("http://" if _is_private_host(host) else "https://") + url
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    for tail in ("/chat/completions", "/messages", "/models"):
        if path.endswith(tail):
            path = path[: -len(tail)]
            break
    if api_type == "anthropic":
        if path.endswith("/v1"):
            path = path[:-3]
    elif api_type == "gemini":
        if path.endswith("/openai"):
            path = path[: -len("/openai")]
        path = path or "/v1beta"
    elif not path:
        path = "/v1"
    return urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))


def friendly_error(error: Exception | str, base_url: str = "") -> str:
    text = str(error)
    host = urlparse(base_url).netloc or base_url or "the server"
    low = text.lower()
    if "connecterror" in low or "connection refused" in low or "name or service not known" in low or "nodename" in low:
        return f"Cannot connect to {host}. Is the server running, and is the address right?"
    if "timeout" in low or "timed out" in low:
        return f"Timed out talking to {host}. Check the address, VPN and firewall."
    if "error 401" in low or "error 403" in low:
        return "The server rejected the API key (401/403). Check the key."
    if "error 404" in low:
        return "The server answered but has no such endpoint (404). Check the URL (is /v1 missing?)."
    if "error 429" in low:
        return "Rate limited by the server (429). Try again in a moment."
    text = " ".join(text.split())
    return text[:220] + ("…" if len(text) > 220 else "")


def build_provider(pc: ProviderConfig, model: str = "_") -> Provider:
    cls = provider_class(pc)
    if cls is None:
        raise ConfigError(f"Unsupported provider type '{pc.type}'")
    return cls(pc, model, max_tokens=64, timeout=pc.timeout)


def discover_models(pc: ProviderConfig) -> list[str]:
    provider = build_provider(pc)
    try:
        return provider.list_models()
    except ProviderError as e:
        raise ProviderError(friendly_error(e, pc.base_url)) from e
    finally:
        provider.close()


@dataclass
class TestResult:
    __test__ = False
    ok: bool
    seconds: float
    message: str


def check_connection(pc: ProviderConfig, model: str) -> TestResult:
    start = time.monotonic()
    reply = ""
    try:
        provider = build_provider(pc, model)
        try:
            for event in provider.stream("You are a connectivity test.", [Message("user", "Reply with exactly: OK")], []):
                if isinstance(event, TextDelta):
                    reply += event.text
        finally:
            provider.close()
    except (ProviderError, ConfigError) as e:
        return TestResult(False, time.monotonic() - start, friendly_error(e, pc.base_url))
    except Exception as e:
        return TestResult(False, time.monotonic() - start, friendly_error(repr(e), pc.base_url))
    shown = " ".join(reply.split())[:60]
    return TestResult(True, time.monotonic() - start, f"replied {shown!r}" if shown else "connected")


class ProviderService:
    def __init__(self, config: Config):
        self.config = config

    @property
    def providers(self) -> dict[str, ProviderConfig]:
        return self.config.providers

    def _store(self) -> ProviderStore:
        return ProviderStore()

    def origin(self, name: str) -> str:
        pc = self.providers.get(name)
        if pc is None:
            return "unknown"
        in_store = name in self._store().providers
        if in_store:
            return "modified" if pc.builtin else "custom"
        return "built-in" if pc.builtin else "config.toml"

    def save(self, name: str, fields: dict[str, Any]) -> ProviderConfig:
        pc = self._store().upsert(name, fields)
        self.providers[name] = pc
        return pc

    def add_model(self, name: str, model: str) -> bool:
        model = model.strip()
        pc = self.providers.get(name)
        if pc is None or not model or model == pc.default_model or model in pc.models:
            return False
        self.save(name, {"models": [*pc.models, model]})
        return True

    def remove_model(self, name: str, model: str) -> bool:
        model = model.strip()
        pc = self.providers.get(name)
        if pc is None or model not in pc.models:
            return False
        left = [m for m in pc.models if m != model]
        entry = self._store().providers.get(name)
        if not left and entry is not None and set(entry) <= {"models"}:
            self.remove(name)
        else:
            self.save(name, {"models": left})
        return True

    def can_remove(self, name: str) -> bool:
        return name in self._store().providers

    def remove(self, name: str) -> bool:
        store = self._store()
        if not store.remove(name):
            return False
        effective = store.effective_providers()
        if name in effective:
            self.providers[name] = effective[name]
        else:
            self.providers.pop(name, None)
        return True

    def builtin_names(self) -> set[str]:
        return set(builtin_providers())
