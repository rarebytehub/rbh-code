
from __future__ import annotations

from typing import Any

from rbhcode.tools.base import Permission, Question, Tool, ToolContext, ToolError

MAX_OPTIONS = 5
MAX_QUESTION = 600
MAX_REASON = 300
MAX_OPTION = 120


class AskUserTool(Tool):
    name = "ask_user"
    description = (
        "Ask the user ONE question and wait for the answer. Use it only when you cannot continue correctly "
        "without it: the request is ambiguous in a way that changes what you would build, you need a decision, "
        "a choice or a value that only the user can give (a name, an account, a secret's location, which of two "
        "incompatible designs), or an action cannot be undone and the user's intent is unclear. Never use it for "
        "things you can find out yourself with tools, for details you can reasonably assume, for confirming a "
        "plan, or to report progress. `reason`: one sentence on what would go wrong without the answer. "
        "`options`: 2-5 short suggested answers when the choice is closed (the user can still type something "
        "else); leave it out for an open question. Put the most likely answer first."
    )
    parameters = {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "One short, specific question"},
            "reason": {"type": "string", "description": "Why you cannot go on without the answer (one sentence)"},
            "options": {
                "type": "array",
                "items": {"type": "string"},
                "description": "2-5 suggested answers (optional); the user can always type their own",
            },
        },
        "required": ["question", "reason"],
    }
    permission = Permission.READ
    parallel_safe = False

    def summarize(self, args: dict[str, Any]) -> str:
        return str(args.get("question", "")).strip().splitlines()[0][:200] if args.get("question") else ""

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        question = str(args.get("question") or "").strip()
        reason = str(args.get("reason") or "").strip()
        if not question:
            raise ToolError("'question' is empty. Ask one specific question.")
        if len(question) > MAX_QUESTION:
            raise ToolError(f"The question is too long ({len(question)} characters). Ask one short, specific question.")
        if not reason:
            raise ToolError("'reason' is required: say what would go wrong if you guessed. If nothing would, do not ask.")
        options = _options(args.get("options"))
        if ctx.ask is None:
            return (
                "The user cannot be asked questions in this session. Do not ask again: pick the most reasonable "
                "reading, say which assumption you made in your final answer, and continue. If you cannot continue "
                "safely without the answer, stop and explain what is missing."
            )
        limit = ctx.config.max_questions
        if ctx.questions_asked >= limit:
            return (
                f"You have already asked {ctx.questions_asked} question(s) since the user's last message (limit: "
                f"{limit}). Do not ask more: decide yourself, state your assumption in the final answer, and continue."
            )
        ctx.questions_asked += 1
        answer = ctx.ask(Question(question, reason[:MAX_REASON], options))
        if answer is None or not answer.strip():
            return (
                "The user did not answer (questions are not asked in auto mode, or the user skipped). Do not ask again. "
                "Choose the most reasonable option yourself, continue, and say what you chose."
            )
        return f"The user answered: {answer.strip()}"


def _options(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    seen: dict[str, None] = {}
    for item in raw:
        text = " ".join(str(item).split())[:MAX_OPTION]
        if text:
            seen.setdefault(text, None)
    return tuple(list(seen)[:MAX_OPTIONS])
