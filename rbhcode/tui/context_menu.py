
from __future__ import annotations

from typing import Callable

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from rbhcode.tui.hoverlist import HoverList
from rbhcode.tui.theme import C

MenuItem = tuple[str, "Callable[[], None] | None", str]


class ContextMenu(ModalScreen[None]):
    BINDINGS = [Binding("escape", "close", "Close", show=False)]

    def __init__(self, items: list[MenuItem], x: int, y: int) -> None:
        super().__init__()
        self.items = items
        self.x, self.y = x, y

    def compose(self) -> ComposeResult:
        label_w = max(len(label) for label, _, _ in self.items)
        hint_w = max(len(hint) for _, _, hint in self.items)
        options = []
        for label, callback, hint in self.items:
            row = Text(no_wrap=True)
            row.append(label.ljust(label_w), style=C.TEXT if callback else C.DIM)
            if hint_w:
                row.append("   " + hint.rjust(hint_w), style=C.DIM)
            options.append(Option(row, disabled=callback is None))
        menu = HoverList(*options, id="ctx-menu")
        menu.styles.width = label_w + (hint_w + 3 if hint_w else 0) + 8
        menu.styles.height = len(options) + 2
        yield menu

    def on_mount(self) -> None:
        menu = self.query_one("#ctx-menu", OptionList)
        width, height = menu.styles.width.value, menu.styles.height.value  # type: ignore[union-attr]
        x = max(0, min(self.x, self.app.size.width - int(width)))
        y = max(0, min(self.y, self.app.size.height - int(height)))
        menu.styles.offset = (x, y)
        menu.highlighted = next((i for i, (_, cb, _) in enumerate(self.items) if cb), None)
        menu.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        callback = self.items[event.option_index][1]
        self.dismiss(None)
        if callback:
            self.app.call_after_refresh(callback)

    def on_click(self, event: events.Click) -> None:
        if self.get_widget_at(event.screen_x, event.screen_y)[0] is self:
            self.dismiss(None)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 3 and self.get_widget_at(event.screen_x, event.screen_y)[0] is self:
            self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)
