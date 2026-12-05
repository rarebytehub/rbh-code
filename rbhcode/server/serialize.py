
from __future__ import annotations

from typing import Any

from rbhcode.attachments import attached_file_names, visible_prompt
from rbhcode.models.base import Message
from rbhcode.palette import tool_label
from rbhcode.tools import ToolRegistry
from rbhcode.tools.base import Tool

MAX_OUTPUT_CHARS = 60_000


def clip(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n… {len(text) - limit} more characters"


def tool_info(tool: Tool, args: dict[str, Any]) -> dict[str, Any]:
    try:
        summary = tool.summarize(args)
    except Exception:
        summary = ""
    return {"name": tool.name, "label": tool_label(tool.name), "summary": summary,
            "permission": getattr(tool.permission, "value", str(tool.permission))}


def task_json(m: Message) -> dict[str, Any] | None:
    if m.task_seconds is None:
        return None
    return {"seconds": m.task_seconds, "stopped": bool(m.task_stopped)}


INTERRUPTED_RESULT = "Interrupted by the user before completion."


def notices_json(m: Message, pos: str) -> list[dict[str, Any]]:
    return [{"role": "notice", "level": n.get("level", "info"), "message": n.get("message", "")}
            for n in m.notices if n.get("pos", "after") == pos and n.get("message")]


def tool_card(tc: Any, registry: ToolRegistry) -> dict[str, Any]:
    tool = registry.get(tc.name)
    info = tool_info(tool, tc.arguments) if tool else {"name": tc.name, "label": tool_label(tc.name), "summary": ""}
    card: dict[str, Any] = {"id": tc.id, **info, "args": tc.arguments, "status": "done", "output": "",
                            "is_error": False, "preview": clip(tc.preview) if tc.preview else None,
                            "denied": bool(tc.denied)}
    approval = tc.approval if isinstance(tc.approval, dict) else None
    if approval and approval.get("decision"):
        card["approval"] = {"decision": approval["decision"], "label": info["label"],
                            "detail": approval.get("detail") or ""}
    return card


def messages_to_json(messages: list[Message], registry: ToolRegistry) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cards: dict[str, dict[str, Any]] = {}
    for m in messages:
        if m.role != "user":
            out.extend(notices_json(m, "before"))
        if m.role == "user":
            text = visible_prompt(m.content)
            out.append({
                "role": "user", "text": text,
                "images": [i.get("name") or "image" for i in m.images],
                "files": attached_file_names(m.content),
                "task": task_json(m),
            })
            out.extend(notices_json(m, "before"))
        elif m.role == "assistant":
            calls = []
            for tc in m.tool_calls:
                card = tool_card(tc, registry)
                cards[tc.id] = card
                calls.append(card)
            out.append({"role": "assistant", "text": m.content, "tools": calls, "thinking": m.thinking or "",
                        "thinking_seconds": m.thinking_seconds, "task": task_json(m)})
        elif m.role == "tool":
            card = cards.get(m.tool_call_id or "")
            if card is not None:
                card["output"] = clip(m.content)
                card["is_error"] = bool(m.is_error)
                if m.is_error and m.content.startswith(INTERRUPTED_RESULT):
                    card["status"] = "interrupted"
                elif card["denied"] or (m.is_error and m.content.startswith("The user denied this action.")):
                    card["status"] = "denied"
                elif m.is_error:
                    card["status"] = "error"
        out.extend(notices_json(m, "after"))
    return out
