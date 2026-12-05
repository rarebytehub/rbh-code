
from __future__ import annotations

from operator import attrgetter
from typing import Any, Callable

from textual.content import Content
from textual.app import ComposeResult
from textual.command import (
    CommandInput,
    CommandList,
    CommandPalette,
    DiscoveryHit,
    Hit,
    Hits,
    Provider,
)
from textual.containers import Horizontal, Vertical
from textual.widgets import LoadingIndicator, Static

from rbhcode.tui.theme import C
from rbhcode.tui.widgets import HintBar

Entry = tuple[str, str, Callable[[], Any], str]

GROUPS: dict[str, str] = {}
LABEL_COLUMN = 24


class AgentPalette(CommandPalette):

    def __init__(self, providers=None, *, placeholder: str = "Search actions…", **kwargs: Any) -> None:
        super().__init__(providers, placeholder=placeholder, **kwargs)

    def compose(self) -> ComposeResult:
        with Vertical(id="--container"):
            with Horizontal(id="--input"):
                yield Static("❯", id="palette-prompt")
                yield CommandInput(placeholder=self._placeholder, select_on_focus=False)
            with Vertical(id="--results"):
                yield CommandList()
                yield LoadingIndicator()
            yield HintBar([
                ("↑↓", "choose", ("screen.command_list('cursor_up')", "screen.command_list('cursor_down')")),
                ("enter", "run", "screen.run"),
                ("esc", "close", "screen.escape"),
            ], id="palette-hints")

    def action_run(self) -> None:
        self._select_or_command()

    def _refresh_command_list(self, command_list: CommandList, commands: list, clear_current: bool) -> None:
        if self.query_one(CommandInput).value.strip():
            super()._refresh_command_list(command_list, commands, clear_current)
            return
        ordered = sorted(commands, key=attrgetter("hit.score"), reverse=True)
        items: list = []
        previous = None
        for command in ordered:
            group = GROUPS.get(command.hit.text or "")
            if items and group != previous:
                items.append(None)
            items.append(command)
            previous = group
        command_list.clear_options().add_options(items)
        if ordered:
            command_list.highlighted = 0
        self._list_visible = bool(ordered)
        self._hit_count = len(ordered)


class EntryProvider(Provider):

    def entries(self) -> list[Entry]:
        raise NotImplementedError

    @staticmethod
    def _row(label: Content, desc: str) -> Content:
        if not desc:
            return label
        return Content.assemble(label, " " * max(2, LABEL_COLUMN - label.cell_length), Content.styled(desc, C.DIM))

    async def discover(self) -> Hits:
        for group, label, callback, desc in self.entries():
            GROUPS[label] = group
            yield DiscoveryHit(self._row(Content(label), desc), callback, text=label)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for _, label, callback, desc in self.entries():
            score = matcher.match(label)
            if score > 0:
                yield Hit(score, self._row(matcher.highlight(label), desc), callback, text=label)
