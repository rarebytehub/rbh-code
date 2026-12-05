from __future__ import annotations

import json
import os
import re
import threading
from typing import Any, Iterable

ENCODING = "o200k_base"
IMAGE_TOKENS = 1200
PER_MESSAGE = 4
MIN_CALIBRATION_TOKENS = 800

_MAX_DIRECT = 120_000
_SLICE = 20_000
_CACHE_MAX = 4096

_DEFAULT_FACTORS = {"anthropic": 1.15}

_lock = threading.Lock()
_encoder: Any = None
_state = "idle"
_cache: dict[tuple[int, int], int] = {}
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/=]{2000,}")


def _enabled() -> bool:
    return os.environ.get("RBHCODE_TIKTOKEN", "1").strip().lower() not in ("0", "false", "no", "off")


def _load() -> None:
    global _encoder, _state
    try:
        import tiktoken

        enc = tiktoken.get_encoding(ENCODING)
    except Exception:
        with _lock:
            _state = "unavailable"
        return
    with _lock:
        _encoder, _state = enc, "ready"


def warm_up() -> None:
    global _state
    with _lock:
        if _state != "idle":
            return
        if not _enabled():
            _state = "unavailable"
            return
        _state = "loading"
    threading.Thread(target=_load, name="rbhcode-tiktoken", daemon=True).start()


def backend() -> str:
    return "tiktoken" if _encoder is not None else "heuristic"


def _set_encoder(encoder: Any) -> None:
    global _encoder, _state
    with _lock:
        _encoder = encoder
        _state = "ready" if encoder is not None else "unavailable"
        _cache.clear()


def _heuristic(text: str) -> int:
    ascii_chars = len(text.encode("ascii", "ignore"))
    other = len(text) - ascii_chars
    return max(1, ascii_chars // 4 + (other * 2) // 3)


def _encode_len(enc: Any, text: str) -> int:
    if len(text) <= _MAX_DIRECT:
        return len(enc.encode(text, disallowed_special=()))
    # Very long text: encode three slices and scale, so one big file cannot stall the agent.
    mid = len(text) // 2
    parts = [text[:_SLICE], text[mid : mid + _SLICE], text[-_SLICE:]]
    sample = sum(len(p) for p in parts)
    tokens = sum(len(enc.encode(p, disallowed_special=())) for p in parts)
    return max(1, round(tokens * len(text) / sample))


def count_text(text: str) -> int:
    if not text:
        return 0
    enc = _encoder
    if enc is None:
        return _heuristic(text)
    key = (len(text), hash(text))
    hit = _cache.get(key)
    if hit is not None:
        return hit
    try:
        n = _encode_len(enc, text)
    except Exception:
        return _heuristic(text)
    if len(_cache) >= _CACHE_MAX:
        _cache.clear()
    _cache[key] = n
    return n


def count_json(value: Any) -> int:
    try:
        return count_text(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str))
    except (TypeError, ValueError):
        return 0


def estimate_payload_tokens(payload: Any) -> int:
    try:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return 0
    images = len(_BASE64_RUN.findall(raw))
    return count_text(_BASE64_RUN.sub("", raw)) + images * IMAGE_TOKENS


def count_messages(messages: Iterable[Any]) -> int:
    from rbhcode.attachments import estimate_image_tokens

    total = 0
    for m in messages:
        total += PER_MESSAGE + count_text(m.content or "")
        for tc in m.tool_calls:
            total += count_text(tc.name) + count_json(tc.arguments)
        total += sum(estimate_image_tokens(ref) for ref in m.images)
        if m.reasoning and m.tool_calls:
            total += sum(count_text(str(b.get("thinking") or "")) for b in m.reasoning if isinstance(b, dict))
    return total


def count_tools(specs: Iterable[Any]) -> int:
    return sum(count_text(s.name) + count_text(s.description) + count_json(s.parameters) for s in specs)


def default_factor(provider: Any) -> float:
    kind = type(provider).__name__.lower()
    for name, factor in _DEFAULT_FACTORS.items():
        if name in kind:
            return factor
    return 1.0


class Calibration:
    def __init__(self) -> None:
        self._factors: dict[str, float] = {}

    @staticmethod
    def key(provider_id: str) -> str:
        # A ratio measured against the heuristic does not fit tiktoken.
        return f"{provider_id}|{backend()}"

    def factor(self, provider: Any) -> float:
        return self._factors.get(self.key(provider.id), default_factor(provider))

    def observe(self, provider: Any, real: int, estimated: int) -> None:
        if real <= 0 or estimated < MIN_CALIBRATION_TOKENS:
            return
        seen = min(4.0, max(0.4, real / estimated))
        key = self.key(provider.id)
        old = self._factors.get(key)
        self._factors[key] = seen if old is None else (old + seen) / 2
