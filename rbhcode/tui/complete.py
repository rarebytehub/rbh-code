
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from rbhcode.commands import COMMANDS, CommandInfo
from rbhcode.config import PERMISSION_MODES
from rbhcode.filesearch import fuzzy_score
from rbhcode.tui.theme import MODE_HELP

MAX_ITEMS = 8


@dataclass(frozen=True)
class Completion:
    replacement: str
    label: str
    meta: str = ""


@dataclass(frozen=True)
class CompletionResult:
    start: int
    items: list[Completion]


def _rank(query: str, candidates: list[Completion], key: Callable[[Completion], str],
          limit: int | None = MAX_ITEMS) -> list[Completion]:
    scored = [(s, i, c) for i, c in enumerate(candidates) if (s := fuzzy_score(query, key(c))) is not None]
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [c for _, _, c in scored[:limit]]


class Completer:
    def __init__(self, models: Callable[[], list[str]], extra_commands: Callable[[], list[CommandInfo]] | None = None):
        self.models = models
        self.extra_commands = extra_commands

    def complete(self, line: str) -> CompletionResult | None:
        token_start = max(line.rfind(" "), line.rfind("\t"), line.rfind("\n")) + 1
        token = line[token_start:]

        if line.startswith("/"):
            if token_start == 0:
                query = token[1:]
                skills = self.extra_commands() if (self.extra_commands and query) else []
                items = [Completion(f"/{c.name} ", f"/{c.name}", c.description) for c in COMMANDS + skills]
                ranked = _rank(token[1:], items, key=lambda c: c.label[1:], limit=None)
                return CompletionResult(0, ranked) if ranked else None
            command = line[1 : line.find(" ")]
            if line.count(" ") != 1:
                return None
            if command == "model":
                items = [Completion(f"{m} ", m) for m in self.models()]
                ranked = _rank(token, items, key=lambda c: c.label)
                return CompletionResult(token_start, ranked) if ranked else None
            if command == "mode":
                items = [Completion(f"{m} ", m, MODE_HELP[m]) for m in PERMISSION_MODES]
                ranked = _rank(token, items, key=lambda c: c.label)
                return CompletionResult(token_start, ranked) if ranked else None
        return None
