
from __future__ import annotations

import json
import random
import threading
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterator, Literal, Union

import httpx

from rbhcode.config import ProviderConfig
from rbhcode.reasoning import (
    EffortSupport,
    describe,
    resolve_effort,
    selection_for,
)


class ProviderError(Exception):
    pass


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    parse_error: str | None = None
    # Provider data (Gemini thought_signature) must be sent back unchanged, or the API returns HTTP 400.
    extra_content: dict[str, Any] | None = None
    # Display only, never sent to a model.
    preview: str | None = None
    approval: dict[str, Any] | None = None
    denied: bool = False

    @staticmethod
    def from_raw(
        call_id: str | None, name: str, raw_args: Any, extra_content: dict[str, Any] | None = None
    ) -> "ToolCall":
        call_id = call_id or f"call_{uuid.uuid4().hex[:24]}"
        extra = extra_content or None
        if isinstance(raw_args, dict):
            return ToolCall(call_id, name, raw_args, extra_content=extra)
        if raw_args is None or not str(raw_args).strip():
            return ToolCall(call_id, name, {}, extra_content=extra)
        try:
            args = json.loads(raw_args)
        except json.JSONDecodeError as e:
            return ToolCall(call_id, name, {}, parse_error=f"Invalid JSON in tool arguments: {e}", extra_content=extra)
        if not isinstance(args, dict):
            return ToolCall(call_id, name, {}, parse_error="Tool arguments must be a JSON object", extra_content=extra)
        return ToolCall(call_id, name, args, extra_content=extra)


@dataclass
class Message:
    role: Literal["user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    is_error: bool = False
    # Provider reasoning blocks must be sent back unchanged.
    reasoning: list[dict[str, Any]] = field(default_factory=list)
    reasoning_source: str | None = None
    images: list[dict[str, Any]] = field(default_factory=list)
    thinking: str = ""
    thinking_seconds: float | None = None
    task_seconds: float | None = None
    task_stopped: bool = False
    notices: list[dict[str, Any]] = field(default_factory=list)
    context_tokens: int | None = None
    context_source: str | None = None


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    estimated: bool = False
    last_request: int | None = None
    last_input: int | None = None

    @property
    def input_context(self) -> int:
        return self.last_input if self.last_input is not None else self.input_tokens

    @property
    def last_output(self) -> int:
        if self.last_request is not None and self.last_input is not None:
            return max(0, self.last_request - self.last_input)
        return self.output_tokens

    @property
    def context_tokens(self) -> int | None:
        if self.estimated:
            return None
        n = self.last_request if self.last_request is not None else self.input_tokens + self.output_tokens
        return n or None

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.estimated = self.estimated or other.estimated


def estimate_tokens(chars: int) -> int:
    return max(1, chars // 4) if chars > 0 else 0


def visible_tokens(message: "Message") -> int:
    chars = len(message.content or "") + sum(len(tc.name) + len(json.dumps(tc.arguments)) for tc in message.tool_calls)
    return estimate_tokens(chars)


@dataclass
class TextDelta:
    text: str


@dataclass
class ThinkingDelta:

    text: str


@dataclass
class ToolDelta:

    name: str
    chars: int = 0
    args: str = field(default="", compare=False)


@dataclass
class ReasoningAsReply:

    text: str


@dataclass
class ServerSearch:

    query: str
    results: int = 0
    error: str | None = None


@dataclass
class StreamEnd:
    message: Message
    usage: Usage
    stop_reason: str | None = None


StreamEvent = Union[TextDelta, ThinkingDelta, ToolDelta, ReasoningAsReply, ServerSearch, StreamEnd]

RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}
_RESERVED_BODY_KEYS = {"model", "messages", "system", "tools", "stream"}
_RETRYABLE_EXC = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.RemoteProtocolError,
    httpx.ReadError,
)


class _Retry(Exception):
    def __init__(self, delay: float | None, reason: str):
        self.delay = delay
        self.reason = reason


class Provider(ABC):
    def persisted_output(self, usage: "Usage", message: "Message") -> int:
        visible = visible_tokens(message)
        return min(usage.last_output, visible) if usage.last_output else visible

    def __init__(
        self,
        config: ProviderConfig,
        model: str,
        *,
        max_tokens: int = 32768,
        temperature: float | None = None,
        timeout: float = 600.0,
        max_retries: int = 4,
        client: httpx.Client | None = None,
        native_web_search: bool = False,
        reasoning_effort: str | None = None,
    ):
        self.config = config
        self.native_web_search = native_web_search
        self.name = config.name
        self.model = model
        self.max_tokens = max_tokens
        self.output_cap: int | None = None
        self.temperature = temperature
        self.max_retries = max_retries
        self.api_key = config.resolve_api_key()
        if config.requires_key and not self.api_key:
            raise ProviderError(
                f"Missing API key for provider '{config.name}': set the {config.api_key_env} environment "
                f"variable, or store one with `rbhcode provider add {config.name} --api-key`"
            )
        self.effort_support = self._effort_support_for_model()
        self.requested_effort = selection_for(
            self.model,
            provider_effort=config.reasoning_effort,
            model_efforts=config.model_efforts,
            global_effort=reasoning_effort,
            provider_name=config.name,
        )
        self.effort = resolve_effort(self.requested_effort, self.effort_support)
        self._effort_rejected = False
        self._effort_added = False
        self._effort_kind = ""
        self._client = client or httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0))
        self._abort = threading.Event()
        self._active_resp: httpx.Response | None = None

    def _effort_support_for_model(self) -> EffortSupport:
        return EffortSupport()

    def effort_info(self) -> dict[str, Any]:
        return {
            **describe(self.effort_support, self.requested_effort, self.effort),
            "model": self.id,
            "provider": self.name,
        }

    def begin_request(self) -> None:
        self._abort.clear()

    def abort(self) -> None:
        self._abort.set()
        resp = self._active_resp
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass

    @property
    def id(self) -> str:
        return f"{self.name}/{self.model}"

    @property
    def effective_max_tokens(self) -> int:
        return min(self.max_tokens, self.output_cap) if self.output_cap else self.max_tokens

    def detect_context_window(self, deep: bool = False) -> int | None:
        return None

    @abstractmethod
    def stream(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> Iterator[StreamEvent]:
        pass

    def list_models(self) -> list[str]:
        raise ProviderError(f"Provider '{self.name}' does not support listing models")

    def close(self) -> None:
        self._client.close()

    def _url(self, path: str) -> str:
        return self.config.base_url.rstrip("/") + path

    def _apply_extra_body(self, payload: dict[str, Any]) -> dict[str, Any]:
        for key, value in self.config.extra_body.items():
            if key not in _RESERVED_BODY_KEYS:
                payload[key] = value
        return payload

    def _get_json(self, url: str, headers: dict[str, str]) -> Any:
        try:
            resp = self._client.get(url, headers=headers, timeout=30.0)
        except httpx.HTTPError as e:
            raise ProviderError(f"{self.name}: could not reach {url}: {e!r}") from e
        if resp.status_code >= 400:
            raise ProviderError(f"{self.name} API error {resp.status_code}: {resp.text[:1000]}")
        try:
            return resp.json()
        except ValueError as e:
            raise ProviderError(f"{self.name}: invalid JSON from {url}") from e

    def _backoff(self, attempt: int) -> float:
        return min(30.0, (2**attempt) + random.uniform(0, 1))

    def _sse(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> Iterator[tuple[str | None, str]]:
        attempt = 0
        while True:
            yielded = False
            if self._abort.is_set():
                raise KeyboardInterrupt
            try:
                with self._client.stream("POST", url, headers=headers, json=payload) as resp:
                    self._active_resp = resp
                    if self._abort.is_set():
                        raise KeyboardInterrupt
                    if resp.status_code >= 400:
                        body = resp.read().decode("utf-8", errors="replace")
                        if resp.status_code in RETRYABLE_STATUS and attempt < self.max_retries:
                            raise _Retry(_retry_after(resp), f"HTTP {resp.status_code}")
                        raise ProviderError(f"{self.name} API error {resp.status_code}: {body[:2000]}")
                    event: str | None = None
                    data: list[str] = []
                    for line in resp.iter_lines():
                        if line == "":
                            if data:
                                yielded = True
                                yield event, "\n".join(data)
                            event, data = None, []
                            continue
                        if line.startswith(":"):
                            continue
                        key, _, value = line.partition(":")
                        if value.startswith(" "):
                            value = value[1:]
                        if key == "event":
                            event = value
                        elif key == "data":
                            data.append(value)
                    if data:
                        yield event, "\n".join(data)
                    return
            except _Retry as r:
                delay = r.delay if r.delay is not None else self._backoff(attempt)
            except _RETRYABLE_EXC as e:
                if self._abort.is_set():
                    raise KeyboardInterrupt from e
                if yielded or attempt >= self.max_retries:
                    raise ProviderError(f"{self.name} connection error: {e!r}") from e
                delay = self._backoff(attempt)
            except httpx.HTTPError as e:
                if self._abort.is_set():
                    raise KeyboardInterrupt from e
                raise ProviderError(f"{self.name} HTTP error: {e!r}") from e
            finally:
                self._active_resp = None
            attempt += 1
            if self._abort.wait(delay):
                raise KeyboardInterrupt


class ThinkTagSplitter:

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.thinking = False
        self._held = ""
        self._seen_text = False

    def feed(self, text: str) -> list[tuple[str, str]]:
        data, self._held = self._held + text, ""
        out: list[tuple[str, str]] = []
        while data:
            if self.thinking:
                tag, kind = self.CLOSE, "thinking"
            elif not self._seen_text:
                tag, kind = self.OPEN, "text"
            else:
                out.append(("text", data))
                break
            idx = data.find(tag)
            if idx != -1 and (self.thinking or data[:idx].strip() == ""):
                if idx:
                    out.append((kind, data[:idx]))
                data = data[idx + len(tag):]
                self.thinking = not self.thinking
                continue
            keep = 0
            for n in range(min(len(tag) - 1, len(data)), 0, -1):
                if tag.startswith(data[-n:]):
                    keep = n
                    break
            if keep and (self.thinking or data[:-keep].strip() == ""):
                data, self._held = data[:-keep], data[-keep:]
            if data:
                out.append((kind, data))
            break
        for kind, chunk in out:
            if kind == "text" and chunk.strip():
                self._seen_text = True
        return out

    def flush(self) -> list[tuple[str, str]]:
        held, self._held = self._held, ""
        return [("thinking" if self.thinking else "text", held)] if held else []


def _retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, min(float(value), 60.0))
    except ValueError:
        return None
