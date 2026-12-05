
from __future__ import annotations

import copy
import json
from typing import Any, Iterator

from rbhcode.attachments import image_placeholder, load_image
from rbhcode.models.base import (
    Message,
    Provider,
    ProviderError,
    ServerSearch,
    StreamEnd,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolDelta,
    ToolSpec,
    Usage,
)
from rbhcode.reasoning import EffortSupport, effort_error, retains_thinking, support_for

API_VERSION = "2023-06-01"
_CACHE = {"type": "ephemeral"}

NATIVE_SEARCH_TOOL = "web_search_20250305"
NATIVE_SEARCH_NAME = "web_search"
NATIVE_SEARCH_MAX_USES = 5
MAX_PAUSES = 5
SOURCES_SHOWN = 8
_SEARCH_HINT = (
    "\nIf Anthropic's web search is not enabled for your organization (Console > Privacy settings), or you "
    'use a server that does not support it, set native_web_search = "off" in ~/.config/rbhcode/config.toml '
    "to search with the built-in web_search tool instead."
)


def _source_line(url: str, title: str) -> str:
    title = " ".join((title or url).replace("[", "(").replace("]", ")").split())
    return f"- [{title}]({url})"


def _image_blocks(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for ref in refs:
        loaded = load_image(ref)
        if loaded is None:
            blocks.append({"type": "text", "text": image_placeholder(ref)})
        else:
            media_type, data = loaded
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}})
    return blocks


def convert_messages(messages: list[Message], source: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "user":
            role, blocks = "user", _image_blocks(m.images)
            if m.content or not blocks:
                blocks.append({"type": "text", "text": m.content or "(empty)"})
        elif m.role == "tool":
            role = "user"
            content: Any = m.content or "(no output)"
            if m.images and not m.is_error:
                content = [{"type": "text", "text": content}, *_image_blocks(m.images)]
            blocks = [
                {
                    "type": "tool_result",
                    "tool_use_id": m.tool_call_id,
                    "content": content,
                    "is_error": m.is_error,
                }
            ]
        else:
            role, blocks = "assistant", []
            if m.reasoning and (source is None or m.reasoning_source == source):
                blocks.extend(m.reasoning)
            if m.content:
                blocks.append({"type": "text", "text": m.content})
            for tc in m.tool_calls:
                blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
            if not blocks:
                blocks.append({"type": "text", "text": "(no content)"})
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": blocks})
    return out


class AnthropicProvider(Provider):
    def persisted_output(self, usage: Usage, message: Message) -> int:
        if not message.reasoning:
            return usage.last_output
        if message.tool_calls or retains_thinking(self.model):
            return usage.last_output
        return super().persisted_output(usage, message)

    def _effort_support_for_model(self) -> EffortSupport:
        return support_for("anthropic", self.model, provider_name=self.name, base_url=self.config.base_url)

    def _budget_tokens(self) -> int | None:
        budget = self.effort_support.budgets.get(self.effort or "", 0)
        limit = self.effective_max_tokens
        if budget <= 0 or limit <= 1024:
            return None
        return min(budget, limit - 1)

    def _apply_effort(self, payload: dict[str, Any]) -> None:
        self._effort_added = False
        self._effort_kind = ""
        if not self.effort or self._effort_rejected:
            return
        added: list[str] = []
        if self.effort_support.mode == "effort":
            config = payload.get("output_config")
            if config is None:
                payload["output_config"] = {"effort": self.effort}
                added.append("output_config")
            elif isinstance(config, dict) and "effort" not in config:
                config["effort"] = self.effort
                added.append("output_config")
            if "thinking" not in payload:
                if self.effort_support.thinking_mode == "adaptive":
                    payload["thinking"] = {"type": "adaptive", "display": "summarized"}
                    added.append("thinking")
                elif self.effort_support.thinking_mode == "enabled":
                    budget = self._budget_tokens()
                    if budget is not None:
                        payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
                        added.append("thinking")
        elif self.effort_support.mode == "budget" and "thinking" not in payload:
            budget = self._budget_tokens()
            if budget is not None:
                payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
                added.append("thinking")
        self._effort_added = bool(added)
        self._effort_kind = "both" if len(added) == 2 else (added[0] if added else "")

    def _strip_effort(self, payload: dict[str, Any], error: BaseException | None = None) -> dict[str, Any]:
        retry = copy.deepcopy(payload)
        text = str(error).lower() if error is not None else ""
        drop_thinking = self._effort_kind in ("thinking", "both")
        drop_output = self._effort_kind in ("output_config", "both")
        if self._effort_kind == "both":
            if "thinking" in text or "adaptive" in text or "budget_tokens" in text:
                drop_thinking = drop_output = True
            elif "effort" in text or "output_config" in text:
                drop_thinking, drop_output = False, True
        if drop_thinking:
            thinking = retry.get("thinking")
            if (isinstance(thinking, dict) and "display" in thinking and "display" in text
                    and "budget_tokens" not in text and "adaptive" not in text):
                thinking.pop("display", None)
            else:
                retry.pop("thinking", None)
        if drop_output:
            config = retry.get("output_config")
            if isinstance(config, dict):
                config.pop("effort", None)
                if not config:
                    retry.pop("output_config", None)
        return retry

    def build_payload(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> dict[str, Any]:
        converted = convert_messages(messages, self.id)
        if converted:
            converted[-1]["content"][-1]["cache_control"] = _CACHE
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.effective_max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": _CACHE}],
            "messages": converted,
            "stream": True,
        }
        native = self.native_web_search and any(t.name == NATIVE_SEARCH_NAME for t in tools)
        own = [t for t in tools if not (native and t.name == NATIVE_SEARCH_NAME)]
        specs: list[dict[str, Any]] = []
        if native:
            specs.append({"type": NATIVE_SEARCH_TOOL, "name": NATIVE_SEARCH_NAME, "max_uses": NATIVE_SEARCH_MAX_USES})
        specs += [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in own]
        if specs:
            payload["tools"] = specs
            if own:
                specs[-1]["cache_control"] = _CACHE
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        payload = self._apply_extra_body(payload)
        self._apply_effort(payload)
        return payload

    def headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "anthropic-version": API_VERSION}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        headers.update(self.config.resolve_headers())
        return headers

    def list_models(self) -> list[str]:
        data = self._get_json(self._url("/v1/models?limit=1000"), self.headers())
        return sorted(str(m["id"]) for m in data.get("data", []) if isinstance(m, dict) and m.get("id"))

    def stream(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> Iterator[StreamEvent]:
        payload = self.build_payload(system, messages, tools)
        native = any(t.get("type") == NATIVE_SEARCH_TOOL for t in payload.get("tools", []))
        started = False
        try:
            for event in self._stream(payload, native):
                started = True
                yield event
        except ProviderError as e:
            if native and "web search" in str(e).lower().replace("_", " "):
                raise ProviderError(str(e) + _SEARCH_HINT) from None
            needles = ("effort", "output_config", "output config", "thinking", "adaptive") \
                if self.effort_support.mode == "effort" else ("thinking", "budget_tokens")
            if started or not self._effort_added or not effort_error(e, *needles):
                raise
            self._effort_rejected = True
            yield from self._stream(self._strip_effort(payload, e), native)

    def _stream(self, payload: dict[str, Any], native: bool) -> Iterator[StreamEvent]:
        url = self._url("/v1/messages")
        headers = self.headers()

        text: list[str] = []
        blocks: dict[int, dict[str, Any]] = {}
        thinking: dict[int, dict[str, Any]] = {}
        raw: dict[int, dict[str, Any]] = {}
        server_json: dict[int, str] = {}
        queries: dict[str, str] = {}
        sources: dict[str, str] = {}
        usage = Usage()
        stop: str | None = None
        offset = 0
        searched = False

        for _round in range(MAX_PAUSES + 1):
            seen = offset - 1
            base_in, base_out = usage.input_tokens, usage.output_tokens
            stop = None
            for _event, data in self._sse(url, headers, payload):
                try:
                    ev = json.loads(data)
                except json.JSONDecodeError:
                    continue
                kind = ev.get("type")
                index = offset + (ev.get("index") or 0)
                if kind == "message_start":
                    u = (ev.get("message") or {}).get("usage") or {}
                    usage.input_tokens = base_in + (
                        (u.get("input_tokens") or 0)
                        + (u.get("cache_read_input_tokens") or 0)
                        + (u.get("cache_creation_input_tokens") or 0)
                    )
                    usage.output_tokens = base_out + (u.get("output_tokens") or 0)
                elif kind == "content_block_start":
                    seen = max(seen, index)
                    block = ev.get("content_block") or {}
                    btype = block.get("type")
                    if btype == "tool_use":
                        blocks[index] = {"id": block.get("id"), "name": block.get("name", ""), "json": ""}
                        yield ToolDelta(block.get("name", ""), 0)
                    elif btype == "thinking":
                        thinking[index] = raw[index] = {"type": "thinking", "thinking": "", "signature": ""}
                    elif btype == "redacted_thinking":
                        thinking[index] = raw[index] = {"type": "redacted_thinking", "data": block.get("data", "")}
                    elif btype == "text":
                        raw[index] = {"type": "text", "text": ""}
                        if searched and text and not text[-1][-1:].isspace():
                            text.append("\n\n")
                            yield TextDelta("\n\n")
                        searched = False
                    elif btype == "server_tool_use":
                        raw[index] = {"type": "server_tool_use", "id": block.get("id"),
                                      "name": block.get("name"), "input": block.get("input") or {}}
                        server_json[index] = ""
                    elif btype == "web_search_tool_result":
                        raw[index] = block
                        searched = True
                        found = block.get("content")
                        query = queries.get(block.get("tool_use_id") or "", "")
                        if isinstance(found, dict):
                            yield ServerSearch(query, 0, str(found.get("error_code") or "error"))
                        else:
                            yield ServerSearch(query, len(found or []))
                elif kind == "content_block_delta":
                    delta = ev.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        text.append(delta["text"])
                        raw.setdefault(index, {"type": "text", "text": ""})["text"] += delta["text"]
                        yield TextDelta(delta["text"])
                    elif delta.get("type") == "citations_delta":
                        citation = delta.get("citation") or {}
                        raw.setdefault(index, {"type": "text", "text": ""}).setdefault("citations", []).append(citation)
                        if citation.get("url"):
                            sources.setdefault(citation["url"], citation.get("title") or "")
                    elif delta.get("type") == "thinking_delta" and index in thinking:
                        chunk = delta.get("thinking") or ""
                        thinking[index]["thinking"] += chunk
                        if chunk:
                            yield ThinkingDelta(chunk)
                    elif delta.get("type") == "signature_delta" and index in thinking:
                        thinking[index]["signature"] += delta.get("signature") or ""
                    elif delta.get("type") == "input_json_delta" and index in blocks:
                        part = delta.get("partial_json", "")
                        blocks[index]["json"] += part
                        yield ToolDelta(blocks[index]["name"], len(part), part)
                    elif delta.get("type") == "input_json_delta" and index in server_json:
                        server_json[index] += delta.get("partial_json", "")
                elif kind == "content_block_stop" and index in server_json:
                    try:
                        args = json.loads(server_json[index]) if server_json[index].strip() else raw[index]["input"]
                    except json.JSONDecodeError:
                        args = {}
                    if isinstance(args, dict):
                        raw[index]["input"] = args
                        queries[str(raw[index].get("id"))] = str(args.get("query") or "")
                elif kind == "message_delta":
                    stop = (ev.get("delta") or {}).get("stop_reason") or stop
                    out_tokens = (ev.get("usage") or {}).get("output_tokens")
                    if out_tokens:
                        usage.output_tokens = base_out + out_tokens
                elif kind == "error":
                    raise ProviderError(f"{self.name} stream error: {ev.get('error')}")
                elif kind == "message_stop":
                    break

            if stop != "pause_turn" or not native:
                break
            done = [b for i, b in sorted(raw.items()) if i >= offset and not (b["type"] == "text" and not b["text"])]
            payload = {**payload, "messages": [*payload["messages"], {"role": "assistant", "content": done}]}
            offset = seen + 1

        if sources:
            shown = list(sources.items())[:SOURCES_SHOWN]
            tail = "\n\nSources:\n" + "\n".join(_source_line(u, t) for u, t in shown)
            text.append(tail)
            yield TextDelta(tail)

        tool_calls = [ToolCall.from_raw(b["id"], b["name"], b["json"]) for _, b in sorted(blocks.items())]
        reasoning = [b for _, b in sorted(thinking.items())]
        message = Message("assistant", "".join(text), tool_calls=tool_calls, reasoning=reasoning,
                          reasoning_source=self.id if reasoning else None)
        usage.last_input = usage.input_tokens - base_in
        usage.last_request = usage.last_input + (usage.output_tokens - base_out)
        yield StreamEnd(message, usage, stop)
