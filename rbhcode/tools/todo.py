
from __future__ import annotations

import json
from typing import Any

from rbhcode.tools.base import TODO_STATUSES, Permission, TodoItem, Tool, ToolContext, ToolError

MAX_TODOS = 50
MAX_CONTENT = 300
ICONS = {"pending": "☐", "in_progress": "◐", "completed": "☑"}
_ALIASES = {
    "todo": "pending", "not_started": "pending", "open": "pending",
    "doing": "in_progress", "active": "in_progress", "inprogress": "in_progress", "started": "in_progress",
    "done": "completed", "complete": "completed", "finished": "completed",
}


def _status(raw: Any) -> str:
    value = str(raw or "pending").strip().lower().replace("-", "_").replace(" ", "_")
    value = _ALIASES.get(value, value)
    if value not in TODO_STATUSES:
        raise ToolError(f"Invalid status '{raw}': use one of {', '.join(TODO_STATUSES)}")
    return value


def parse_todos(raw: Any) -> list[TodoItem]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raise ToolError("'todos' must be a list of {content, status} objects") from None
    if not isinstance(raw, list):
        raise ToolError("'todos' must be a list of {content, status} objects")
    if len(raw) > MAX_TODOS:
        raise ToolError(f"Too many todos ({len(raw)}); keep the list to at most {MAX_TODOS} items")
    items: list[TodoItem] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw, 1):
        if isinstance(entry, str):
            entry = {"content": entry}
        if not isinstance(entry, dict):
            raise ToolError(f"Todo #{i} must be an object with 'content' and 'status'")
        content = str(entry.get("content") or "").strip()
        if not content:
            raise ToolError(f"Todo #{i} has no 'content'")
        if len(content) > MAX_CONTENT:
            raise ToolError(f"Todo #{i} is too long ({len(content)} characters); keep items to one short line")
        if content.lower() in seen:
            raise ToolError(f"Duplicate todo: '{content}'")
        seen.add(content.lower())
        items.append(TodoItem(content, _status(entry.get("status"))))
    active = [t.content for t in items if t.status == "in_progress"]
    if len(active) > 1:
        raise ToolError(
            f"{len(active)} todos are in_progress ({'; '.join(active)}). Work on one at a time: "
            "keep one in_progress and mark the others pending or completed."
        )
    return items


def open_todos(todos: list[TodoItem]) -> list[TodoItem]:
    return [t for t in todos if t.status != "completed"]


def format_todos(todos: list[TodoItem]) -> str:
    if not todos:
        return "(no todos)"
    lines = [f"{ICONS[t.status]} {t.content}" for t in todos]
    done = sum(t.status == "completed" for t in todos)
    return "\n".join(lines) + f"\n\n{done}/{len(todos)} completed"


def sidebar_summary(todos: list[TodoItem], max_next: int = 3, max_chars: int = 90) -> tuple[str, list[tuple[str, str]]]:
    if not todos:
        return "", []

    def clip(text: str) -> str:
        return text if len(text) <= max_chars else text[: max_chars - 1] + "…"

    done = sum(t.status == "completed" for t in todos)
    header = f"Todos  {done}/{len(todos)}"
    pending = [t for t in todos if t.status == "pending"]
    current = [t for t in todos if t.status == "in_progress"]
    if not pending and not current:
        return header, [("All tasks done", "done")]
    rows = [(f"{ICONS['in_progress']} {clip(t.content)}", "current") for t in current]
    rows += [(f"{ICONS['pending']} {clip(t.content)}", "next") for t in pending[:max_next]]
    if len(pending) > max_next:
        rows.append((f"+{len(pending) - max_next} more", "more"))
    return header, rows


class TodoWriteTool(Tool):
    name = "todo_write"
    description = (
        "Create and update a checklist for the current task. Use it for work that needs 3 or more "
        "distinct steps, or when the user gives several things to do; skip it for trivial one-step requests. "
        "Each call REPLACES the whole list, so always send every item. Keep exactly one item in_progress "
        "while you work, mark it completed as soon as it is really done (verified), then start the next. "
        "Add items you discover along the way and remove ones that turn out to be unnecessary. "
        "You are not finished while any item is pending or in_progress."
    )
    parameters = {
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "description": "The complete todo list, in the order the work will be done",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string", "description": "Short imperative description of the step"},
                        "status": {"type": "string", "enum": list(TODO_STATUSES)},
                    },
                    "required": ["content", "status"],
                },
            },
        },
        "required": ["todos"],
    }
    permission = Permission.READ
    parallel_safe = False

    def summarize(self, args: dict[str, Any]) -> str:
        try:
            items = parse_todos(args.get("todos"))
        except ToolError:
            return ""
        done = sum(t.status == "completed" for t in items)
        current = next((t.content for t in items if t.status == "in_progress"), "")
        head = f"{done}/{len(items)} done"
        return f"{head} · {current}" if current else head

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        items = parse_todos(args.get("todos"))
        ctx.todos[:] = items
        out = format_todos(items)
        pending = open_todos(items)
        if not items:
            return "Todo list cleared."
        if not pending:
            return out + "\nAll todos completed."
        if not any(t.status == "in_progress" for t in items):
            out += "\nNo item is in_progress: mark the one you are working on."
        return out
