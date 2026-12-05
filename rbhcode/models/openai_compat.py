
from __future__ import annotations

import copy
import ipaddress
import json
from typing import Any, Iterator
from urllib.parse import urlparse

from rbhcode.attachments import image_placeholder, load_image
from rbhcode.models.base import (
    Message,
    Provider,
    ProviderError,
    ReasoningAsReply,
    StreamEnd,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ThinkTagSplitter,
    ToolCall,
    ToolDelta,
    ToolSpec,
    Usage,
    estimate_tokens,
)
from rbhcode.tokens import estimate_payload_tokens
from rbhcode.reasoning import EffortSupport, effort_error, is_openrouter, support_for


def _user_content(m: Message) -> str | list[dict[str, Any]]:
    if not m.images:
        return m.content
    parts: list[dict[str, Any]] = []
    if m.content:
        parts.append({"type": "text", "text": m.content})
    for ref in m.images:
        loaded = load_image(ref)
        if loaded is None:
            parts.append({"type": "text", "text": image_placeholder(ref)})
        else:
            media_type, data = loaded
            parts.append({"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{data}"}})
    return parts


def _tool_pictures(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = [{"type": "text", "text": "[Image(s) returned by the tool call(s) above:]"}]
    for ref in refs:
        loaded = load_image(ref)
        if loaded is None:
            parts.append({"type": "text", "text": image_placeholder(ref)})
        else:
            media_type, data = loaded
            parts.append({"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{data}"}})
    return parts


GEMINI_SKIP_SIGNATURE = "skip_thought_signature_validator"


def is_gemini_endpoint(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").lower()
    return host.endswith("generativelanguage.googleapis.com") or host.endswith("aiplatform.googleapis.com")


def _thought_signature(extra: dict[str, Any] | None) -> str | None:
    google = extra.get("google") if isinstance(extra, dict) else None
    sig = google.get("thought_signature") if isinstance(google, dict) else None
    return sig if isinstance(sig, str) and sig else None


def _is_complete_json(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except (TypeError, ValueError):
        return False


def _merge_extra(old: dict[str, Any] | None, new: Any) -> dict[str, Any] | None:
    if not isinstance(new, dict):
        return old
    merged = {k: (dict(v) if isinstance(v, dict) else v) for k, v in (old or {}).items()}
    for key, value in new.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key].update(value)
        else:
            merged[key] = value
    return merged


def convert_messages(system: str, messages: list[Message], *, gemini: bool = False) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    # Images returned by tools go right after the last tool message.
    pictures: list[dict[str, Any]] = []
    for m in messages:
        if pictures and m.role != "tool":
            out.append({"role": "user", "content": _tool_pictures(pictures)})
            pictures = []
        if m.role == "user":
            out.append({"role": "user", "content": _user_content(m)})
        elif m.role == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": m.content or None}
            if m.tool_calls:
                msg["tool_calls"] = [_tool_call_dict(tc, first=(i == 0), gemini=gemini) for i, tc in enumerate(m.tool_calls)]
            elif not m.content:
                msg["content"] = ""
            out.append(msg)
        elif m.role == "tool":
            out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content or "(no output)"})
            if m.images and not m.is_error:
                pictures.extend(m.images)
    if pictures:
        out.append({"role": "user", "content": _tool_pictures(pictures)})
    return out


def _tool_call_dict(tc: Any, *, first: bool, gemini: bool) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": tc.id,
        "type": "function",
        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
    }
    if gemini:
        extra = tc.extra_content
        if first and _thought_signature(extra) is None:
            extra = _merge_extra(extra, {"google": {"thought_signature": GEMINI_SKIP_SIGNATURE}})
        if extra:
            item["extra_content"] = extra
    return item


def convert_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
        for t in tools
    ]


def _is_local_host(host: str | None) -> bool:
    if not host:
        return False
    if host in {"localhost", "host.docker.internal"} or host.endswith(".local") or "." not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


class OpenAICompatProvider(Provider):
    _usage_rejected = False

    def _effort_support_for_model(self) -> EffortSupport:
        return support_for("openai", self.model, provider_name=self.name, base_url=self.config.base_url)

    def _uses_openrouter(self) -> bool:
        return is_openrouter(self.name, self.config.base_url)

    def _apply_effort(self, payload: dict[str, Any]) -> None:
        self._effort_added = False
        if not self.effort or self._effort_rejected or "reasoning_effort" in payload:
            return
        if self._uses_openrouter():
            reasoning = payload.get("reasoning")
            if reasoning is None:
                payload["reasoning"] = {"effort": self.effort}
                self._effort_added = True
            elif isinstance(reasoning, dict) and "effort" not in reasoning:
                reasoning["effort"] = self.effort
                self._effort_added = True
        elif "reasoning" not in payload:
            payload["reasoning_effort"] = self.effort
            self._effort_added = True

    def _strip_effort(self, payload: dict[str, Any]) -> dict[str, Any]:
        retry = copy.deepcopy(payload)
        if self._uses_openrouter():
            reasoning = retry.get("reasoning")
            if isinstance(reasoning, dict):
                reasoning.pop("effort", None)
                if not reasoning:
                    retry.pop("reasoning", None)
        else:
            retry.pop("reasoning_effort", None)
        return retry

    def build_payload(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": convert_messages(system, messages, gemini=is_gemini_endpoint(self.config.base_url)),
            "stream": True,
            self.config.max_tokens_param: self.effective_max_tokens,
        }
        if tools:
            payload["tools"] = convert_tools(tools)
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.config.stream_usage and not self._usage_rejected:
            payload["stream_options"] = {"include_usage": True}
        payload = self._apply_extra_body(payload)
        self._apply_effort(payload)
        return payload

    def headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        headers.update(self.config.resolve_headers())
        return headers

    def list_models(self) -> list[str]:
        data = self._get_json(self._url("/models"), self.headers())
        items = data.get("data", []) if isinstance(data, dict) else data
        return sorted(str(m.get("id")) for m in items if isinstance(m, dict) and m.get("id"))

    @staticmethod
    def _positive_int(value: Any) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None

    def detect_context_window(self, deep: bool = False) -> int | None:
        parsed = urlparse(self.config.base_url)
        root = f"{parsed.scheme}://{parsed.netloc}"
        local = _is_local_host(parsed.hostname)
        if local or "ollama" in self.name.lower() or parsed.port == 11434:
            found = self._probe_ollama(root)
            if found:
                return found
        if not deep:
            return None
        return self._probe_models_entry() or (self._probe_llamacpp(root) if local else None)

    def _probe_ollama(self, root: str) -> int | None:
        try:
            models = self._client.get(f"{root}/api/ps", timeout=3.0).json().get("models") or []
        except Exception:
            return None
        wanted = {self.model, f"{self.model}:latest"}
        for m in models:
            if isinstance(m, dict) and wanted & {m.get("name"), m.get("model")}:
                n = self._positive_int(m.get("context_length"))
                if n:
                    return n
        return None

    def _probe_models_entry(self) -> int | None:
        try:
            data = self._client.get(self._url("/models"), headers=self.headers(), timeout=3.0).json()
        except Exception:
            return None
        items = data.get("data", []) if isinstance(data, dict) else data
        for m in items if isinstance(items, list) else []:
            if not isinstance(m, dict) or m.get("id") != self.model:
                continue
            for key in ("max_model_len", "loaded_context_length", "context_length", "context_window",
                        "max_context_length", "n_ctx"):
                n = self._positive_int(m.get(key))
                if n:
                    return n
        return None

    def _probe_llamacpp(self, root: str) -> int | None:
        try:
            props = self._client.get(f"{root}/props", timeout=3.0).json()
            return self._positive_int(props["default_generation_settings"]["n_ctx"])
        except Exception:
            return None

    def _events(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> Iterator[tuple[str | None, str]]:
        current = payload
        attempts = 0
        while True:
            started = False
            try:
                for item in self._sse(url, headers, current):
                    started = True
                    yield item
                return
            except ProviderError as e:
                if started or attempts >= 2:
                    raise
                text = str(e)
                if "stream_options" in current and "stream_options" in text:
                    self._usage_rejected = True
                    current = {k: v for k, v in current.items() if k != "stream_options"}
                    attempts += 1
                    continue
                if self._effort_added and effort_error(e, "reasoning_effort", "reasoning effort", "reasoning"):
                    self._effort_rejected = True
                    current = self._strip_effort(current)
                    attempts += 1
                    continue
                raise

    def stream(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> Iterator[StreamEvent]:
        url = self._url("/chat/completions")
        headers = self.headers()
        payload = self.build_payload(system, messages, tools)

        text: list[str] = []
        thought: list[str] = []
        splitter = ThinkTagSplitter()
        calls: dict[int, dict[str, Any]] = {}
        usage = Usage()
        finish: str | None = None

        for _event, data in self._events(url, headers, payload):
            if data.strip() == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            if chunk.get("error"):
                raise ProviderError(f"{self.name} stream error: {chunk['error']}")
            if chunk.get("usage"):
                u = chunk["usage"]
                usage = Usage(u.get("prompt_tokens") or 0, u.get("completion_tokens") or 0)
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(reasoning, str) and reasoning:
                    thought.append(reasoning)
                    yield ThinkingDelta(reasoning)
                if delta.get("content"):
                    for kind, chunk in splitter.feed(delta["content"]):
                        if kind == "thinking":
                            thought.append(chunk)
                            yield ThinkingDelta(chunk)
                        else:
                            text.append(chunk)
                            yield TextDelta(chunk)
                for pos, tc in enumerate(delta.get("tool_calls") or []):
                    fn = tc.get("function") or {}
                    key = tc.get("index", pos)
                    slot = calls.get(key)
                    if slot is not None and (
                        (tc.get("id") and slot["id"] and tc["id"] != slot["id"])
                        or (fn.get("name") and slot["name"] and (fn["name"] != slot["name"] or _is_complete_json(slot["args"])))
                    ):
                        key = max(calls) + 1
                        slot = None
                    if slot is None:
                        slot = calls[key] = {"id": None, "name": "", "args": "", "extra": None}
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    slot["extra"] = _merge_extra(slot["extra"], tc.get("extra_content"))
                    if fn.get("name") and not slot["name"]:
                        slot["name"] = fn["name"]
                        yield ToolDelta(slot["name"], 0)
                        if slot["args"]:
                            yield ToolDelta(slot["name"], len(slot["args"]), slot["args"])
                    args = fn.get("arguments")
                    if isinstance(args, dict):
                        slot["args"] = json.dumps(args)
                        if slot["name"]:
                            yield ToolDelta(slot["name"], len(slot["args"]), slot["args"])
                    elif args:
                        slot["args"] += args
                        if slot["name"]:
                            yield ToolDelta(slot["name"], len(args), args)
                if choice.get("finish_reason"):
                    finish = choice["finish_reason"]

        for kind, chunk in splitter.flush():
            if kind == "thinking":
                thought.append(chunk)
                yield ThinkingDelta(chunk)
            else:
                text.append(chunk)
                yield TextDelta(chunk)
        content = "".join(text)
        tool_calls = [
            ToolCall.from_raw(s["id"], s["name"], s["args"], s["extra"]) for _, s in sorted(calls.items()) if s["name"]
        ]
        if not content.strip() and not tool_calls and "".join(thought).strip() and finish != "length":
            content = "".join(thought).strip()
            yield ReasoningAsReply(content)
        if not (usage.input_tokens or usage.output_tokens):
            written = len(content) + len("".join(thought)) + sum(len(s["args"]) + len(s["name"]) for s in calls.values())
            usage = Usage(estimate_payload_tokens(payload), estimate_tokens(written), estimated=True)
        yield StreamEnd(Message("assistant", content, tool_calls=tool_calls), usage, finish)
