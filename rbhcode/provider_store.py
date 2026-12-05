
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from rbhcode.config import (
    clean_api_key,
    ConfigError,
    ProviderConfig,
    apply_providers,
    builtin_providers,
    providers_file,
    read_toml,
    user_config_file,
)

HEADER = (
    "# Managed by `rbhcode provider` (owner-only permissions).\n"
    "# Safe to edit by hand; settings here override ~/.config/rbhcode/config.toml.\n\n"
)
_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def _string(v: str) -> str:
    return json.dumps(v, ensure_ascii=False).replace("\x7f", "\\u007f")


def _key(k: str) -> str:
    return k if _BARE_KEY.match(k) else _string(k)


def _value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return _string(v)
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    if isinstance(v, dict):
        if not v:
            return "{}"
        return "{ " + ", ".join(f"{_key(k)} = {_value(x)}" for k, x in v.items()) + " }"
    raise ConfigError(f"Cannot store value of type {type(v).__name__}")


def _is_table(v: Any) -> bool:
    return isinstance(v, dict) and bool(v)


def _emit(out: list[str], path: list[str], table: dict[str, Any]) -> None:
    for k, v in table.items():
        if not _is_table(v) and not (not path and k == "providers"):
            out.append(f"{_key(k)} = {_value(v)}\n")
    for k, v in table.items():
        if _is_table(v):
            sub = path + [_key(k)]
            if any(not _is_table(x) for x in v.values()):
                out.append(f"\n[{'.'.join(sub)}]\n")
            _emit(out, sub, v)


def dumps(data: dict[str, Any]) -> str:
    out = [HEADER]
    _emit(out, [], data)
    return "".join(out).rstrip("\n") + "\n"


class ProviderStore:
    def __init__(self, path: Path | None = None):
        self.path = path or providers_file()
        self.data: dict[str, Any] = read_toml(self.path) if self.path.is_file() else {}

    @property
    def providers(self) -> dict[str, dict[str, Any]]:
        return self.data.setdefault("providers", {})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(dumps(self.data))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, self.path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def effective_providers(self) -> dict[str, ProviderConfig]:
        providers = builtin_providers()
        user = user_config_file()
        if user.is_file():
            apply_providers(providers, read_toml(user).get("providers") or {}, user)
        apply_providers(providers, self.providers, self.path)
        return providers

    def upsert(self, name: str, fields: dict[str, Any]) -> ProviderConfig:
        if isinstance(fields.get("api_key"), str):
            fields = {**fields, "api_key": clean_api_key(fields["api_key"])}
        merged = {**self.providers.get(name, {}), **fields}
        providers = self.effective_providers()
        apply_providers(providers, {name: merged}, self.path)
        self.providers[name] = merged
        self.save()
        return providers[name]

    def remove(self, name: str) -> bool:
        if name not in self.providers:
            return False
        del self.providers[name]
        if self.data.get("model", "").split("/", 1)[0] == name:
            del self.data["model"]
        self.save()
        return True

    def set_default_model(self, model: str) -> None:
        self.data["model"] = model
        self.save()
