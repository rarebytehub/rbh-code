
from __future__ import annotations

from textual import events
from textual.widgets import OptionList


class HoverList(OptionList):
    def on_mouse_move(self, event: events.MouseMove) -> None:
        index = event.style.meta.get("option")
        if index is None or index == self.highlighted:
            return
        if not 0 <= index < self.option_count or self.get_option_at_index(index).disabled:
            return
        self.highlighted = index
        self.hovered(index)

    def hovered(self, index: int) -> None:
        pass
