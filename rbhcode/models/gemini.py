
from __future__ import annotations

import copy
import json
import re
from typing import Any, Iterator
from urllib.parse import quote

from rbhcode.attachments import image_placeholder, load_image
from rbhcode.models.base import (
    Message,
    Provider,
    ProviderError,
    StreamEnd,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolDelta,
    ToolSpec,
    Usage,
    estimate_tokens,
)
from rbhcode.tokens import estimate_payload_tokens
from rbhcode.reasoning import EffortSupport, effort_error, support_for

SKIP_SIGNATURE = "skip_thought_signature_validator"

EMPTY_REPLY_RETRIES = 2
_RETRY_FINISH = {None, "", "STOP", "OTHER", "MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"}
_BLOCKED_FINISH = {
    "SAFETY", "RECITATION", "LANGUAGE", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY",
}

_REQUEST_ONLY_KEYS = {"contents", "systemInstruction", "tools"}


def _model_major(model: str) -> int | None:
    m = re.search(r"gemini-(\d+)", model)
    return int(m.group(1)) if m else None


def requires_signature(model: str) -> bool:
    major = _model_major(model)
    return major is None or major >= 3


def supports_thinking_summaries(model: str) -> bool:
    name = model.removeprefix("models/")
    if "image" in name:
        return False
    if re.fullmatch(r"gemini-(flash|pro)(-lite)?-latest", name):
        return True
    major = _model_major(name)
    return major is not None and (major >= 3 or name.startswith("gemini-2.5"))


def _model_path(model: str) -> str:
    return model if model.startswith(("models/", "tunedModels/")) else f"models/{model}"


def _signature(extra: dict[str, Any] | None) -> str | None:
    google = extra.get("google") if isinstance(extra, dict) else None
    sig = google.get("thought_signature") if isinstance(google, dict) else None
    return sig if isinstance(sig, str) and sig else None


def _text_signature(reasoning: list[dict[str, Any]]) -> str | None:
    for block in reasoning:
        if isinstance(block, dict) and block.get("type") == "thought_signature" and block.get("signature"):
            return str(block["signature"])
    return None


_SCHEMA_KEYS = {
    "type", "format", "title", "description", "nullable", "enum", "items", "properties", "required",
    "minItems", "maxItems", "minimum", "maximum", "minLength", "maxLength", "pattern", "anyOf",
}


def convert_schema(schema: Any) -> Any:
    if not isinstance(schema, dict):
        return schema
    src = dict(schema)
    if "oneOf" in src and "anyOf" not in src:
        src["anyOf"] = src.pop("oneOf")
    out: dict[str, Any] = {}
    for key, value in src.items():
        if key not in _SCHEMA_KEYS:
            continue
        if key == "type" and isinstance(value, list):
            kinds = [v for v in value if v != "null"]
            if "null" in value:
                out["nullable"] = True
            value = kinds[0] if kinds else "string"
        if key == "properties" and isinstance(value, dict):
            value = {k: convert_schema(v) for k, v in value.items()}
        elif key == "items":
            value = convert_schema(value)
        elif key == "anyOf" and isinstance(value, list):
            value = [convert_schema(v) for v in value]
        elif key == "enum" and isinstance(value, list):
            value = [str(v) for v in value]
            out["type"] = "string"
        out.setdefault(key, value)
    props = out.get("properties")
    if isinstance(props, dict) and isinstance(out.get("required"), list):
        out["required"] = [r for r in out["required"] if r in props]
        if not out["required"]:
            del out["required"]
    return out


def convert_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    decls: list[dict[str, Any]] = []
    for t in tools:
        decl: dict[str, Any] = {"name": t.name, "description": t.description or t.name}
        schema = convert_schema(t.parameters)
        if isinstance(schema, dict) and schema.get("properties"):
            decl["parameters"] = schema
        decls.append(decl)
    return [{"functionDeclarations": decls}] if decls else []


def _image_parts(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for ref in refs:
        loaded = load_image(ref)
        if loaded is None:
            parts.append({"text": image_placeholder(ref)})
        else:
            media_type, data = loaded
            parts.append({"inlineData": {"mimeType": media_type, "data": data}})
    return parts


def _assistant_parts(m: Message, source: str | None, dummy_signature: bool) -> list[dict[str, Any]]:
    same_source = m.reasoning_source is None or source is None or m.reasoning_source == source
    parts: list[dict[str, Any]] = []
    if m.content:
        text_part: dict[str, Any] = {"text": m.content}
        sig = _text_signature(m.reasoning) if same_source else None
        if sig:
            text_part["thoughtSignature"] = sig
        parts.append(text_part)
    for i, tc in enumerate(m.tool_calls):
        part: dict[str, Any] = {"functionCall": {"name": tc.name, "args": tc.arguments or {}}}
        sig = _signature(tc.extra_content) if same_source else None
        if sig is None and i == 0 and dummy_signature:
            sig = SKIP_SIGNATURE
        if sig:
            part["thoughtSignature"] = sig
        parts.append(part)
    return parts or [{"text": "(no content)"}]


def convert_messages(messages: list[Message], source: str | None = None, dummy_signature: bool = True) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    names: dict[str, str] = {}
    order: dict[str, int] = {}

    def add(role: str, parts: list[dict[str, Any]]) -> None:
        if out and out[-1]["role"] == role:
            out[-1]["parts"].extend(parts)
        else:
            out.append({"role": role, "parts": parts})

    i = 0
    while i < len(messages):
        m = messages[i]
        if m.role == "user":
            parts = _image_parts(m.images)
            if m.content or not parts:
                parts.append({"text": m.content or "(empty)"})
            add("user", parts)
        elif m.role == "assistant":
            names = {tc.id: tc.name for tc in m.tool_calls}
            order = {tc.id: n for n, tc in enumerate(m.tool_calls)}
            add("model", _assistant_parts(m, source, dummy_signature))
        else:
            run = []
            while i < len(messages) and messages[i].role == "tool":
                run.append(messages[i])
                i += 1
            i -= 1
            run.sort(key=lambda r: order.get(r.tool_call_id or "", len(order)))
            parts = []
            pictures: list[dict[str, Any]] = []
            for r in run:
                body = {"error": r.content or "(no output)"} if r.is_error else {"output": r.content or "(no output)"}
                parts.append({"functionResponse": {"name": names.get(r.tool_call_id or "") or r.name or "tool",
                                                   "response": body}})
                if r.images and not r.is_error:
                    pictures.extend(r.images)
            if pictures:
                parts.append({"text": "[Image(s) returned by the tool call(s) above:]"})
                parts.extend(_image_parts(pictures))
            add("user", parts)
        i += 1
    return out


def _deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> None:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)


class _Turn:

    def __init__(self) -> None:
        self.text: list[str] = []
        self.thought_chars = 0
        self.calls: list[ToolCall] = []
        self.text_signature: str | None = None
        self.finish: str | None = None
        self.finish_message: str = ""
        self.block_reason: str | None = None
        self.usage = Usage()

    @property
    def empty(self) -> bool:
        return not ("".join(self.text).strip() or self.calls or self.thought_chars)


class GeminiProvider(Provider):
    _no_thoughts = False

    def _effort_support_for_model(self) -> EffortSupport:
        return support_for("gemini", self.model, provider_name=self.name, base_url=self.config.base_url)

    def _apply_effort(self, payload: dict[str, Any]) -> None:
        self._effort_added = False
        if not self.effort or self._effort_rejected:
            return
        if self.effort_support.mode == "level":
            key: str = "thinkingLevel"
            value: Any = self.effort
        elif self.effort_support.mode == "budget":
            key = "thinkingBudget"
            value = self.effort_support.budgets.get(self.effort)
            if value is None:
                return
            limit = self.effective_max_tokens
            if value > 0:
                room = limit - 1024
                if room < 128:
                    return
                value = min(value, room)
        else:
            return
        gen = payload.setdefault("generationConfig", {})
        if not isinstance(gen, dict):
            return
        config = gen.get("thinkingConfig")
        if config is None:
            config = gen["thinkingConfig"] = {}
        if not isinstance(config, dict) or "thinkingLevel" in config or "thinkingBudget" in config:
            return
        config[key] = value
        self._effort_added = True

    def _retry_payload(self, payload: dict[str, Any], error: ProviderError) -> dict[str, Any] | None:
        gen = payload.get("generationConfig")
        config = gen.get("thinkingConfig") if isinstance(gen, dict) else None
        if not isinstance(config, dict):
            return None
        text = str(error).lower()
        effort_keys = [key for key in ("thinkingLevel", "thinkingBudget") if key in config]
        named = effort_error(
            error, "thinkinglevel", "thinking level", "thinking_level", "thinkingbudget", "thinking budget",
            "thinking_budget", "reasoning effort", "reasoning_effort",
        )
        named_thoughts = "includethoughts" in text or "include_thoughts" in text
        generic_thinking = ("thinking" in text or "thought" in text) and "signature" not in text
        has_thoughts = bool(config.get("includeThoughts"))
        drop_effort = False
        drop_thoughts = False
        if named_thoughts and has_thoughts:
            drop_thoughts = True
        elif named and effort_keys and self._effort_added:
            drop_effort = True
        elif generic_thinking:
            if effort_keys and self._effort_added:
                drop_effort = True
            elif has_thoughts:
                drop_thoughts = True
        if not drop_thoughts and not drop_effort:
            return None
        retry = copy.deepcopy(payload)
        retry_config = retry["generationConfig"]["thinkingConfig"]
        if drop_thoughts:
            retry_config.pop("includeThoughts", None)
            self._no_thoughts = True
        if drop_effort:
            for key in effort_keys:
                retry_config.pop(key, None)
            self._effort_rejected = True
        if not retry_config:
            retry["generationConfig"].pop("thinkingConfig", None)
        return retry

    def _api_base(self) -> str:
        base = self.config.base_url.rstrip("/")
        if base.endswith("/openai"):
            base = base[: -len("/openai")]
        if "://" in base and "/" not in base.split("://", 1)[1]:
            base += "/v1beta"
        return base

    def _url(self, path: str) -> str:
        return self._api_base() + path

    def headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            # Sent as a header, not ?key=, so the key never lands in URLs or logs.
            headers["x-goog-api-key"] = self.api_key
        headers.update(self.config.resolve_headers())
        return headers

    def build_payload(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> dict[str, Any]:
        gen: dict[str, Any] = {"maxOutputTokens": self.effective_max_tokens}
        if self.temperature is not None:
            gen["temperature"] = self.temperature
        if supports_thinking_summaries(self.model) and not self._no_thoughts:
            gen["thinkingConfig"] = {"includeThoughts": True}
        payload: dict[str, Any] = {
            "contents": convert_messages(messages, self.id, requires_signature(self.model)),
            "systemInstruction": {"parts": [{"text": system}]},
            "generationConfig": gen,
        }
        specs = convert_tools(tools)
        if specs:
            payload["tools"] = specs
        payload = self._apply_extra_body(payload)
        self._apply_effort(payload)
        return payload

    def _apply_extra_body(self, payload: dict[str, Any]) -> dict[str, Any]:
        _deep_merge(payload, {k: v for k, v in self.config.extra_body.items() if k not in _REQUEST_ONLY_KEYS})
        if self._no_thoughts:
            gen = payload.get("generationConfig")
            cfg = gen.get("thinkingConfig") if isinstance(gen, dict) else None
            if isinstance(cfg, dict):
                cfg.pop("includeThoughts", None)
                if not cfg:
                    gen.pop("thinkingConfig", None)
        return payload

    def list_models(self) -> list[str]:
        names: set[str] = set()
        token = ""
        for _ in range(20):
            url = self._url("/models?pageSize=1000" + (f"&pageToken={quote(token)}" if token else ""))
            data = self._get_json(url, self.headers())
            for m in data.get("models", []) if isinstance(data, dict) else []:
                if not isinstance(m, dict) or not m.get("name"):
                    continue
                if "generateContent" in (m.get("supportedGenerationMethods") or ["generateContent"]):
                    names.add(str(m["name"]).removeprefix("models/"))
            token = data.get("nextPageToken") if isinstance(data, dict) else ""
            if not token:
                break
        return sorted(names)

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
                retry = self._retry_payload(current, e)
                if retry is None:
                    raise
                current = retry
                attempts += 1


    def stream(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> Iterator[StreamEvent]:
        payload = self.build_payload(system, messages, tools)
        url = self._url(f"/{_model_path(self.model)}:streamGenerateContent?alt=sse")
        headers = self.headers()

        total = Usage()
        turn = _Turn()
        for attempt in range(EMPTY_REPLY_RETRIES + 1):
            turn = _Turn()
            yield from self._run(url, headers, payload, turn)
            total.add(turn.usage)
            if turn.empty and turn.finish in _RETRY_FINISH and not turn.block_reason and attempt < EMPTY_REPLY_RETRIES:
                continue
            break

        if turn.empty:
            reason = turn.block_reason or turn.finish
            if turn.block_reason or turn.finish in _BLOCKED_FINISH or turn.finish == "MALFORMED_FUNCTION_CALL":
                detail = f" ({turn.finish_message})" if turn.finish_message else ""
                raise ProviderError(f"{self.name}: Gemini returned no answer: {reason}{detail}")

        content = "".join(turn.text)
        reasoning: list[dict[str, Any]] = []
        if turn.text_signature:
            reasoning.append({"type": "thought_signature", "signature": turn.text_signature})
        signed = bool(reasoning) or any(tc.extra_content for tc in turn.calls)
        message = Message("assistant", content, tool_calls=turn.calls, reasoning=reasoning,
                          reasoning_source=self.id if signed else None)
        if not (total.input_tokens or total.output_tokens):
            written = len(content) + turn.thought_chars + sum(len(json.dumps(tc.arguments)) + len(tc.name) for tc in turn.calls)
            total = Usage(estimate_payload_tokens(payload), estimate_tokens(written), estimated=True)
        else:
            total.last_input = turn.usage.input_tokens
            total.last_request = turn.usage.input_tokens + turn.usage.output_tokens
        stop = "length" if turn.finish == "MAX_TOKENS" else ("tool_calls" if turn.calls else (turn.finish or "stop").lower())
        yield StreamEnd(message, total, stop)

    def _run(self, url: str, headers: dict[str, str], payload: dict[str, Any], turn: _Turn) -> Iterator[StreamEvent]:
        for _event, data in self._events(url, headers, payload):
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                raise ProviderError(f"{self.name} stream error: {chunk['error']}")
            usage = chunk.get("usageMetadata")
            if isinstance(usage, dict) and (usage.get("promptTokenCount") or usage.get("candidatesTokenCount")):
                turn.usage = Usage(
                    (usage.get("promptTokenCount") or 0) + (usage.get("toolUsePromptTokenCount") or 0),
                    (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0),
                )
            feedback = chunk.get("promptFeedback")
            if isinstance(feedback, dict) and feedback.get("blockReason"):
                turn.block_reason = str(feedback["blockReason"])
                turn.finish_message = str(feedback.get("blockReasonMessage") or "")
            candidates = chunk.get("candidates") or []
            cand = candidates[0] if candidates and isinstance(candidates[0], dict) else {}
            for part in (cand.get("content") or {}).get("parts") or []:
                if isinstance(part, dict):
                    yield from self._part(part, turn)
            if cand.get("finishReason"):
                turn.finish = str(cand["finishReason"])
                turn.finish_message = str(cand.get("finishMessage") or turn.finish_message)

    def _part(self, part: dict[str, Any], turn: _Turn) -> Iterator[StreamEvent]:
        sig = part.get("thoughtSignature") or part.get("thought_signature")
        call = part.get("functionCall") or part.get("function_call")
        if isinstance(call, dict):
            extra = {"google": {"thought_signature": sig}} if sig else None
            args = call.get("args")
            tc = ToolCall.from_raw(call.get("id"), str(call.get("name") or ""), args if args is not None else {}, extra)
            if tc.name:
                turn.calls.append(tc)
                yield ToolDelta(tc.name, 0)
                dumped = json.dumps(tc.arguments)
                yield ToolDelta(tc.name, len(dumped), dumped)
            return
        text = part.get("text")
        if isinstance(text, str) and part.get("thought"):
            if text:
                turn.thought_chars += len(text)
                yield ThinkingDelta(text)
            return
        if isinstance(text, str) and text:
            turn.text.append(text)
            yield TextDelta(text)
        if sig:
            turn.text_signature = str(sig)
