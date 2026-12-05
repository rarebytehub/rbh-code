
from __future__ import annotations

import json
import os
import re
import textwrap
import time
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from rich.cells import cell_len
from rich.rule import Rule
from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.style import Style
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Region
from textual.message import Message
from textual.reactive import reactive
from textual.widget import Widget
from textual.widgets import Input, Markdown, OptionList, Static, TextArea
from textual.widgets.markdown import MarkdownStream
from textual.widgets.option_list import Option

from rbhcode.branding import brand_name, credit_text
from rbhcode.ctxwindow import short_count
from rbhcode.tui import clipboard as system_clipboard
from rbhcode.tui import logo as rbh_logo
from rbhcode.tui import mascot as bitsy
from rbhcode.attachments import (
    MAX_ATTACHMENTS,
    Attachment,
    AttachmentError,
    add_image_path,
    is_image_file,
    parse_dropped_paths,
    store_image,
)
from rbhcode.palette import (  # noqa: F401
    FILE_GLYPH,
    IMAGE_GLYPH,
    REMOVE_GLYPH,
    TOOL_COLORS,
    TOOL_LABELS,
    icons,
    tool_color,
    tool_label,
)
from rbhcode.tools.todo import sidebar_summary
from rbhcode.tools.web import SearchMeta, SearchResult, parse_results, parse_search_meta
from rbhcode.tui.complete import Completer, Completion, CompletionResult
from rbhcode.tui.hoverlist import HoverList
from rbhcode.tui.theme import (  # noqa: F401
    CODE_BACKGROUND,
    CODE_THEME,
    LOGO,
    MODE_HELP,
    MODE_STYLES,
    PROMPT,
    SEP,
    SPINNER,
    C,
)

_READ_LINE = re.compile(r"^\s*(\d+)\t(.*)$")


def short_path(path: Path) -> str:
    home = str(Path.home())
    s = str(path)
    return "~" + s[len(home):] if s == home or s.startswith(home + os.sep) else s


def human_tokens(n: int) -> str:
    return short_count(n)


def human_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m {secs:02d}s"


def clock_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def task_duration(seconds: float) -> str:
    return f"{max(0.0, seconds):.1f}s" if seconds < 60 else clock_duration(seconds)


def clip(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if cell_len(text) <= width:
        return text
    while text and cell_len(text) > width - 1:
        text = text[:-1]
    return text + "…"


def code(text: str, lexer: str, **kwargs: Any) -> Syntax:
    return Syntax(text, lexer, theme=CODE_THEME, background_color=CODE_BACKGROUND, word_wrap=True, **kwargs)


Zone = tuple[int, int, str]
HOVER = f"bold {C.PRIMARY}"


_KEY_NAMES = {"enter": "Enter", "esc": "Esc", "tab": "Tab", "space": "Space", "backspace": "Bksp",
              "delete": "Del", "pageup": "PgUp", "pagedown": "PgDn", "home": "Home", "end": "End"}
_MODIFIERS = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift"}
KEYCAP = f"bold {C.SECONDARY}"


def key_name(key: str) -> str:
    if not key.strip("+"):
        return key
    parts = key.split("+") if "+" in key[1:] else [key]
    names = []
    for part in parts:
        low = part.lower()
        if low in _MODIFIERS:
            names.append(_MODIFIERS[low])
        elif low in _KEY_NAMES:
            names.append(_KEY_NAMES[low])
        elif len(low) > 1 and low[0] == "f" and low[1:].isdigit():
            names.append(low.upper())
        else:
            names.append(part.upper() if len(part) == 1 and part.isalpha() else part)
    return "+".join(names)


def hint_line(pairs: list[tuple], gap: str = "   ") -> tuple[Text, list[Zone]]:
    t = Text(no_wrap=True)
    zones: list[Zone] = []
    for i, (key, label, *rest) in enumerate(pairs):
        action = rest[0] if rest else None
        if i:
            t.append(gap)
        start = len(t)
        t.append(key_name(key), style=KEYCAP)
        t.append(f" {label}", style=C.DIM)
        if isinstance(action, str):
            zones.append((start, len(t), action))
        elif action:
            zones.extend((start + n, start + n + 1, a) for n, a in enumerate(action))
    return t, zones


def key_hints(pairs: list[tuple], gap: str = "   ") -> Text:
    return hint_line(pairs, gap)[0]


def zone_at(text: Text, zones: list[Zone], x: int, y: int) -> int | None:
    lines = text.plain.split("\n")
    if y < 0 or y >= len(lines):
        return None
    col = idx = 0
    for ch in lines[y]:
        col += cell_len(ch)
        if col > x:
            break
        idx += 1
    else:
        return None
    pos = sum(len(line) + 1 for line in lines[:y]) + idx
    for n, (start, end, _) in enumerate(zones):
        if start <= pos < end:
            return n
    return None


class ActionStatic(Static):

    ALLOW_SELECT = False

    def __init__(self, text: Text | None = None, zones: list[Zone] | None = None, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self._text = Text()
        self._zones: list[Zone] = []
        self._hover: int | None = None
        if text is not None:
            self.set_text(text, zones or [])

    def set_text(self, text: Text, zones: list[Zone] | None = None) -> None:
        self._text, self._zones, self._hover = text, list(zones or []), None
        self._paint()

    def _paint(self) -> None:
        text = self._text
        if self._hover is not None:
            start, end, _ = self._zones[self._hover]
            text = text.copy()
            text.stylize(HOVER, start, end)
        self.update(text)

    def _zone_under(self, event: events.MouseEvent) -> int | None:
        offset = event.get_content_offset(self)
        return None if offset is None else zone_at(self._text, self._zones, offset.x, offset.y)

    def on_mouse_move(self, event: events.MouseMove) -> None:
        zone = self._zone_under(event)
        if zone != self._hover:
            self._hover = zone
            self._paint()

    def on_leave(self, event: events.Leave) -> None:
        if self._hover is not None:
            self._hover = None
            self._paint()

    async def on_click(self, event: events.Click) -> None:
        zone = self._zone_under(event)
        if zone is not None:
            event.stop()
            await self.run_action(self._zones[zone][2])


class ClipboardInput(Input):

    def action_paste(self) -> None:
        text = system_clipboard.paste()
        if text is None:
            if not self.app.clipboard:
                hint = system_clipboard.missing_tool_hint()
                self.app.notify(hint or "Can't read the clipboard from here. Paste with Ctrl+Shift+V "
                                        "(Cmd+V on Mac).", severity="warning", timeout=5, markup=False)
                return
            self.app.notify("Can't read the system clipboard, so this pastes what was copied inside the app. "
                            "For outside text, use Ctrl+Shift+V (Cmd+V on Mac).",
                            severity="warning", timeout=5, markup=False)
            text = self.app.clipboard
        if text:
            self.insert_text_at_cursor(text.split("\n", 1)[0])


class HintBar(ActionStatic):

    def __init__(self, pairs: list[tuple], *, gap: str = "   ", prefix: Text | None = None,
                 extra: Text | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._pairs, self._gap, self._prefix, self._extra = pairs, gap, prefix, extra
        self._build()

    def set_hints(self, *, extra: Text | None = None) -> None:
        self._extra = extra
        self._build()

    def set_pairs(self, pairs: list[tuple], gap: str | None = None) -> None:
        self._pairs = pairs
        if gap is not None:
            self._gap = gap
        self._build()

    def _build(self) -> None:
        hints, zones = hint_line(self._pairs, self._gap)
        text = Text()
        shift = 0
        if self._prefix is not None:
            text.append_text(self._prefix)
            shift = len(self._prefix)
        text.append_text(hints)
        if self._extra is not None:
            text.append_text(self._extra)
        self.set_text(text, [(s + shift, e + shift, a) for s, e, a in zones])


class Composer(Vertical):

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._pairs: list[tuple] = []
        self._hover: int | None = None

    def set_hints(self, pairs: list[tuple]) -> None:
        self._pairs, self._hover = pairs, None
        self._paint()

    def _paint(self) -> None:
        text, zones = hint_line(self._pairs, gap="  ")
        if self._hover is not None and self._hover < len(zones):
            start, end, _ = zones[self._hover]
            text.stylize(HOVER, start, end)
        self.border_subtitle = text

    def _border_zones(self) -> list[tuple[int, int, str]]:
        text, zones = hint_line(self._pairs, gap="  ")
        width, height = self.outer_size
        if not zones or width <= 0 or height <= 0:
            return []
        try:
            row = self.render_lines(Region(0, height - 1, width, 1))[0].text
        except Exception:
            return []
        origin = row.find(text.plain)
        if origin < 0:
            return []
        return [(origin + s, origin + e, a) for s, e, a in zones]

    def _zone_under(self, event: events.MouseEvent) -> int | None:
        if not self._pairs or event.y != self.outer_size.height - 1:
            return None
        for n, (start, end, _) in enumerate(self._border_zones()):
            if start <= event.x < end:
                return n
        return None

    def on_mouse_move(self, event: events.MouseMove) -> None:
        zone = self._zone_under(event)
        if zone != self._hover:
            self._hover = zone
            self._paint()

    def on_leave(self, event: events.Leave) -> None:
        if self._hover is not None:
            self._hover = None
            self._paint()

    async def on_click(self, event: events.Click) -> None:
        zone = self._zone_under(event)
        if zone is not None:
            event.stop()
            await self.run_action(self._border_zones()[zone][2])


def attachment_color(att: Attachment) -> str:
    return C.ACCENT if att.is_image else C.SECONDARY


def attachment_summary(attachments: list[Attachment] | tuple[Attachment, ...]) -> Text:
    out = Text()
    for att in attachments:
        if out:
            out.append("   ")
        out.append(f"{IMAGE_GLYPH if att.is_image else FILE_GLYPH} ", style=attachment_color(att))
        out.append(att.name, style=C.MUTED)
        if att.describe():
            out.append(f"  {att.describe()}", style=C.DIM)
    return out


class AttachmentTray(ActionStatic):

    MAX_LINES = 3
    NAME_WIDTH = 26

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._items: list[Attachment] = []
        self._laid_width = -1

    def set_attachments(self, items: list[Attachment]) -> None:
        self._items = list(items)
        self._laid_width = -1
        self._relayout()
        self.call_after_refresh(self._settle)

    def _settle(self) -> None:
        if self._items:
            self._relayout()
        self.refresh(layout=True)
        if self.parent is not None:
            self.parent.refresh(layout=True)

    def on_resize(self) -> None:
        if self._items and self.size.width != self._laid_width:
            self._relayout()

    def _relayout(self) -> None:
        self.display = bool(self._items)
        if not self._items:
            self.set_text(Text(), [])
            return
        width = self._laid_width = self.size.width or self.container_size.width or 80
        text = Text(no_wrap=True)
        zones: list[Zone] = []
        used, lines = 0, 1
        for i, att in enumerate(self._items):
            glyph = IMAGE_GLYPH if att.is_image else FILE_GLYPH
            name, detail = clip(att.name, self.NAME_WIDTH), att.describe()
            body_w = cell_len(f" {glyph} {name} ") + (cell_len(f" {detail} ") if detail else 0)
            chip_w = body_w + cell_len(f" {REMOVE_GLYPH} ")
            if used and used + 2 + chip_w > width:
                if lines >= self.MAX_LINES:
                    text.append(f"  +{len(self._items) - i} more", style=C.MUTED)
                    break
                text.append("\n")
                lines, used = lines + 1, 0
            elif used:
                text.append("  ")
                used += 2
            on = f" on {C.RAISED}"
            start = len(text)
            text.append(f" {glyph} ", style=attachment_color(att) + on)
            text.append(f"{name} ", style=C.TEXT + on)
            if detail:
                text.append(f" {detail} ", style=C.DIM + on)
            zones.append((start, len(text), f"app.preview_attachment({i})"))
            start = len(text)
            text.append(f" {REMOVE_GLYPH} ", style=C.MUTED + on)
            zones.append((start, len(text), f"app.remove_attachment({i})"))
            used += chip_w
        self.set_text(text, zones)
        # Give the widget an exact height instead of height: auto, so it is never laid out with zero height.
        self.styles.height = text.plain.count("\n") + 1
        self.styles.display = "block"


class StatusBar(Horizontal):
    def compose(self) -> ComposeResult:
        yield Static(id="status-left")
        yield ActionStatic(id="status-right")

    def set_status(self, left: Text, right: Text, right_zones: list[Zone] | None = None) -> None:
        self.query_one("#status-left", Static).update(left)
        self.query_one("#status-right", ActionStatic).set_text(right, right_zones)


class Mascot(Vertical):

    def __init__(self, *, greet: bool = False, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.greet = greet
        self.mood = ""
        self._art: Static | None = None
        self._caption: Static | None = None
        self._shown: Text | None = None

    def compose(self) -> ComposeResult:
        self._art = Static(bitsy.render("idle"), classes="mascot-art")
        self._caption = Static("", classes="mascot-caption")
        yield self._art
        yield self._caption

    def show(self, mood: str, frame: int) -> None:
        if self._art is None or self._caption is None or not self._art.is_attached:
            return
        if self.greet and mood == "idle" and (frame // 40) % 3 == 0:
            mood = "wave"
        art = bitsy.render(mood, frame)
        if art is not self._shown:
            self._shown = art
            self._art.update(art)
        if mood != self.mood:
            self.mood = mood
            color = {"waiting": C.WARNING, "error": C.ERROR}.get(mood, C.MUTED)
            self._caption.update(Text(bitsy.caption(mood), style=color))


class Welcome(Vertical):

    def compose(self) -> ComposeResult:
        yield Static(rbh_logo.render(), classes="hero-logo")
        yield Static(Text("What can I help you build?", style=f"bold {C.TEXT}"), classes="hero-banner")
        yield Static(Text.assemble(("Made by ", C.DIM), brand_name()), classes="hero-credit")

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.height < 27, "compact")
        narrow = event.size.width < rbh_logo.COLS + 8
        art = rbh_logo.render_small() if narrow else rbh_logo.render()
        for logo in self.query(".hero-logo"):
            logo.update(art)


class ChatLog(VerticalScroll):

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._follow_started = False

    def on_mount(self) -> None:
        self.set_interval(0.1, self._maybe_follow)

    def _maybe_follow(self) -> None:
        if self._anchored and self._anchor_released and self.max_scroll_y > 0 \
                and self.scroll_y >= self.max_scroll_y - 0.5:
            self._anchor_released = False
        if not self._follow_started and self.display and self.max_scroll_y > 0:
            self._follow_started = True
            self.anchor()

    def hold_view(self) -> None:
        self._follow_started = True
        if self.is_anchored:
            self.release_anchor()
        else:
            self.anchor()
            self.release_anchor()

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        self._moving_down = new_value > old_value
        super().watch_scroll_y(old_value, new_value)

    def _check_anchor(self) -> None:
        # Textual re-attaches the anchor only at the exact last line, so allow a little slack when moving down.
        if not (self._anchored and self._anchor_released):
            return
        if self.scroll_y >= self.max_scroll_y or (
            getattr(self, "_moving_down", False) and self.scroll_y >= self.max_scroll_y - 2
        ):
            self._anchor_released = False
            self.scroll_end(animate=False, immediate=True)

    def resume_follow(self) -> None:
        self._follow_started = False

    def _sync_home(self) -> None:
        try:
            home = self.app.query_one(Welcome)
        except Exception:
            return
        empty = not self._nodes
        home.display = empty
        self.display = not empty
        if empty:
            self._follow_started = False
            self.anchor(False)
            self.scroll_y = 0

    def mount(self, *widgets, **kwargs):  # type: ignore[override]
        awaitable = super().mount(*widgets, **kwargs)
        self._sync_home()
        return awaitable

    def remove_children(self, *args, **kwargs):  # type: ignore[override]
        awaitable = super().remove_children(*args, **kwargs)

        async def after_removed() -> None:
            await awaitable
            self._sync_home()

        self.call_later(after_removed)
        return awaitable


class UserMessage(Static):

    def __init__(self, text: str, *, command: bool = False, queued: bool = False,
                 attachments: list[Attachment] | tuple[Attachment, ...] = ()):
        body = Text(text)
        if attachments:
            body = Text.assemble(body, "\n" if text else "", attachment_summary(attachments))
        if queued:
            body = Text.assemble(("queued  ", f"italic {C.WARNING}"), body)
        self.plain = body.plain
        arrow_style = C.SECONDARY if command else (C.DIM if queued else C.PRIMARY)
        grid = Table.grid(padding=(0, 1))
        grid.add_column(width=1, no_wrap=True)
        grid.add_column(ratio=1)
        grid.add_row(Text("❯", style=f"bold {arrow_style}"), body)
        classes = "command" if command else ("queued" if queued else "")
        super().__init__(grid, classes=classes)


class AssistantMessage(Vertical):

    def __init__(self, content: str = "") -> None:
        super().__init__()
        self._initial = content
        self._stream: MarkdownStream | None = None

    def compose(self) -> ComposeResult:
        yield Markdown(self._initial or None)

    async def write(self, text: str) -> None:
        if self._stream is None:
            self._stream = Markdown.get_stream(self.query_one(Markdown))
            self.add_class("live")
        await self._stream.write(text)

    async def finish(self) -> None:
        if self._stream is not None:
            await self._stream.stop()
            self._stream = None
        self.remove_class("live")


class Notice(Static):
    def __init__(self, level: str, message: str):
        glyph = {"info": "•", "warn": "▲", "error": icons().error}.get(level, "•")
        super().__init__(Text(f"{glyph} {message}"), classes=level)


class TaskTime(Horizontal):

    def __init__(self, seconds: float, *, stopped: bool = False) -> None:
        super().__init__(classes="stopped" if stopped else "done")
        self.seconds = seconds
        mark = icons().denied if stopped else icons().ok
        words = "Stopped after " if stopped else "Completed in "
        self._mark, self._words = mark, words
        self._duration = task_duration(seconds)
        self.plain = f"{mark} {words}{self._duration}"

    def compose(self) -> ComposeResult:
        label = Text(no_wrap=True)
        label.append(f"{self._mark} ", style=C.WARNING if self.has_class("stopped") else C.SUCCESS)
        label.append(self._words, style=C.DIM)
        label.append(self._duration, style=f"bold {C.MUTED}")
        yield Static(label, classes="tt-label")
        yield Static(Rule(characters="─", style=C.BORDER), classes="tt-rule")


class CommandOutput(Static):

    def on_click(self, event: events.Click) -> None:
        meta = event.style.meta
        url, text = meta.get("open_url"), meta.get("copy_text")
        if url:
            event.stop()
            self.app.open_url(str(url))
            self.app.notify(f"Opening {site_of(str(url))}", timeout=2)
        elif text:
            event.stop()
            self.app._copy_with_notice(str(text))


def _render_read(args: dict[str, Any], output: str, limit: int) -> RenderableType:
    lines, start = [], None
    for line in output.splitlines():
        m = _READ_LINE.match(line)
        if m:
            if start is None:
                start = int(m.group(1))
            lines.append(m.group(2))
    if start is None:
        return Text(output, style=C.MUTED)
    path = str(args.get("path", ""))
    lexer = Syntax.guess_lexer(path, "\n".join(lines[:50]))
    shown = lines[:limit]
    parts: list[RenderableType] = [code("\n".join(shown), lexer, line_numbers=True, start_line=start)]
    if len(lines) > len(shown):
        parts.append(Text(f"… {len(lines) - len(shown)} more lines", style=C.DIM))
    return Group(*parts)


def _tail(output: str, limit: int, style: str = "") -> RenderableType:
    lines = output.rstrip().splitlines()
    if len(lines) <= limit:
        return Text("\n".join(lines), style=style)
    return Group(
        Text(f"… {len(lines) - limit} earlier lines", style=C.DIM),
        Text("\n".join(lines[-limit:]), style=style),
    )


def _head(output: str, limit: int, style: str = "") -> RenderableType:
    lines = output.rstrip().splitlines()
    if len(lines) <= limit:
        return Text("\n".join(lines), style=style)
    return Group(
        Text("\n".join(lines[:limit]), style=style),
        Text(f"… {len(lines) - limit} more lines", style=C.DIM),
    )


def _render_shell(output: str, limit: int) -> RenderableType:
    lines = output.rstrip().splitlines()
    status = lines.pop() if lines and lines[-1].startswith("[") else ""
    body = _tail("\n".join(lines), limit, style=C.TEXT)
    if not status:
        return body
    ok = status == "[exit code: 0]"
    return Group(body, Text(status, style=C.SUCCESS if ok else C.ERROR))


_STOPWORDS = {"the", "and", "for", "with", "from", "that", "this", "how", "what", "why", "can", "does", "are",
              "was", "use", "using", "not", "you", "your", "get", "new", "latest"}


def query_pattern(query: str) -> re.Pattern[str] | None:
    words: list[str] = []
    for word in re.findall(r"\w[\w.+#-]*", re.sub(r"\bsite:\S+", " ", query or "").lower()):
        word = word.rstrip(".-")
        if len(word) >= 3 and word not in _STOPWORDS and word not in words:
            words.append(word)
    if not words:
        return None
    ordered = sorted(words[:8], key=len, reverse=True)
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in ordered) + r")(?!\w)", re.IGNORECASE)


def site_of(url: str) -> str:
    return (urlparse(url).netloc.rsplit("@", 1)[-1]).removeprefix("www.")


def display_url(url: str, width: int) -> str:
    if cell_len(url) <= width:
        return url
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    rest = url[len(origin):]
    room = width - cell_len(origin) - 2
    if room < 8:
        return clip(url, width)
    tail = rest[-room:]
    boundary = tail.find("/", 1)
    if 0 < boundary < len(tail) - 10:
        tail = tail[boundary:]

    def build(t: str) -> str:
        return f"{origin}/\u2026{t if t.startswith('/') else '/' + t}"

    while tail and cell_len(build(tail)) > width:
        tail = tail[1:]
    if not tail.startswith("/"):
        cut = re.search(r"[-_.=&?]", tail[:14])
        if cut and len(tail) - cut.end() > 8:
            tail = tail[cut.end():]
    return build(tail) if tail else clip(url, width)


def _wrapped(text: Text, console: Console, width: int, max_lines: int) -> list[Text]:
    lines = list(text.wrap(console, max(width, 8)))
    if len(lines) > max_lines:
        last = lines[max_lines - 1]
        last.rstrip()
        last.truncate(max(width - 1, 1), overflow="crop")
        last.append("\u2026")
        lines = lines[:max_lines]
    return lines


class SearchView:

    COLLAPSED_ROWS = 5

    def __init__(self, results: list[SearchResult], meta: SearchMeta, query: str, expanded: bool) -> None:
        self.results = results
        self.meta = meta
        self.query = query or meta.query
        self.expanded = expanded

    def _opener(self, url: str, style: str) -> Style:
        return Style.parse(style) + Style(meta={"open_url": url})

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        width = max(options.max_width, 24)
        count = len(self.results)
        digits = len(str(count))
        indent = digits + 2
        for note in self.meta.notes:
            for line in _wrapped(Text(f"\u25b2 {note}", style=C.WARNING), console, width, 3):
                yield line
        yield from (self._expanded(console, width, indent, digits) if self.expanded
                    else self._collapsed(width, indent, digits))

    def _collapsed(self, width: int, indent: int, digits: int) -> RenderResult:
        shown = self.results[: self.COLLAPSED_ROWS]
        sites = [site_of(r.url) for r in shown]
        site_w = min(max(cell_len(site) for site in sites), 30, width // 3)
        title_w = max(width - indent - site_w - 2, 8)
        for i, (r, site) in enumerate(zip(shown, sites), 1):
            title = clip(r.title or r.url, title_w)
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append(f"{i:>{digits}}  ", style=C.DIM)
            line.append(title, style=self._opener(r.url, C.TEXT))
            line.append(" " * (title_w - cell_len(title) + 2 + site_w - cell_len(clip(site, site_w))))
            line.append(clip(site, site_w), style=C.DIM)
            yield line
        rest = len(self.results) - len(shown)
        if rest > 0:
            yield Text(" " * indent + f"+ {rest} more {SEP} enter shows all with snippets", style=C.DIM)

    def _expanded(self, console: Console, width: int, indent: int, digits: int) -> RenderResult:
        body_w = width - indent
        pad = " " * indent
        pattern = query_pattern(self.query)
        for i, r in enumerate(self.results, 1):
            if i > 1:
                yield Text("")
            title = Text(r.title or r.url, style=self._opener(r.url, f"bold {C.TEXT}"))
            for n, line in enumerate(_wrapped(title, console, body_w, 2)):
                head = Text(f"{i:>{digits}}  " if n == 0 else pad, style=C.DIM)
                yield head + line
            yield Text(pad) + Text(display_url(r.url, body_w), style=self._opener(r.url, C.ACCENT))
            if r.snippet:
                snippet = Text(r.snippet, style=C.MUTED)
                if pattern:
                    snippet.highlight_regex(pattern, style=f"bold {C.TEXT}")
                for line in _wrapped(snippet, console, body_w, 4):
                    yield Text(pad) + line
        yield Text("")
        keys = "1" if len(self.results) == 1 else f"1-{min(len(self.results), 9)}"
        for hint in (f"press {keys} or click a title to open it  {SEP}  enter collapses",
                     f"{keys} or click opens  {SEP}  enter collapses", "enter collapses"):
            if cell_len(hint) <= width:
                break
        yield Text(hint, style=C.DIM)


def _render_search(output: str, expanded: bool, query: str = "") -> RenderableType:
    results = parse_results(output)
    meta = parse_search_meta(output)
    if not results:
        text = Text(output.strip(), style=C.MUTED)
        if output.startswith("No results"):
            text.append("\nTry different keywords, or loosen the site or time filter.", style=C.DIM)
        return text
    return SearchView(results, meta, query, expanded)


def _render_fetch(output: str, limit: int) -> RenderableType:
    meta, _, body = output.partition("\n\n")
    fields = dict(line.split(": ", 1) for line in meta.splitlines() if ": " in line)
    part = next((line.removeprefix("Showing ") for line in meta.splitlines() if line.startswith("Showing ")), "")
    head = Text(overflow="ellipsis")
    if fields.get("Title"):
        head.append(fields["Title"] + "\n", style=f"bold {C.TEXT}")
    url = fields.get("URL", "")
    head.append(url, style=Style(color=C.ACCENT, meta={"open_url": url}) if url else C.ACCENT)
    if part:
        head.append(f"  {SEP}  {part}", style=C.DIM)
    lines = [line for line in body.splitlines() if line.strip()]
    return Group(head, Text(""), _head("\n".join(lines), limit, style=C.MUTED))


def tool_note(name: str, output: str, is_error: bool) -> str:
    if is_error or not output:
        return ""
    if name == "web_search":
        n = len(parse_results(output))
        if not n:
            return "no results"
        meta = parse_search_meta(output)
        note = f"{n} result{'s' if n != 1 else ''}"
        if meta.notes:
            note += " \u25b2"
        return note
    return ""


def render_tool_output(
    name: str, args: dict[str, Any], output: str, preview: str | None, is_error: bool, expanded: bool
) -> RenderableType:
    big = 400
    if is_error:
        return _head(output, big if expanded else 8, style=C.ERROR)
    if name == "web_search":
        return _render_search(output, expanded, str(args.get("query") or ""))
    if name == "web_fetch":
        return _render_fetch(output, big if expanded else 6)
    if preview and name in ("edit_file", "write_file"):
        return Group(Text(output, style=C.SUCCESS), _diff(preview, big if expanded else 24))
    if name == "read_file":
        return _render_read(args, output, big if expanded else 10)
    if name in ("run_command", "run_tests"):
        return _render_shell(output, big if expanded else 12)
    if name == "git_diff" and output.startswith("diff"):
        return _diff(output, big if expanded else 24)
    return _head(output, big if expanded else 10, style=C.MUTED)


def _diff(diff: str, limit: int) -> RenderableType:
    lines = diff.rstrip().splitlines()
    parts: list[RenderableType] = [code("\n".join(lines[:limit]), "diff")]
    if len(lines) > limit:
        parts.append(Text(f"… {len(lines) - limit} more diff lines", style=C.DIM))
    return Group(*parts)


class ToolCard(Vertical, can_focus=True):

    BINDINGS = [
        Binding("enter,space", "toggle", "Expand", show=False),
        Binding("escape", "to_prompt", "Back to prompt", show=False),
        *[Binding(str(n), f"open_result({n})", f"Open result {n}", show=False) for n in range(1, 10)],
    ]

    @staticmethod
    def _status_mark(status: str) -> tuple[str, str]:
        i = icons()
        return {
            "approval": ("?", C.WARNING),
            "ok": (i.ok, C.SUCCESS),
            "error": (i.error, C.ERROR),
            "denied": (i.denied, C.ERROR),
        }.get(status, (i.denied, C.DIM))

    status: reactive[str] = reactive("pending")

    def __init__(self, name: str, summary: str, args: dict[str, Any], preview: str | None = None,
                 *, expanded: bool = False):
        super().__init__(classes="running")
        self.tool_name = name
        self.summary = summary
        self.args = args
        self.preview = preview
        self.output: str | None = None
        self.is_error = False
        self.note = ""
        self.results: list[SearchResult] = []
        self.expanded = expanded
        self.started = time.monotonic()
        self.elapsed: float | None = None
        self._frame = 0

    def compose(self) -> ComposeResult:
        yield Static(classes="tool-header")
        yield Static(classes="tool-body hidden")

    def on_mount(self) -> None:
        self.status = "pending"
        self._timer = self.set_interval(0.1, self._tick)
        self._render_header()

    def on_resize(self) -> None:
        self._render_header()

    def _tick(self) -> None:
        if self.status in ("pending", "approval"):
            self._frame += 1
            self._render_header()

    def _render_header(self) -> None:
        if self.status == "pending":
            icon, color = SPINNER[self._frame % len(SPINNER)], C.ACCENT
        else:
            icon, color = self._status_mark(self.status)
        head = Text(no_wrap=True)
        head.append(f"{icon} ", style=f"bold {color}")
        head.append(tool_label(self.tool_name), style=C.TEXT)

        tail = Text(no_wrap=True)
        if self.status == "approval":
            tail.append("  needs approval", style=C.WARNING)
        if self.note:
            tail.append(f"  {self.note}", style=C.MUTED)
        elapsed = self.elapsed if self.elapsed is not None else max(0.0, _now(self) - self.started)
        if self.status != "approval" and elapsed >= 1:
            tail.append(f"  {human_duration(elapsed)}", style=C.DIM)
        if self.output is not None and self.output.strip():
            tail.append("  ▾" if self.expanded else "  ▸", style=C.DIM)

        header = self.query_one(".tool-header", Static)
        width = header.size.width or self.content_size.width or 100
        room = width - head.cell_len - tail.cell_len - 2
        if self.summary and room >= 6:
            head.append(f"  {clip(self.summary, room)}", style=C.DIM)
        head.append_text(tail)
        header.update(head)

    def watch_status(self, status: str) -> None:
        for cls in ("running", "approval", "ok", "error", "denied"):
            self.remove_class(cls)
        self.add_class({"pending": "running"}.get(status, status))
        if self.is_mounted:
            self._render_header()

    def set_awaiting(self) -> None:
        self.status = "approval"
        if self.preview:
            body = self.query_one(".tool-body", Static)
            body.update(_diff(self.preview, 24))
            body.remove_class("hidden")

    def set_running(self) -> None:
        self.started = time.monotonic()
        self.status = "pending"

    def finish(self, output: str, is_error: bool, status: str | None = None) -> None:
        self.output = output
        self.is_error = is_error
        self.note = tool_note(self.tool_name, output, is_error or status == "denied")
        if self.tool_name == "web_search" and not (is_error or status == "denied"):
            self.results = parse_results(output)
        self.elapsed = max(0.0, _now(self) - self.started)
        self._timer.stop()
        self.status = status or ("error" if is_error else "ok")
        self._render_body()

    def _render_body(self) -> None:
        body = self.query_one(".tool-body", Static)
        if not self.output or not self.output.strip():
            body.add_class("hidden")
            return
        body.update(render_tool_output(self.tool_name, self.args, self.output, self.preview,
                                       self.is_error, self.expanded))
        body.remove_class("hidden")
        self._render_header()

    def action_toggle(self) -> None:
        if self.output is not None:
            self.expanded = not self.expanded
            self._render_body()
            self.call_after_refresh(self._reveal)

    def _reveal(self) -> None:
        if not (self.is_attached and self.expanded):
            return
        for ancestor in self.ancestors:
            if isinstance(ancestor, ChatLog):
                ancestor.hold_view()
                break
        self.scroll_visible(animate=False, top=True)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "open_result":
            number = parameters[0] if parameters else 0
            return isinstance(number, int) and 1 <= number <= len(self.results)
        return True

    def action_open_result(self, number: int) -> None:
        if 1 <= number <= len(self.results):
            self._open(self.results[number - 1].url)

    def _open(self, url: str) -> None:
        self.app.open_url(url)
        self.app.notify(f"Opening {site_of(url)}", timeout=2)

    def action_to_prompt(self) -> None:
        self.app.query_one(PromptInput).focus()

    def on_click(self, event: events.Click) -> None:
        url = event.style.meta.get("open_url")
        if url:
            event.stop()
            self._open(str(url))
        else:
            self.action_toggle()


THINK_IDLE_GAP = 2.5
_WAVE = "··•●●•··"


def dot_wave(frame: int, dots: int = 3) -> Text:
    out = Text(no_wrap=True)
    for i in range(dots):
        step = (frame // 2 - i * 2) % len(_WAVE)
        out.append(_WAVE[step] + (" " if i < dots - 1 else ""), style=f"bold {C.ACCENT}" if _WAVE[step] == "●" else
                   C.SECONDARY if _WAVE[step] == "•" else C.DIM)
    return out


def _now(widget: Widget) -> float:
    try:
        return widget.app._clock
    except Exception:
        return time.monotonic()


class PendingLine(Static):

    def __init__(self) -> None:
        super().__init__(classes="pending-line")
        self.started = time.monotonic()
        self._frame = 0
        self.label = ""

    def on_mount(self) -> None:
        self._timer = self.set_interval(0.1, self._tick)
        self._paint()

    def _tick(self) -> None:
        self._frame += 1
        self._paint()

    def _paint(self) -> None:
        line = dot_wave(self._frame)
        waited = human_duration(max(0.0, _now(self) - self.started))
        if self.label:
            line.append("  " + self.label, style=C.MUTED)
        line.append(f"  {waited}", style=C.DIM)
        self.update(line)

    def set_label(self, label: str) -> None:
        if label != self.label:
            self.label = label
            self._paint()

    def on_unmount(self) -> None:
        timer = getattr(self, "_timer", None)
        if timer is not None:
            timer.stop()


class ThinkingBlock(Vertical, can_focus=True):

    BINDINGS = [
        Binding("enter,space", "toggle", "Expand", show=False),
        Binding("escape", "to_prompt", "Back to prompt", show=False),
    ]
    TAIL_LINES = 5
    MAX_LINES = 300

    def __init__(self, *, expanded: bool = False, started: float | None = None, restored: bool = False,
                 seconds: float | None = None) -> None:
        super().__init__(classes="live")
        self.text = ""
        self.restored = restored
        self.saved_seconds = seconds
        self.live = True
        self.expanded = expanded
        self.started = started if started is not None else time.monotonic()
        self.elapsed: float | None = None
        self.last_at: float | None = None
        self.paused = 0.0
        self._frame = 0
        self._dirty = False

    def compose(self) -> ComposeResult:
        yield Static(classes="think-header")
        yield Static(classes="think-body hidden")

    def on_mount(self) -> None:
        self._timer = self.set_interval(0.1, self._tick)
        self._update_view()

    def on_resize(self) -> None:
        self._dirty = True

    @property
    def words(self) -> int:
        return len(self.text.split())

    def add(self, text: str) -> None:
        now = time.monotonic()
        if self.last_at is not None and now - self.last_at >= THINK_IDLE_GAP:
            self.paused += now - self.last_at
        self.last_at = now
        self.text += text
        self._dirty = True

    def worked(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        end = now
        if self.last_at is not None and now - self.last_at >= THINK_IDLE_GAP:
            end = self.last_at
        return max(0.0, end - self.started - self.paused)

    def _tick(self) -> None:
        self._frame += 1
        self._update_view(body=self._dirty)

    def _update_view(self, body: bool = True) -> None:
        elapsed = self.elapsed if self.elapsed is not None else self.worked()
        head = Text(no_wrap=True, overflow="ellipsis")
        if self.live:
            head.append(f"{SPINNER[self._frame % len(SPINNER)]} ", style=f"bold {C.SECONDARY}")
            head.append("Thinking…", style=C.MUTED)
            head.append(f"  {human_duration(elapsed)}", style=C.DIM)
        else:
            head.append(f"{icons().thought} ", style=C.DIM)
            known = not self.restored or self.saved_seconds is not None
            head.append(f"Thought for {human_duration(elapsed)}" if known else "Thought", style=C.DIM)
            if self.text:
                head.append("  ▾" if self.expanded else "  ▸", style=C.DIM)
        self.query_one(".think-header", Static).update(head)
        if body:
            self._update_body()

    def _update_body(self) -> None:
        self._dirty = False
        body = self.query_one(".think-body", Static)
        if not self.text.strip() or (not self.live and not self.expanded):
            body.add_class("hidden")
            return
        style = f"italic {C.MUTED}"
        if self.live:
            width = max(20, (body.size.width or self.content_size.width or 80) - 1)
            lines: list[str] = []
            for para in self.text[-2400:].splitlines() or [""]:
                lines += textwrap.wrap(para, width) or [""]
            while lines and not lines[-1].strip():
                lines.pop()
            shown = lines[-self.TAIL_LINES:]
            if len(lines) > len(shown):
                shown[0] = "… " + shown[0]
            body.update(Text("\n".join(shown), style=style))
        else:
            lines = self.text.strip().splitlines()
            more = len(lines) - self.MAX_LINES
            shown = "\n".join(lines[: self.MAX_LINES]) + (f"\n… {more} more lines" if more > 0 else "")
            body.update(Text(shown, style=style))
        body.remove_class("hidden")

    def finish(self) -> None:
        if not self.live:
            return
        self.live = False
        self.elapsed = (self.saved_seconds if self.restored and self.saved_seconds is not None
                        else self.worked(self.last_at if self.last_at is not None else None))
        self._timer.stop()
        if not self.text.strip():
            self.remove()
            return
        self.remove_class("live")
        self._update_view()

    def discard(self) -> None:
        self.live = False
        self._timer.stop()
        self.remove()

    def action_toggle(self) -> None:
        if not self.live and self.text.strip():
            self.expanded = not self.expanded
            self._update_view()

    def action_to_prompt(self) -> None:
        self.app.query_one(PromptInput).focus()

    def on_click(self, event: events.Click) -> None:
        self.action_toggle()


VALUE_COMMANDS = ("model", "mode")


class CompletionMenu(HoverList):

    def __init__(self) -> None:
        super().__init__(id="completion")
        self.can_focus = False
        self.result: CompletionResult | None = None
        self.moved = False

    @property
    def visible(self) -> bool:
        return self.has_class("visible")

    def show_items(self, result: CompletionResult) -> None:
        self.result = result
        self.clear_options()
        column = min(36, max((cell_len(item.label) for item in result.items), default=0))
        width = (self.size.width - 5) if self.size.width else (self.app.size.width - 9)
        room = max(0, width - column - 3)
        for item in result.items:
            label = Text(no_wrap=True, overflow="ellipsis")
            label.append(clip(item.label, column), style=f"bold {C.TEXT}")
            if item.meta and room >= 8:
                label.append(" " * (column - cell_len(clip(item.label, column)) + 3))
                label.append(clip(" ".join(item.meta.split()), room), style=C.DIM)
            self.add_option(Option(label))
        self.highlighted = 0
        self.moved = False
        self.add_class("visible")

    def hide(self) -> None:
        self.result = None
        self.remove_class("visible")

    def hovered(self, index: int) -> None:
        self.moved = True

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.highlighted = event.option_index
        item = self.selected()
        if item is not None:
            self.app.query_one(PromptInput).accept_completion(item, submit=True)
            self.app.query_one(PromptInput).focus()

    def move(self, delta: int) -> None:
        if self.option_count:
            self.moved = True
            self.highlighted = ((self.highlighted or 0) + delta) % self.option_count

    def selected(self) -> Completion | None:
        if self.result is None or self.highlighted is None:
            return None
        return self.result.items[self.highlighted]


class PromptHistory:
    def __init__(self, path: Path, limit: int = 500):
        self.path = path
        self.limit = limit
        self.items: list[str] = []
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                self.items.append(json.loads(line))
        except (OSError, ValueError):
            pass
        self.items = self.items[-limit:]
        self.index = len(self.items)
        self.draft = ""

    def add(self, text: str) -> None:
        if text and (not self.items or self.items[-1] != text):
            self.items.append(text)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as f:
                    f.write(json.dumps(text) + "\n")
            except OSError:
                pass
        self.index = len(self.items)

    def prev(self, current: str) -> str | None:
        if not self.items or self.index == 0:
            return None
        if self.index == len(self.items):
            self.draft = current
        self.index -= 1
        return self.items[self.index]

    def next(self) -> str | None:
        if self.index >= len(self.items):
            return None
        self.index += 1
        return self.draft if self.index == len(self.items) else self.items[self.index]


class PromptInput(TextArea):

    class Submitted(Message):
        def __init__(self, text: str, attachments: tuple[Attachment, ...] = ()) -> None:
            super().__init__()
            self.text = text
            self.attachments = attachments

    class AttachmentsChanged(Message):
        pass

    BINDINGS = [
        Binding("ctrl+a", "select_all", "Select all", show=False),
        Binding("home", "cursor_line_start", "Line start", show=False),
        Binding("alt+v", "paste_image", "Paste image", show=False),
        Binding("ctrl+d", "quit_if_empty", "Quit", show=False),
        Binding("pageup", "app.scroll_chat(-1)", "Scroll up", show=False),
        Binding("pagedown", "app.scroll_chat(1)", "Scroll down", show=False),
    ]

    NEWLINE_KEYS = ("shift+enter", "ctrl+j", "alt+enter", "ctrl+enter")
    PLACEHOLDER = "Describe a task…"
    PLACEHOLDER_BUSY = "Type to queue a message…"

    def __init__(self, completer: Completer, history: PromptHistory, menu: CompletionMenu):
        super().__init__(
            soft_wrap=True,
            show_line_numbers=False,
            tab_behavior="focus",
            compact=True,
            highlight_cursor_line=False,
            placeholder=self.PLACEHOLDER,
            id="prompt",
        )
        self.completer = completer
        self.prompt_history = history
        self.menu = menu
        self.attachments: list[Attachment] = []
        self._last_change = 0.0
        self._prev_len = 0
        self._burst_from_empty = False
        self._programmatic = False
        self._recalling = False
        self._drop_timer: Any = None

    def set_busy(self, busy: bool) -> None:
        self.placeholder = self.PLACEHOLDER_BUSY if busy else self.PLACEHOLDER

    async def _on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button != 1:
            event.prevent_default()

    async def _on_paste(self, event: events.Paste) -> None:
        event.stop()
        event.prevent_default()
        text = event.text.replace("\r\n", "\n").replace("\r", "\n")
        if (paths := parse_dropped_paths(text)) and all(is_image_file(p) for p in paths):
            self.attach_images(paths)
            return
        if not text:
            self.paste_from_clipboard()
            return
        result = self._replace_via_keyboard(text, *self.selection)
        if result:
            self.move_cursor(result.end_location)

    def action_paste(self) -> None:
        self.paste_from_clipboard()

    def action_paste_image(self) -> None:
        self.paste_from_clipboard(images_only=True)

    def action_quit_if_empty(self) -> None:
        if self.text:
            self.action_delete_right()
        else:
            self.app.action_quit()

    def paste_from_clipboard(self, *, images_only: bool = False) -> None:
        content = system_clipboard.read()
        if pictures := [p for p in content.files if is_image_file(p)]:
            self.attach_images(pictures)
            return
        if content.image:
            self.attach_image(content.image)
            return
        text = content.text
        if images_only:
            hint = system_clipboard.missing_tool_hint()
            self._warn(hint or "There is no image on the clipboard.")
            return
        if text is None:
            if not self.app.clipboard:
                hint = system_clipboard.missing_tool_hint()
                self._warn(hint or "Can't read the clipboard from here. Paste with Ctrl+Shift+V "
                                    "(Cmd+V on Mac, right-click in some terminals).")
                return
            self._warn("Can't read the system clipboard, so this pastes what was copied inside the app. "
                       "For outside text, use Ctrl+Shift+V (Cmd+V on Mac).")
            text = self.app.clipboard
        if text:
            result = self.replace(text, *self.selection)
            self.move_cursor(result.end_location)


    def _warn(self, message: str) -> None:
        self.app.notify(message, severity="warning", timeout=5, markup=False)

    def add_attachment(self, att: Attachment) -> bool:
        if any(a.path == att.path for a in self.attachments):
            self._warn(f"{att.name} is already attached (see the chips above the prompt; ✕ or Backspace removes one).")
            return False
        if len(self.attachments) >= MAX_ATTACHMENTS:
            self._warn(f"At most {MAX_ATTACHMENTS} attachments fit in one message.")
            return False
        self.attachments.append(att)
        self._attachments_changed()
        self.app.notify(f"Attached {att.name} ({len(self.attachments)})", timeout=2, markup=False)
        return True

    def _attachments_changed(self) -> None:
        from textual.css.query import NoMatches

        try:
            tray = self.screen.query_one(AttachmentTray)
        except NoMatches:
            tray = None
        if tray is not None:
            try:
                tray.set_attachments(self.attachments)
            except Exception as e:
                self.app.notify(f"Attachment tray error: {type(e).__name__}: {e}", severity="error",
                                timeout=15, markup=False)
        self.post_message(self.AttachmentsChanged())

    def attach_images(self, paths: list[Path]) -> int:
        added = 0
        for path in paths:
            try:
                att = add_image_path(path)
            except AttachmentError as e:
                self._warn(str(e))
                continue
            added += self.add_attachment(att)
        return added

    def attach_image(self, data: bytes, name: str | None = None) -> bool:
        try:
            att = store_image(data, name)
        except AttachmentError as e:
            self._warn(str(e))
            return False
        return self.add_attachment(att)

    def remove_attachment(self, index: int) -> None:
        if 0 <= index < len(self.attachments):
            del self.attachments[index]
            self._attachments_changed()

    def clear_attachments(self) -> None:
        if self.attachments:
            self.attachments.clear()
            self._attachments_changed()

    async def _on_key(self, event: events.Key) -> None:
        key = event.key
        if self.menu.visible:
            if key in ("up", "down"):
                self._consume(event)
                self.menu.move(-1 if key == "up" else 1)
                return
            if key in ("tab", "enter"):
                self._consume(event)
                if key == "enter" and self._run_line_as_typed():
                    return
                item = self.menu.selected()
                if item is not None:
                    self.accept_completion(item, submit=key == "enter")
                return
            if key == "escape":
                self._consume(event)
                self.menu.hide()
                return
        if key not in ("up", "down"):
            self._recalling = False
        if key == "backspace" and self.attachments and not self.text:
            self._consume(event)
            self.remove_attachment(len(self.attachments) - 1)
            return
        if key == "enter":
            self._consume(event)
            self.submit()
            return
        if key in self.NEWLINE_KEYS:
            self._consume(event)
            self.insert("\n")
            return
        if key == "up" and self.cursor_location[0] == 0:
            value = self.prompt_history.prev(self.text)
            if value is not None:
                self._consume(event)
                self._recalling = True
                self._set_text(value)
                return
        if key == "down" and self.cursor_location[0] == self.document.line_count - 1:
            value = self.prompt_history.next()
            if value is not None:
                self._consume(event)
                self._recalling = True
                self._set_text(value)
                return
        await super()._on_key(event)

    @staticmethod
    def _consume(event: events.Key) -> None:
        event.stop()
        event.prevent_default()

    def _set_text(self, value: str) -> None:
        self._programmatic = True
        self.text = value
        self.move_cursor(self.document.end)

    def submit(self) -> None:
        text = self.text
        if text.endswith("\\"):
            self._set_text(text[:-1] + "\n")
            return
        if not text.strip() and not self.attachments:
            return
        self.prompt_history.add(text.strip())
        self.text = ""
        self.menu.hide()
        self.post_message(self.Submitted(text.strip(), tuple(self.attachments)))

    def accept_completion(self, item: Completion, submit: bool = False) -> None:
        result = self.menu.result
        if result is None:
            return
        row, col = self.cursor_location
        before = self.document.get_line(row)[: result.start]
        self.replace(item.replacement, (row, result.start), (row, col))
        self.menu.hide()
        if not submit:
            return
        if item.label.startswith("/") and result.start == 0:
            if self._enter_runs_command(item.label[1:]):
                self.submit()
        elif before.startswith("/") and before.strip()[1:] in VALUE_COMMANDS:
            self.submit()

    @staticmethod
    def _enter_runs_command(name: str) -> bool:
        from rbhcode.commands import COMMANDS

        if name == "mode":
            return False
        return any(c.name == name and (not c.args or c.args.startswith("[")) for c in COMMANDS)

    def _run_line_as_typed(self) -> bool:
        result = self.menu.result
        if result is None or result.start == 0 or self.menu.moved:
            return False
        row, col = self.cursor_location
        before = self.document.get_line(row)[:col]
        if not before.startswith("/") or before[result.start:] or before.strip()[1:] not in VALUE_COMMANDS:
            return False
        self.menu.hide()
        self.submit()
        return True

    DROP_GAP = 0.05
    DROP_SETTLE = 0.2

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self.refresh_completions()
        now = time.monotonic()
        if now - self._last_change > self.DROP_GAP:
            self._burst_from_empty = self._prev_len == 0
        self._last_change, self._prev_len = now, len(self.text)
        if self._drop_timer is not None:
            self._drop_timer.stop()
        self._drop_timer = self.set_timer(self.DROP_SETTLE, self._check_drop)

    def _check_drop(self) -> None:
        self._drop_timer = None
        programmatic, self._programmatic = self._programmatic, False
        if programmatic or not self._burst_from_empty or not self.text.strip():
            return
        if (paths := parse_dropped_paths(self.text)) and all(is_image_file(p) for p in paths):
            self.text = ""
            self.menu.hide()
            self.attach_images(paths)

    def refresh_completions(self) -> None:
        if self._recalling:
            self.menu.hide()
            return
        row, col = self.cursor_location
        before = self.document.get_line(row)[:col]
        if row > 0 and before.startswith("/"):
            before = ""
        result = self.completer.complete(before) if before else None
        if result and result.items and not (
            len(result.items) == 1 and result.items[0].replacement.strip() == before[result.start:].strip()
        ):
            self.menu.show_items(result)
        else:
            self.menu.hide()


NEW_CHAT_ID = "__new__"
GROUP_PREFIX = "\x1egroup:"
CHAT_ROW_WIDTH = 32


def short_date(ts: float, now: float | None = None) -> str:
    now = now or time.time()
    minutes = int((now - ts) // 60)
    if minutes < 1:
        return "now"
    if minutes < 60:
        return f"{minutes}m"
    t, n = time.localtime(ts), time.localtime(now)
    days = (date(n.tm_year, n.tm_mon, n.tm_mday) - date(t.tm_year, t.tm_mon, t.tm_mday)).days
    if days <= 0:
        return time.strftime("%H:%M", t)
    if days == 1:
        return "Yest"
    if days < 7:
        return time.strftime("%a", t)
    if t.tm_year == n.tm_year:
        return f"{time.strftime('%b', t)} {t.tm_mday}"
    return f"{time.strftime('%b', t)} {t.tm_year}"


def is_recent(ts: float, now: float | None = None) -> bool:
    return ((now or time.time()) - ts) < 3600


def full_date(ts: float, now: float | None = None) -> str:
    now = now or time.time()
    t, n = time.localtime(ts), time.localtime(now)
    clock = time.strftime("%H:%M", t)
    days = (date(n.tm_year, n.tm_mon, n.tm_mday) - date(t.tm_year, t.tm_mon, t.tm_mday)).days
    if days <= 0:
        return f"Today · {clock}"
    if days == 1:
        return f"Yesterday · {clock}"
    month = time.strftime("%b", t)
    if days < 7:
        return f"{time.strftime('%a', t)}, {month} {t.tm_mday} · {clock}"
    if t.tm_year == n.tm_year:
        return f"{month} {t.tm_mday} · {clock}"
    return f"{month} {t.tm_mday}, {t.tm_year} · {clock}"


class ChatList(HoverList):

    class Requested(Message):

        def __init__(self, kind: str, session_id: str | None = None, x: int = 0, y: int = 0) -> None:
            super().__init__()
            self.kind, self.session_id, self.x, self.y = kind, session_id, x, y

    BINDINGS = [
        Binding("r", "rename", "Rename", show=False),
        Binding("d,delete", "delete", "Delete", show=False),
        Binding("D", "clear_all", "Clear all", show=False),
        Binding("n", "new", "New chat", show=False),
        Binding("slash", "search", "Search", show=False),
        Binding("escape", "leave", "Back", show=False),
        Binding("left", "collapse", "Collapse", show=False),
        Binding("right", "expand", "Expand", show=False),
    ]

    def on_resize(self, event: events.Resize) -> None:
        width = event.size.width
        if width != getattr(self, "_last_width", None):
            self._last_width = width
            panel = self.parent
            if isinstance(panel, ChatsPanel):
                panel.list_resized()

    def highlighted_id(self) -> str | None:
        index = self.highlighted
        return None if index is None else self.get_option_at_index(index).id

    def selected_id(self) -> str | None:
        sid = self.highlighted_id()
        return None if sid is None or sid.startswith(GROUP_PREFIX) else sid

    def selected_group(self) -> str | None:
        sid = self.highlighted_id()
        return sid[len(GROUP_PREFIX):] if sid and sid.startswith(GROUP_PREFIX) else None

    def action_collapse(self) -> None:
        self.post_message(self.Requested("fold", self.highlighted_id(), 0, 0))

    def action_expand(self) -> None:
        self.post_message(self.Requested("fold", self.highlighted_id(), 1, 0))

    def action_rename(self) -> None:
        sid = self.selected_id()
        if sid and sid != NEW_CHAT_ID:
            self.post_message(self.Requested("rename", sid))

    def action_delete(self) -> None:
        sid = self.selected_id()
        if sid and sid != NEW_CHAT_ID:
            self.post_message(self.Requested("delete", sid))

    def action_clear_all(self) -> None:
        self.post_message(self.Requested("clear"))

    def action_new(self) -> None:
        self.post_message(self.Requested("new"))

    def action_search(self) -> None:
        self.post_message(self.Requested("search"))

    def action_leave(self) -> None:
        self.post_message(self.Requested("leave"))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        oid = event.option.id
        if oid and oid.startswith(GROUP_PREFIX):
            self.post_message(self.Requested("toggle", oid))
            return
        self.post_message(self.Requested("open" if oid != NEW_CHAT_ID else "leave", oid))

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button != 3:
            return
        event.stop()
        index = event.style.meta.get("option")
        if index is None:
            return
        option = self.get_option_at_index(index)
        if option.disabled or option.id == NEW_CHAT_ID or (option.id or "").startswith(GROUP_PREFIX):
            return
        self.highlighted = index
        self.post_message(self.Requested("menu", option.id, event.screen_x, event.screen_y))


class ChatsPanel(Vertical):

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._sessions: list = []
        self._current_key = ""
        self._current_saved = False
        self._everywhere = 0
        self._home = ""
        self._collapsed: set[str] = set()

    def compose(self) -> ComposeResult:
        with Horizontal(classes="chats-head"):
            yield Static(Text("Chats", style=f"bold {C.TEXT}"), classes="chats-title")
            yield ActionStatic(Text("Clear all", style=C.DIM), [(0, 9, "app.clear_chats")], classes="chats-clear")
            yield ActionStatic(Text("+ New", style=C.PRIMARY), [(0, 5, "app.new_chat")], classes="chats-new")
        yield ClipboardInput(placeholder="Search chats", id="chat-search", compact=True)
        yield ChatList(id="chat-list")
        yield Static(Text(" "), id="chats-empty")
        yield Static(Text(" "), id="chats-detail")
        yield HintBar([("↵", "open", "app.chats_open"), ("r", "rename", "app.chats_rename"),
                       ("d", "del", "app.chats_delete"), ("/", "find", "app.chats_search")],
                      gap="  ", classes="chats-hints")

    @property
    def list(self) -> ChatList:
        return self.query_one(ChatList)

    @property
    def search(self) -> Input:
        return self.query_one("#chat-search", Input)

    def populate(self, sessions: list, current_key: str, current_saved: bool, now: float | None = None,
                 everywhere: int | None = None, home: str = "") -> None:
        self._sessions, self._current_key, self._current_saved = sessions, current_key, current_saved
        self._home = home
        self._now = now
        self._everywhere = len(sessions) if everywhere is None else everywhere
        self._redraw()

    def toggle_group(self, workspace: str, collapse: bool | None = None) -> None:
        fold = (workspace not in self._collapsed) if collapse is None else collapse
        (self._collapsed.add if fold else self._collapsed.discard)(workspace)
        self._redraw(keep=GROUP_PREFIX + workspace)

    def select_group_of_highlighted(self) -> None:
        info = next((x for x in self._sessions if x.key == self.list.highlighted_id()), None)
        if info is None:
            return
        for i in range(self.list.option_count):
            if self.list.get_option_at_index(i).id == GROUP_PREFIX + info.workspace:
                self.list.highlighted = i
                return

    def _groups(self, query: str) -> list[tuple[str, str, str, list]]:
        groups: dict[str, tuple[str, str, str, list]] = {}
        for s in self._sessions:
            if query and query not in s.title.lower() and query not in (s.workspace_name or "").lower():
                continue
            groups.setdefault(s.workspace, (s.workspace, s.workspace_name, s.folder, []))[3].append(s)
        return list(groups.values())

    def _redraw(self, keep: str | None = None) -> None:
        chat_list = self.list
        keep = keep or chat_list.highlighted_id()
        query = self.search.value.strip().lower()
        now = getattr(self, "_now", None)
        groups = self._groups(query)
        total = len(self._sessions)
        count = f"  {total}" if total else ""
        self.query_one(".chats-title", Static).update(Text.assemble(("Chats", f"bold {C.TEXT}"), (count, C.DIM)))
        self.query_one(".chats-clear").set_class(not self._everywhere, "-empty")

        width = self._row_width()
        stamps = [short_date(s.updated, now) for _, _, _, chats in groups for s in chats]
        stamp_w = max((len(x) for x in stamps), default=0)
        title_room = max(8, width - 2 - stamp_w - 2)
        options: list[Option] = []

        def chat_row(sid: str, title: str, stamp_text: str, recent: bool, is_current: bool) -> Option:
            shown = clip(title, title_room)
            row = Text(no_wrap=True, overflow="ellipsis")
            row.append("● " if is_current else "  ", style=C.ACCENT)
            row.append(shown, style=f"bold {C.TEXT}" if is_current else C.TEXT)
            pad = width - 2 - len(shown) - len(stamp_text)
            row.append(" " * max(2, pad))
            row.append(stamp_text, style=C.ACCENT if recent else C.DIM)
            return Option(row, id=sid)

        if not query and not self._current_saved:
            options.append(chat_row(NEW_CHAT_ID, "New chat", "now", True, True))
        for workspace, name, state, chats in groups:
            folded = not query and workspace in self._collapsed
            tag, tag_style = (("current", C.ACCENT) if workspace == self._home
                              else ("missing", C.WARNING) if state == "missing" else ("", C.DIM))
            tail = f"  {len(chats)}"
            room = max(6, width - 2 - len(tail) - (len(tag) + 2 if tag else 0))
            head = Text(no_wrap=True, overflow="ellipsis")
            head.append("▸ " if folded else "▾ ", style=C.DIM)
            head.append(clip(name, room), style=f"bold {C.DIM if state != 'ok' else C.TEXT}")
            if tag:
                head.append(f"  {tag}", style=tag_style)
            head.append(tail, style=C.DIM)
            options.append(Option(head, id=GROUP_PREFIX + workspace))
            if folded:
                continue
            for s in chats:
                options.append(chat_row(s.key, s.title, short_date(s.updated, now), is_recent(s.updated, now),
                                        s.key == self._current_key))
        chat_list.clear_options()
        chat_list.add_options(options)
        empty = self.query_one("#chats-empty", Static)
        ids = [o.id for o in options]
        if ids:
            empty.display = False
        else:
            empty.update(Text(f"No chats match “{query}”." if query else
                              "No saved chats yet.\nEvery conversation is saved\nautomatically and shows up here.",
                              style=C.DIM))
            empty.display = True
        chat_list.display = bool(ids)
        if query:
            target = next((i for i in ids if not i.startswith(GROUP_PREFIX)), None)
        else:
            target = keep if keep in ids else (self._current_key if self._current_key in ids else None)
        if target in ids:
            chat_list.highlighted = next(i for i, o in enumerate(options) if o.id == target)
        elif ids:
            chat_list.highlighted = 0
        self._update_detail()

    def _update_detail(self) -> None:
        detail = self.query_one("#chats-detail", Static)
        sid = self.list.selected_id() if self.list.display else None
        info = next((s for s in self._sessions if s.key == sid), None)
        group = self.list.selected_group() if self.list.display else None
        if group is not None:
            ginfo = next((s for s in self._sessions if s.workspace == group), None)
            text = Text(no_wrap=True, overflow="ellipsis")
            if ginfo is not None and ginfo.folder in ("ok", "missing"):
                text.append(short_path(group), style=C.DIM)
                if ginfo.folder == "missing":
                    text.append(" (missing)", style=C.WARNING)
            else:
                text.append("Not tied to a project", style=C.DIM)
            text.append("  ·  ←/→ fold", style=C.DIM)
            detail.update(text)
            return
        if sid == NEW_CHAT_ID:
            text = Text("Not saved yet", style=C.DIM)
        elif info is None:
            text = Text(" ")
        else:
            now = getattr(self, "_now", None)
            text = Text(no_wrap=True, overflow="ellipsis")
            text.append(full_date(info.updated, now), style=C.DIM)
            if info.folder == "missing":
                text.append(f" · {short_path(info.workspace)} (missing)", style=C.WARNING)
            elif info.folder == "ok" and info.workspace != self._home:
                text.append(f" · {short_path(info.workspace)}", style=C.DIM)
        detail.update(text)

    @on(OptionList.OptionHighlighted, "#chat-list")
    def _highlight_changed(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        self._update_detail()

    def _row_width(self) -> int:
        measured = self.list.size.width
        return max(20, measured - 3) if measured else CHAT_ROW_WIDTH

    def list_resized(self) -> None:
        self.call_after_refresh(self._redraw)

    def focus_search(self) -> None:
        self.search.focus()

    @on(Input.Changed, "#chat-search")
    def _search_changed(self, event: Input.Changed) -> None:
        event.stop()
        self._redraw()

    @on(Input.Submitted, "#chat-search")
    def _search_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.list.focus()

    def on_key(self, event: events.Key) -> None:
        if self.search.has_focus and event.key in ("escape", "down"):
            event.stop()
            event.prevent_default()
            if event.key == "escape" and self.search.value:
                self.search.value = ""
            self.list.focus()


def _fit(text: str, width: int) -> str:
    if width <= 0 or cell_len(text) <= width:
        return text
    out, used = "", 0
    for ch in text:
        if used + cell_len(ch) > width - 1:
            break
        out += ch
        used += cell_len(ch)
    return out + "…"


def _fit_path(path: str, width: int) -> str:
    if width <= 1 or cell_len(path) <= width:
        return path
    parts = path.split("/")
    for start in range(1, len(parts) - 1):
        candidate = "…/" + "/".join(parts[start:])
        if cell_len(candidate) <= width:
            return candidate
    return "…" + path[-(width - 1):]


class Sidebar(Vertical):

    FALLBACK_WIDTH = 26
    BASE_ROWS = 17
    MASCOT_ROWS = 13

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._info: dict[str, Any] | None = None

    def compose(self) -> ComposeResult:
        yield Mascot(classes="sb-mascot")
        yield Static("Session", classes="section-title", id="sb-session-title")
        yield ActionStatic(id="sb-session")
        yield Static("Todos", classes="section-title", id="sb-todos-title")
        yield Static(id="sb-todos")
        yield Static("Context", classes="section-title")
        yield ActionStatic(id="sb-context")
        yield ActionStatic(id="sb-tokens")
        yield ActionStatic(id="sb-change")
        yield Static("", classes="sb-spacer")
        yield Static(credit_text(), classes="sb-credit")

    def on_mount(self) -> None:
        self.set_mascot_visible(getattr(self.app, "show_mascot", True))

    def set_mascot_visible(self, visible: bool) -> None:
        self.set_class(not visible, "no-mascot")

    def _inner_width(self) -> int:
        try:
            width = self.query_one("#sb-session", ActionStatic).content_size.width
        except Exception:
            width = 0
        return width if width >= 10 else self.FALLBACK_WIDTH

    def _update_compact(self) -> None:
        todo_rows = 0
        try:
            body = self.query_one("#sb-todos", Static)
            if body.display:
                todo_rows = body.size.height + 2
        except Exception:
            pass
        needed = self.BASE_ROWS + todo_rows + self.MASCOT_ROWS
        self.set_class(self.size.height < needed, "compact")

    def on_resize(self, event: events.Resize) -> None:
        self._update_compact()
        if self._info is not None:
            self._draw()

    def refresh_todos(self, todos: list) -> None:
        header, rows = sidebar_summary(todos)
        title = self.query_one("#sb-todos-title", Static)
        body = self.query_one("#sb-todos", Static)
        title.display = body.display = bool(rows)
        if not rows:
            return
        width = self._inner_width()
        title.update(header)
        styles = {"current": f"bold {C.ACCENT}", "next": C.DIM, "more": C.DIM, "done": C.SUCCESS}
        text = Text(no_wrap=True, overflow="ellipsis")
        for i, (line, kind) in enumerate(rows):
            text.append(_fit(line, width) + ("\n" if i < len(rows) - 1 else ""), style=styles[kind])
        body.update(text)

    def refresh_info(self, *, model: str, mode: str, folder: str = "", used: int | None, window: int | None,
                     todos: list | None = None, estimated: bool = False, **_ignored: Any) -> None:
        self._info = {"model": model, "mode": mode, "folder": folder, "used": used, "window": window,
                      "todos": todos or [], "estimated": estimated}
        self._draw()

    def _draw(self) -> None:
        info = self._info
        if info is None:
            return
        mode, folder = info["mode"], info["folder"]
        used, window = info["used"], info["window"]
        width = self._inner_width()
        self.refresh_todos(info["todos"])

        mode_row = mode.ljust(width)
        s = Text(no_wrap=True, overflow="ellipsis")
        s.append(mode_row, style=MODE_STYLES.get(mode, C.TEXT))
        if folder:
            s.append("\n" + _fit_path(folder, width), style=C.DIM)
        session = self.query_one("#sb-session", ActionStatic)
        session.tooltip = "Click the mode to cycle it"
        session.set_text(s, [(0, len(mode_row), "app.cycle_mode")])

        bar = Text(no_wrap=True)
        if used is not None and window:
            pct = min(100, round(100 * used / window))
            label = f" {'~' if info.get('estimated') else ''}{pct}%".rjust(5)
            bar_width = max(8, width - len(label))
            filled = round(bar_width * pct / 100)
            color = C.ERROR if pct >= 80 else C.WARNING if pct >= 60 else C.ACCENT
            bar.append("━" * filled, style=color)
            bar.append("━" * (bar_width - filled), style=C.BORDER)
            bar.append(label, style=color)
        tokens = Text(style=C.DIM, no_wrap=True, overflow="ellipsis")
        if used is not None and window:
            tokens.append(f"{'~' if info.get('estimated') else ''}{human_tokens(used)} of {human_tokens(window)} tokens")
        elif used:
            tokens.append(f"{'~' if info.get('estimated') else ''}{human_tokens(used)} tokens used")
        elif window:
            tokens.append(f"{human_tokens(window)}-token window")
        change = Text("Change context window", style=f"bold {C.PRIMARY}", no_wrap=True, overflow="ellipsis")
        for widget_id, text in (("#sb-context", bar), ("#sb-tokens", tokens), ("#sb-change", change)):
            row = self.query_one(widget_id, ActionStatic)
            row.tooltip = "Click to change the context window"
            row.display = bool(text.plain)
            row.set_text(text, [(0, len(text.plain), "app.change_context")])
        self.call_after_refresh(self._update_compact)
