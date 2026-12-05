
from __future__ import annotations

from typing import Any

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import RadioButton, Static

from rbhcode.palette import icons
from rbhcode.tui.theme import C
from rbhcode.tui.widgets import ActionStatic

STATUS_KINDS = ("info", "ok", "warn", "error")


def _status_style(kind: str) -> tuple[str, str]:
    return {"info": (C.ACCENT, "…"), "ok": (C.SUCCESS, icons().ok), "warn": (C.WARNING, "!"),
            "error": (C.ERROR, icons().error)}[kind]


def status_text(kind: str, message: str) -> Text:
    color, glyph = _status_style(kind)
    t = Text(no_wrap=False)
    t.append(f"{glyph} ", style=f"bold {color}")
    t.append(message, style=C.TEXT if kind != "info" else C.MUTED)
    return t


def clicked_outside(screen: ModalScreen, event: events.Click) -> bool:
    return screen.get_widget_at(event.screen_x, event.screen_y)[0] is screen


def key_label(label: str, key: str = "") -> Content:
    if not key:
        return Content(label)
    return Content.assemble(label, "  ", (key, "dim"))


class StatusLine(Static):

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self.add_class("-empty")

    def show(self, kind: str, message: str) -> None:
        for k in STATUS_KINDS:
            self.set_class(k == kind, f"-{k}")
        self.set_class(not message, "-empty")
        self.update(status_text(kind, message) if message else "")

    def clear(self) -> None:
        self.show("info", "")


class SectionTitle(Static):

    def __init__(self, title: str, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self.title_text = title.upper()

    def render(self) -> Text:
        t = Text(no_wrap=True, overflow="crop")
        t.append(self.title_text + " ", style=f"bold {C.MUTED}")
        t.append("─" * max(0, self.size.width - len(self.title_text) - 1), style=C.BORDER)
        return t


class DialogHeader(Horizontal):

    def __init__(self, title: str | Text, subtitle: str | Text = "", *, glyph: str = "◆", close: str | None = "screen.cancel",
                 glyph_color: str = C.PRIMARY, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.add_class("dialog-header")
        self._title, self._subtitle, self._glyph, self._glyph_color = title, subtitle, glyph, glyph_color
        self._close = close

    def _text(self) -> Text:
        t = Text(no_wrap=True, overflow="ellipsis")
        if self._glyph:
            t.append(f"{self._glyph}  ", style=f"bold {self._glyph_color}")
        t.append_text(self._title if isinstance(self._title, Text) else Text(self._title, style=f"bold {C.TEXT}"))
        if self._subtitle:
            t.append("   ")
            t.append_text(self._subtitle if isinstance(self._subtitle, Text) else Text(self._subtitle, style=C.MUTED))
        return t

    def compose(self) -> ComposeResult:
        yield Static(self._text(), classes="dialog-title")
        if self._close:
            # The close button is a 3x3 block and the whole block is the click zone.
            block = Text("   \n ✕ \n   ", style=C.MUTED)
            close = ActionStatic(block, [(0, len(block.plain), self._close)], classes="dialog-close")
            close.tooltip = "Close (Esc)"
            yield close

    def set_title(self, title: str | Text | None = None, subtitle: str | Text | None = None) -> None:
        if title is not None:
            self._title = title
        if subtitle is not None:
            self._subtitle = subtitle
        self.query_one(".dialog-title", Static).update(self._text())


class DialogFooter(Vertical):

    def __init__(self, *children: Any, **kwargs: Any) -> None:
        super().__init__(*children, **kwargs)
        self.add_class("dialog-foot")


class Choice(RadioButton):

    @property
    def _button(self) -> Content:
        style = self.get_visual_style("toggle--button")
        return Content.assemble(("◉ " if self.value else "○ ", style))
