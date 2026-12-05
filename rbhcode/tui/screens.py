
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urlparse

from rich.cells import cell_len
from rich.console import Group
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, DirectoryTree, Input, OptionList, Static
from textual.widgets.option_list import Option

from rbhcode.attachments import (
    MAX_ATTACHMENTS,
    IMAGE_EXTENSIONS,
    Attachment,
    AttachmentError,
    add_image_path,
    resolve_user_path,
)
from rbhcode.branding import credit_text
from rbhcode.config import ProviderConfig
from rbhcode.palette import icons
from rbhcode.permissions import ApprovalRequest, Decision
from rbhcode.reasoning import AUTO, effort_label
from rbhcode.tools.base import Permission, Question
from rbhcode.tui.complete import COMMANDS, fuzzy_score
from rbhcode.tui.dialog import DialogFooter, DialogHeader, clicked_outside, key_label
from rbhcode.tui.hoverlist import HoverList
from rbhcode.tui.imageview import (
    fit_cells,
    open_external,
    open_viewer,
    render_cells,
    terminal_image_class,
    thumbnail_cells,
)
from rbhcode.tui.theme import MODE_HELP, MODE_STYLES, C
from rbhcode.tui.widgets import ClipboardInput, HintBar, attachment_color, clip, code, key_hints, short_path, tool_label

ApprovalResult = tuple[Decision, "str | None"]


class ApprovalScreen(ModalScreen[ApprovalResult]):
    BINDINGS = [
        Binding("y", "allow", "Allow", show=False),
        Binding("a", "always", "Always", show=False),
        Binding("n", "deny", "Deny", show=False),
        Binding("escape", "cancel", "Deny", show=False),
        Binding("left", "focus_button(-1)", show=False),
        Binding("right", "focus_button(1)", show=False),
    ]

    def __init__(self, request: ApprovalRequest):
        super().__init__()
        self.request = request

    @staticmethod
    def _intent(req: ApprovalRequest) -> str:
        if req.command is not None:
            return "wants to run this command"
        if getattr(req.tool, "server", None) and req.tool.name.startswith("mcp__"):
            return f"wants to use a tool of the MCP server '{req.tool.server}'"
        if req.tool.permission == Permission.NETWORK:
            return "wants to read this web page"
        if req.tool.name == "outside_access":
            return "wants to reach outside the workspace"
        if req.preview:
            return "wants to make this change"
        return "wants to proceed"

    @staticmethod
    def _summary(req: ApprovalRequest) -> Text:
        if req.tool.permission == Permission.NETWORK:
            raw = req.summary.strip()
            parsed = urlparse(raw if "://" in raw else "https://" + raw.lstrip("/"))
            host = (parsed.hostname or "").removeprefix("www.")
            if host:
                text = Text()
                text.append(host, style=f"bold {C.TEXT}")
                text.append(f"\n{req.summary}", style=C.ACCENT)
                return text
        return Text(req.summary, style=f"bold {C.TEXT}")

    def compose(self) -> ComposeResult:
        req = self.request
        with Vertical(id="dialog", classes="danger" if req.dangerous else "caution"):
            title = Text(no_wrap=True)
            if req.dangerous:
                title.append(" DANGEROUS ", style=f"bold {C.BG} on {C.ERROR}")
            else:
                title.append(" APPROVAL ", style=f"bold {C.BG} on {C.WARNING}")
            title.append(f"  {tool_label(req.tool.name)}", style=f"bold {C.TEXT}")
            subtitle = Text(self._intent(req), style=C.MUTED)
            yield DialogHeader(title, subtitle, glyph="", close="screen.cancel")
            with Vertical(classes="dialog-body"):
                if req.dangerous:
                    yield Static(Text("This can be destructive and may be hard to undo. Read it carefully before "
                                      "you allow it.", style=C.TEXT), classes="callout danger")
                if req.command is not None:
                    yield Static(code(req.command, "bash"), classes="command-box")
                elif req.summary:
                    yield Static(self._summary(req), classes="command-box")
                if req.preview:
                    with VerticalScroll(id="preview"):
                        yield Static(code(req.preview, "diff"))
                yield Static("Not what you wanted? Say what to do instead, then press Enter to deny with your note.",
                             classes="dialog-label")
                yield ClipboardInput(placeholder="e.g. use pnpm instead of npm", id="feedback")
            with DialogFooter():
                with Horizontal(classes="buttons"):
                    yield Button(key_label("Allow once", "y"), variant="success", id="allow")
                    if req.remember_label:
                        yield Button(key_label("Always allow", "a"), variant="primary", id="always",
                                     tooltip=req.remember_label)
                    yield Button(key_label("Deny", "n"), variant="error", id="deny")
                note = Text()
                if req.remember_label:
                    note.append("\n“Always allow” = ", style=C.MUTED)
                    note.append(req.remember_label.removeprefix("always "), style=C.DIM)
                yield HintBar([("←→", "choose", ("screen.focus_button(-1)", "screen.focus_button(1)")),
                               ("enter", "confirm", "screen.confirm"), ("esc", "deny", "screen.cancel")],
                              extra=note, classes="dialog-hints")

    def on_mount(self) -> None:
        # A dangerous command starts on Deny so one stray Enter cannot approve it.
        self.query_one("#deny" if self.request.dangerous else "#allow", Button).focus()

    def action_allow(self) -> None:
        self.dismiss((Decision.ALLOW, None))

    def action_always(self) -> None:
        if self.request.remember_label:
            self.dismiss((Decision.ALLOW_ALWAYS, None))

    def action_deny(self) -> None:
        self.dismiss((Decision.DENY, None))

    def action_cancel(self) -> None:
        self.dismiss((Decision.DENY, None))

    def action_confirm(self) -> None:
        focused = self.focused
        if isinstance(focused, Button):
            focused.press()
        else:
            self.action_deny()

    def action_focus_button(self, delta: int) -> None:
        buttons = list(self.query(Button))
        if not buttons:
            return
        current = buttons.index(self.focused) if self.focused in buttons else 0
        buttons[(current + delta) % len(buttons)].focus()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action in ("allow", "always", "deny", "focus_button") and isinstance(self.focused, Input):
            return False
        return True

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        {"allow": self.action_allow, "always": self.action_always, "deny": self.action_deny}[event.button.id]()

    @on(Input.Submitted, "#feedback")
    def _feedback(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        self.dismiss((Decision.DENY, text or None))


class QuestionScreen(ModalScreen["str | None"]):

    MAX_QUICK = 9

    BINDINGS = [
        Binding("escape", "skip", "Skip", show=False),
        *[Binding(str(n), f"pick({n})", show=False) for n in range(1, MAX_QUICK + 1)],
    ]

    def __init__(self, question: Question):
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        q = self.question
        with Vertical(id="dialog", classes="caution"):
            title = Text(no_wrap=True)
            title.append(" QUESTION ", style=f"bold {C.BG} on {C.WARNING}")
            title.append("  The agent needs an answer to continue", style=f"bold {C.TEXT}")
            yield DialogHeader(title, glyph="", close="screen.skip")
            with Vertical(classes="dialog-body"):
                yield Static(Text(q.question, style=f"bold {C.TEXT}"), classes="question-text")
                if q.reason:
                    yield Static(Text(f"Why it asks: {q.reason}", style=C.MUTED), classes="question-reason")
                if q.options:
                    yield Static("Pick one, or type your own answer below.", classes="dialog-label")
                    options = HoverList(id="choices")
                    yield options
                yield Static("Your answer" if not q.options else "Or write your own", classes="dialog-label")
                yield ClipboardInput(placeholder="Type your answer and press Enter", id="answer")
            with DialogFooter():
                with Horizontal(classes="buttons"):
                    yield Button(key_label("Send", "enter"), variant="success", id="send")
                    yield Button(key_label("Skip", "esc"), variant="default", id="skip")
                hints = [("tab", "switch", None), ("enter", "send", "screen.confirm"), ("esc", "skip", "screen.skip")]
                if q.options:
                    quick = min(len(q.options), self.MAX_QUICK)
                    hints.insert(0, ("1" if quick == 1 else f"1-{quick}", "pick", None))
                yield HintBar(hints, classes="dialog-hints")

    def on_mount(self) -> None:
        options = self.query("#choices")
        if options:
            choices = options.first(OptionList)
            for i, text in enumerate(self.question.options, 1):
                label = Text()
                label.append(f"{i}  " if i <= self.MAX_QUICK else "   ", style=C.DIM)
                label.append(text, style=C.TEXT)
                choices.add_option(Option(label, id=str(i - 1)))
            choices.highlighted = 0
            choices.focus()
        else:
            self.query_one("#answer", Input).focus()


    def _finish(self, answer: str | None) -> None:
        text = (answer or "").strip()
        self.dismiss(text or None)

    def action_skip(self) -> None:
        self.dismiss(None)

    def action_pick(self, number: int) -> None:
        if 1 <= number <= min(len(self.question.options), self.MAX_QUICK):
            self._finish(self.question.options[number - 1])

    def action_confirm(self) -> None:
        typed = self.query_one("#answer", Input).value.strip()
        if typed:
            self._finish(typed)
            return
        options = self.query("#choices")
        if options:
            index = options.first(OptionList).highlighted
            if index is not None and 0 <= index < len(self.question.options):
                self._finish(self.question.options[index])

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action == "pick" and isinstance(self.focused, Input):
            return False
        return True

    @on(OptionList.OptionSelected, "#choices")
    def _selected(self, event: OptionList.OptionSelected) -> None:
        if 0 <= event.option_index < len(self.question.options):
            self._finish(self.question.options[event.option_index])

    @on(Input.Submitted, "#answer")
    def _typed(self, event: Input.Submitted) -> None:
        if event.value.strip():
            self._finish(event.value)

    @on(Button.Pressed, "#send")
    def _send(self) -> None:
        self.action_confirm()

    @on(Button.Pressed, "#skip")
    def _skip(self) -> None:
        self.action_skip()


from rbhcode.ctxwindow import COMPACT_CONTEXT, CONTEXT_PRESETS, format_window, parse_window  # noqa: F401


class ContextWindowScreen(ModalScreen["int | str | None"]):

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("down", "move(1)", show=False, priority=True),
        Binding("up", "move(-1)", show=False, priority=True),
    ]

    def __init__(self, configured: int, probe: "Callable[[], int | None] | None" = None):
        super().__init__()
        self.configured = configured
        self.probe = probe
        self.entries: list[int | str | None] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog", classes="small"):
            subtitle = Text.assemble(("now  ", C.DIM), (format_window(self.configured), C.SECONDARY))
            yield DialogHeader("Context window", subtitle, glyph="◧", close="screen.cancel")
            with Vertical(classes="dialog-body"):
                yield Static("Tokens the model keeps in mind. Match your server.",
                             classes="dialog-lead")
                yield HoverList(id="ctx-presets")
                yield Static("Or type a size", classes="dialog-label")
                yield ClipboardInput(placeholder="e.g. 48000 or 48k", id="ctx-custom")
                yield Static("", id="ctx-note")
            with DialogFooter():
                yield HintBar([("enter", "apply", "screen.apply"), ("↑↓", "choose"), ("esc", "close", "screen.cancel")],
                              classes="dialog-hints")

    def on_mount(self) -> None:
        options = self.query_one("#ctx-presets", OptionList)
        options.can_focus = False
        sizes = sorted({*CONTEXT_PRESETS, self.configured})
        for size in sizes:
            row = Text()
            row.append(f"{format_window(size):>6}", style=f"bold {C.SECONDARY}" if size == self.configured else C.TEXT)
            row.append("  tokens", style=C.DIM)
            if size == self.configured:
                row.append("   current", style=C.PRIMARY)
            options.add_option(Option(row))
            self.entries.append(size)
        options.add_option(Option("", disabled=True))
        self.entries.append(None)
        options.add_option(Option(Text("Compact the conversation now", style=C.MUTED)))
        self.entries.append(COMPACT_CONTEXT)
        options.highlighted = sizes.index(self.configured)
        self.query_one("#ctx-custom", Input).focus()
        if self.probe is not None:
            self._ask_server()

    @work(thread=True, exclusive=True, group="ctx-probe", exit_on_error=False)
    def _ask_server(self) -> None:
        try:
            limit = self.probe()
        except Exception:
            limit = None
        self.app.call_from_thread(self._show_server_limit, limit)

    def _show_server_limit(self, limit: int | None) -> None:
        try:
            note = self.query_one("#ctx-note", Static)
        except Exception:
            return
        if limit is None:
            return
        if limit < self.configured:
            note.update(Text(f"Server limit: {format_window(limit)}. That is what is used until you raise it "
                             "on the server.", style=C.WARNING))
        else:
            note.update(Text(f"Server limit: {format_window(limit)}", style=C.SECONDARY))

    def action_move(self, delta: int) -> None:
        options = self.query_one("#ctx-presets", OptionList)
        count = options.option_count
        i = options.highlighted or 0
        for _ in range(count):
            i = (i + delta) % count
            if self.entries[i] is not None:
                options.highlighted = i
                return

    def action_apply(self) -> None:
        typed = self.query_one("#ctx-custom", Input).value.strip()
        if typed:
            size = parse_window(typed)
            if size is None:
                self.query_one("#ctx-note", Static).update(Text(
                    "Enter a size of at least 1000 tokens, like 48000 or 48k.", style=C.ERROR))
                return
            self.dismiss(size)
            return
        i = self.query_one("#ctx-presets", OptionList).highlighted
        choice = self.entries[i] if i is not None and i < len(self.entries) else None
        if choice is not None:
            self.dismiss(choice)

    @on(Input.Submitted, "#ctx-custom")
    def _submitted(self) -> None:
        self.action_apply()

    @on(OptionList.OptionSelected, "#ctx-presets")
    def _selected(self) -> None:
        self.query_one("#ctx-custom", Input).value = ""
        self.action_apply()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.dismiss(None)


ADD_PROVIDER = "+add-provider"


class EffortPickerScreen(ModalScreen["str | None"]):
    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("enter", "apply", "Apply", show=False, priority=True),
        Binding("down", "move(1)", show=False, priority=True),
        Binding("up", "move(-1)", show=False, priority=True),
    ]

    def __init__(self, model: str, info: dict):
        super().__init__()
        self.model = model
        self.info = info
        self.entries: list[str | None] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog", classes="small"):
            yield DialogHeader("Reasoning effort", Text(self.model, style=C.SECONDARY),
                               glyph="◔", close="screen.cancel")
            with Vertical(classes="dialog-body"):
                yield Static("How hard the model thinks before it answers.", classes="dialog-lead")
                yield HoverList(id="effort-options")
                yield Static("", id="effort-dialog-note")
            with DialogFooter():
                yield HintBar([("enter", "apply", "screen.apply"), ("↑↓", "choose"),
                               ("esc", "close", "screen.cancel")], classes="dialog-hints")

    def on_mount(self) -> None:
        options = self.query_one("#effort-options", OptionList)
        note = self.query_one("#effort-dialog-note", Static)
        levels = list(self.info.get("levels") or [])
        current = self.info.get("effective") or self.info.get("requested") or AUTO
        if not levels:
            options.add_option(Option(Text("This model has no reasoning effort setting", style=C.DIM),
                                      disabled=True))
            self.entries.append(None)
            note.update(Text("The provider's own default is used.", style=C.DIM))
            return
        default = str(self.info.get("default_text") or self.info.get("default") or "")
        self.entries.append(AUTO)
        row = Text()
        row.append("Auto", style=f"bold {C.TEXT}")
        row.append(f"   model default ({default})" if default else "   model decides", style=C.DIM)
        if current == AUTO:
            row.append("   current", style=C.ACCENT)
        options.add_option(Option(row))
        for level in levels:
            self.entries.append(level)
            row = Text()
            row.append(effort_label(level), style=f"bold {C.TEXT}")
            row.append(f"   {level}", style=C.DIM)
            if current == level:
                row.append("   current", style=C.ACCENT)
            options.add_option(Option(row))
        try:
            options.highlighted = self.entries.index(current)
        except ValueError:
            options.highlighted = 0
        note.display = False
        options.focus()

    def action_move(self, delta: int) -> None:
        options = self.query_one("#effort-options", OptionList)
        if not self.entries:
            return
        i = options.highlighted or 0
        for _ in range(len(self.entries)):
            i = (i + delta) % len(self.entries)
            if self.entries[i] is not None:
                options.highlighted = i
                return

    def action_apply(self) -> None:
        options = self.query_one("#effort-options", OptionList)
        i = options.highlighted
        if i is None or i >= len(self.entries) or self.entries[i] is None:
            self.dismiss(None)
            return
        self.dismiss(self.entries[i])

    @on(OptionList.OptionSelected, "#effort-options")
    def _selected(self) -> None:
        self.action_apply()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.dismiss(None)


class ThemePickerScreen(ModalScreen["str | None"]):
    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("down", "move(1)", show=False, priority=True),
        Binding("up", "move(-1)", show=False, priority=True),
    ]
    HINTS = [("↑↓", "preview", ("screen.move(-1)", "screen.move(1)")),
             ("enter", "keep theme", "screen.choose"),
             ("esc", "cancel", "screen.cancel")]

    def __init__(self, current: str, themes: list[tuple[str, bool]], preview: Callable[[str], None]):
        super().__init__()
        self.current = current
        self.themes = themes
        self.preview = preview
        self.entries: list[str] = []
        self._shown = current
        self._timer = None

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog", classes="small"):
            subtitle = Text.assemble(("now using  ", C.DIM), (self.current, C.SECONDARY))
            yield DialogHeader("Change theme", subtitle, glyph="◐", close="screen.cancel")
            with Vertical(classes="dialog-body"):
                yield ClipboardInput(placeholder="Search themes", id="filter")
                yield Static("", id="picker-empty")
                yield HoverList(id="themes")
                yield Static(Text("The theme under the cursor is shown live. Esc puts the old one back.",
                                  style=C.DIM), id="picker-note")
            with DialogFooter():
                yield HintBar(self.HINTS, classes="dialog-hints", id="picker-footer")

    def on_mount(self) -> None:
        self._populate("")
        self.query_one("#themes", OptionList).can_focus = False
        self.query_one("#filter", Input).focus()

    def _populate(self, query: str) -> None:
        options = self.query_one("#themes", OptionList)
        options.clear_options()
        matches = []
        for i, (name, dark) in enumerate(self.themes):
            score = fuzzy_score(query, name)
            if score is not None:
                matches.append((-score if query else i, name, dark))
        matches.sort(key=lambda t: (t[0], t[1].lower()))
        self.entries = [name for _, name, _ in matches]
        for _, name, _dark in matches:
            style = f"bold {C.ACCENT}" if name == self.current else C.TEXT
            options.add_option(Option(Text(name, style=style)))
        found = bool(self.entries)
        empty = self.query_one("#picker-empty", Static)
        empty.display = not found
        options.display = found
        if found:
            options.highlighted = self.entries.index(self.current) if not query and self.current in self.entries else 0
            self._show(self.entries[options.highlighted], now=not query)
        else:
            empty.update(Text(f"No theme matches “{query}”.", style=C.MUTED))
            self._show(self.current)

    PREVIEW_DELAY = 0.07

    def _show(self, name: str, now: bool = False) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if name == self._shown:
            return
        if now:
            self._apply(name)
        else:
            self._timer = self.set_timer(self.PREVIEW_DELAY, lambda: self._apply(name))

    def _apply(self, name: str) -> None:
        self._timer = None
        if name != self._shown:
            self._shown = name
            self.preview(name)

    @on(OptionList.OptionHighlighted, "#themes")
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if 0 <= event.option_index < len(self.entries):
            self._show(self.entries[event.option_index])

    @on(Input.Changed, "#filter")
    def _filter(self, event: Input.Changed) -> None:
        self._populate(event.value.strip())

    @on(Input.Submitted, "#filter")
    def _submit(self) -> None:
        self.action_choose()

    @on(OptionList.OptionSelected, "#themes")
    def _selected(self) -> None:
        self.action_choose()

    def action_move(self, delta: int) -> None:
        options = self.query_one("#themes", OptionList)
        if self.entries:
            options.highlighted = ((options.highlighted or 0) + delta) % len(self.entries)

    def action_choose(self) -> None:
        options = self.query_one("#themes", OptionList)
        i = options.highlighted
        if i is not None and i < len(self.entries):
            self._show(self.entries[i], now=True)
            self.dismiss(self.entries[i])

    def action_cancel(self) -> None:
        self._show(self.current, now=True)
        self.dismiss(None)

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.action_cancel()


class ModelPickerScreen(ModalScreen["tuple[str, bool] | None"]):

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("ctrl+r", "fetch", "Fetch models", show=False, priority=True),
        Binding("ctrl+a", "add_provider", "Add provider", show=False, priority=True),
        Binding("ctrl+s", "save_model", "Save model", show=False, priority=True),
        Binding("ctrl+d", "remove_model", "Remove model", show=False, priority=True),
        Binding("down", "move(1)", show=False, priority=True),
        Binding("up", "move(-1)", show=False, priority=True),
    ]

    HINT_TIERS = [
        ([("enter", "select", "screen.choose"),
          ("ctrl+r", "load all", "screen.fetch"),
          ("ctrl+s", "save model", "screen.save_model"),
          ("ctrl+d", "remove", "screen.remove_model"),
          ("ctrl+a", "add provider", "screen.add_provider"),
          ("esc", "close", "screen.cancel")], "   "),
        ([("enter", "select", "screen.choose"),
          ("ctrl+r", "load all", "screen.fetch"),
          ("ctrl+s", "save model", "screen.save_model"),
          ("ctrl+d", "remove", "screen.remove_model"),
          ("ctrl+a", "add provider", "screen.add_provider"),
          ("esc", "close", "screen.cancel")], "  "),
        ([("enter", "select", "screen.choose"),
          ("ctrl+r", "load", "screen.fetch"),
          ("ctrl+s", "save", "screen.save_model"),
          ("ctrl+d", "remove", "screen.remove_model"),
          ("ctrl+a", "add", "screen.add_provider"),
          ("esc", "close", "screen.cancel")], " "),
    ]
    HINTS_FULL = HINT_TIERS[0][0]

    def __init__(self, current: str, providers: dict[str, ProviderConfig], cache: dict[str, list[str]],
                 fetch: Callable[[str], list[str]],
                 add_model: Callable[[str, str], bool] | None = None,
                 remove_model: Callable[[str, str], bool] | None = None):
        super().__init__()
        self.current = current
        self.providers = providers
        self.cache = cache
        self.fetch = fetch
        self.add_model = add_model
        self.remove_model = remove_model
        self.entries: list[str | None] = []
        self._keep_once: str | None = None

    DEFAULT_NOTE = "Only some models are listed. Ctrl+R loads all of the highlighted provider."
    TIP = "Tip: only some models are listed. Press Ctrl+R to load all of the highlighted provider."

    def _fit_footer(self) -> None:
        bar = self.query_one("#picker-footer", HintBar)
        width = bar.size.width
        if width <= 0:
            return
        for pairs, gap in self.HINT_TIERS:
            if key_hints(pairs, gap).cell_len <= width:
                break
        bar.set_pairs(pairs, gap)

    def on_resize(self) -> None:
        self.call_after_refresh(self._fit_footer)
        self.call_after_refresh(lambda: self._populate(self.query_one("#filter", Input).value.strip()))

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            subtitle = Text.assemble(("now using  ", C.DIM), (self.current or "nothing yet", C.SECONDARY))
            yield DialogHeader("Switch model", subtitle, glyph="⇄", close="screen.cancel")
            with Vertical(classes="dialog-body"):
                yield ClipboardInput(placeholder="Search, or type any provider/model, e.g. anthropic/claude-opus-5-5", id="filter")
                yield Static("", id="picker-empty")
                yield HoverList(id="models")
                yield Static(Text(self.DEFAULT_NOTE, style=C.DIM), id="picker-note")
            with DialogFooter():
                yield HintBar(self.HINTS_FULL, classes="dialog-hints", id="picker-footer")

    def _note(self, note: str) -> None:
        extra = Text(f"\n{note}", style=C.ACCENT) if note else None
        self.query_one("#picker-footer", HintBar).set_hints(extra=extra)

    def on_mount(self) -> None:
        self._populate("")
        self.query_one("#models", OptionList).can_focus = False
        self.query_one("#filter", Input).focus()
        self.call_after_refresh(self._fit_footer)
        self.call_after_refresh(lambda: self._populate(""))

    def _candidates(self) -> list[tuple[str, str]]:
        seen: dict[str, str] = {}
        if self.current:
            seen[self.current] = "current"
        for name, pc in self.providers.items():
            if pc.default_model:
                seen.setdefault(f"{name}/{pc.default_model}", pc.auth_status())
            for m in pc.models:
                seen.setdefault(f"{name}/{m}", "saved")
        for name, models in self.cache.items():
            for m in models:
                seen.setdefault(m, "from API")
        return list(seen.items())

    def _key_state(self, provider: str) -> str:
        pc = self.providers.get(provider)
        if pc is None:
            return ""
        status = pc.auth_status()
        if status.endswith("missing"):
            return "missing"
        if status == "stored key" or status.endswith(" set"):
            return "ready"
        return ""

    def _populate(self, query: str, keep: str | None = None) -> None:
        options = self.query_one("#models", OptionList)
        options.clear_options()
        scored = []
        for i, (model, meta) in enumerate(self._candidates()):
            s = fuzzy_score(query, model)
            if s is not None:
                scored.append((-s if query else i, model, meta))
        if query:
            scored.sort(key=lambda t: (t[0], t[1].lower()))
        else:
            scored.sort(key=lambda t: t[1].lower())
        shown = scored[:200]
        typed = query.strip()
        provider, _, rest = typed.partition("/")
        if provider in self.providers and rest and typed not in {m for _, m, _ in shown}:
            shown.append((0, typed, "new: Ctrl+S saves it"))
        avail = options.size.width if options.size.width else max(50, round((self.app.size.width or 100) * 0.9) - 9)
        avail = max(30, avail - 7)
        column = min(48, max((cell_len(m) for _, m, _ in shown), default=0), max(10, avail - 12))
        room = max(0, avail - column - 5)
        self.entries = []
        for _, model, meta in shown:
            provider, _, name = model.partition("/")
            self.entries.append(model)
            key_state = self._key_state(provider)
            unusable = key_state == "missing"
            label = Text("● " if model == self.current else "  ", style=C.ACCENT, no_wrap=True, overflow="ellipsis")
            if cell_len(model) <= column:
                label.append(provider, style=C.DIM if unusable else C.SECONDARY)
                label.append("/", style=C.DIM)
                label.append(name, style=C.MUTED if unusable else f"bold {C.TEXT}")
                pad = column - cell_len(model)
            else:
                label.append(clip(model, column), style=C.MUTED if unusable else f"bold {C.TEXT}")
                pad = 0
            if meta == "current" or meta.startswith("new:"):
                shown_meta, meta_style = meta, C.DIM
            elif unusable:
                shown_meta, meta_style = "needs API key", C.WARNING
            elif key_state == "ready":
                shown_meta, meta_style = "API key set", C.SUCCESS
            else:
                shown_meta, meta_style = "", C.DIM
            pc = self.providers.get(provider)
            if pc is not None and name in pc.models and not shown_meta.startswith("new:"):
                shown_meta = f"{shown_meta} · saved" if shown_meta else "saved"
            if shown_meta:
                label.append(" " * max(4, pad + 5) + clip(shown_meta, room), style=meta_style)
            options.add_option(Option(label))
        has_models = any(e is not None for e in self.entries)
        if has_models:
            options.highlighted = next((i for i, e in enumerate(self.entries) if keep and e == keep),
                                       next(i for i, e in enumerate(self.entries) if e is not None))
        empty = self.query_one("#picker-empty", Static)
        empty.display = not has_models
        if not has_models:
            empty.update(Text(f"No model matches “{typed}”. Press Enter to use it exactly as typed "
                              "(provider/model), or Ctrl+A to add a provider first.", style=C.MUTED))
        options.display = has_models
        self._update_note()

    def _update_note(self) -> None:
        note = self.query_one("#picker-note", Static)
        options = self.query_one("#models", OptionList)
        i = options.highlighted
        model = self.entries[i] if i is not None and i < len(self.entries) else None
        provider, _, name = (model or "").partition("/")
        pc = self.providers.get(provider)
        if pc is None or not name:
            text = self.DEFAULT_NOTE
        elif name in pc.models:
            text = f"Saved in {provider}'s list. Ctrl+D removes it."
        elif name == pc.default_model:
            text = f"{provider}'s default model. Change it in Providers (F4)."
        elif model in self.cache.get(provider, []):
            text = "Loaded from the provider, not saved. Ctrl+S keeps it in your list."
        else:
            text = f"Not in {provider}'s list yet. Ctrl+S saves it for good."
        out = Text(text, style=C.DIM)
        if text != self.DEFAULT_NOTE:
            out.append("\n" + self.TIP, style=C.MUTED)
        if pc is not None and name:
            from rbhcode.reasoning import default_text, support_for

            support = support_for(pc.type, name, provider_name=provider, base_url=pc.base_url)
            if support.levels:
                default = default_text(support) or "model default"
                out.append(f"\nReasoning effort: {', '.join(support.levels)}  ·  default {default}", style=C.DIM)
            else:
                out.append("\nReasoning effort: not available for this model", style=C.DIM)
        note.update(out)

    @on(OptionList.OptionHighlighted, "#models")
    def _highlighted(self) -> None:
        self._update_note()

    @on(Input.Changed, "#filter")
    def _filter(self, event: Input.Changed) -> None:
        keep, self._keep_once = self._keep_once, None
        self._populate(event.value.strip(), keep=keep)

    @on(Input.Submitted, "#filter")
    def _submit(self) -> None:
        self.action_choose()

    @on(OptionList.OptionSelected, "#models")
    def _selected(self) -> None:
        self.action_choose()

    def action_move(self, delta: int) -> None:
        options = self.query_one("#models", OptionList)
        count = options.option_count
        if not any(e is not None for e in self.entries):
            return
        i = options.highlighted or 0
        for _ in range(count):
            i = (i + delta) % count
            if self.entries[i] is not None:
                options.highlighted = i
                return

    def _choice(self) -> str | None:
        options = self.query_one("#models", OptionList)
        typed = self.query_one("#filter", Input).value.strip()
        if options.highlighted is not None and options.highlighted < len(self.entries):
            picked = self.entries[options.highlighted]
            if picked is not None:
                return picked
        return typed or None

    def action_choose(self) -> None:
        choice = self._choice()
        if choice:
            self.dismiss((choice, True))

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_add_provider(self) -> None:
        self.dismiss((ADD_PROVIDER, False))

    def _highlighted_model(self) -> str | None:
        options = self.query_one("#models", OptionList)
        i = options.highlighted
        return self.entries[i] if i is not None and i < len(self.entries) else None

    def _typed_target(self) -> tuple[str, str] | None:
        typed = self.query_one("#filter", Input).value.strip()
        highlighted = self._highlighted_model()
        if typed:
            provider, _, name = typed.partition("/")
            if name and provider in self.providers:
                return provider, name.strip()
            if "/" not in typed:
                owner = (highlighted or self.current).partition("/")[0]
                if owner in self.providers:
                    return owner, typed
            return None
        if highlighted:
            provider, _, name = highlighted.partition("/")
            if provider in self.providers and name:
                return provider, name
        return None

    def action_save_model(self) -> None:
        if self.add_model is None:
            return
        target = self._typed_target()
        if target is None:
            self._note("Type provider/model (or just the model name) first, then press ctrl+s.")
            return
        provider, name = target
        pc = self.providers.get(provider)
        if pc is not None and (name == pc.default_model or name in pc.models):
            self._note(f"{provider}/{name} is already in the list.")
            return
        try:
            added = self.add_model(provider, name)
        except Exception as e:
            self._note(f"Could not save {provider}/{name}: {e}"[:300])
            return
        self._clear_filter(keep=f"{provider}/{name}")
        self._note(f"Saved {provider}/{name} to your list." if added else f"{provider}/{name} is already in the list.")

    def _clear_filter(self, keep: str | None) -> None:
        box = self.query_one("#filter", Input)
        if box.value:
            self._keep_once = keep
            box.value = ""
        else:
            self._populate("", keep=keep)

    def action_remove_model(self) -> None:
        if self.remove_model is None:
            return
        model = self._highlighted_model()
        provider, _, name = (model or "").partition("/")
        pc = self.providers.get(provider)
        if pc is None or not name:
            self._note("Highlight a saved model first, then press ctrl+d.")
            return
        if name not in pc.models:
            if name == pc.default_model:
                self._note(f"{model} is {provider}'s default model. Change it in Providers (F4).")
            else:
                self._note(f"{model} is not in your saved list, so there is nothing to remove.")
            return
        try:
            removed = self.remove_model(provider, name)
        except Exception as e:
            self._note(f"Could not remove {model}: {e}"[:300])
            return
        query = self.query_one("#filter", Input).value.strip()
        i = self.query_one("#models", OptionList).highlighted or 0
        self._populate(query)
        options = self.query_one("#models", OptionList)
        if options.option_count:
            options.highlighted = min(i, options.option_count - 1)
        self._note(f"Removed {model} from your list." if removed else f"{model} was not in the list.")

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.dismiss(None)

    def action_fetch(self) -> None:
        choice = self._choice() or self.current
        provider = choice.split("/", 1)[0]
        if provider not in self.providers:
            return
        self._note(f"Fetching models from {provider}…")
        self._fetch_models(provider)

    @work(thread=True, exclusive=True)
    def _fetch_models(self, provider: str) -> None:
        try:
            models = self.fetch(provider)
            note = f"Loaded {len(models)} models from {provider}"
        except Exception as e:
            models, note = [], f"Could not list models for {provider}: {e}"
        self.app.call_from_thread(self._fetched, provider, models, note)

    def _fetched(self, provider: str, models: list[str], note: str) -> None:
        if models:
            self.cache[provider] = models
        self._populate(self.query_one("#filter", Input).value.strip(), keep=self._choice())
        self._note(note[:300])


HELP_SECTIONS: list[tuple[str, list[tuple[str, str]]]] = [
    ("Writing", [
        ("Enter", "Send message (or accept the highlighted completion)"),
        ("Shift+Enter / Ctrl+J", "New line"),
        ("/", "Slash commands"),
        ("Ctrl+V", "Paste: a screenshot is attached, text is inserted"),
        ("Alt+V", "Attach the image on the clipboard (if Ctrl+V is taken by your terminal)"),
        ("Drag & drop", "Drop an image onto the terminal to upload it"),
        ("Alt+I", "Upload image: opens the image picker (also under the prompt, and in Ctrl+P)"),
        ("Ctrl+P", "Menu: search every action (models, theme, chats, modes, Upload image…)"),
        ("Backspace", "On an empty prompt: remove the last image"),
        ("Tab", "Accept completion"),
        ("↑ / ↓", "Prompt history, or move in the completion menu"),
    ]),
    ("Agent", [
        ("Esc", "Interrupt the agent (also stops a running command)"),
        ("Shift+Tab", "Cycle permission mode: edit → plan → ask → auto"),
        ("Ctrl+O", "Switch model (inside: Ctrl+S save model, Ctrl+D remove saved, Ctrl+A add provider, Ctrl+R fetch models)"),
        ("F4  ·  /providers", "Providers: add a server URL, API key and models; edit, test, remove"),
    ]),
    ("View", [
        ("F2", "Chats panel (saved conversations; Enter open · n new · / search · r rename · d delete · D clear all)"),
        ("Ctrl+N", "New chat (the current one stays saved)"),
        ("Ctrl+B / F3", "Details panel (session, tasks, context)"),
        ("Alt+M", "Hide / show the mascot in the details panel"),
        ("Ctrl+T", "Expand / collapse all tool output"),
        ("PgUp / PgDn", "Scroll conversation"),
        ("Click / Enter", "Expand a tool card"),
    ]),
    ("General", [
        ("Ctrl+C", "Copy selection · interrupt · clear input · quit (press twice)"),
        ("Ctrl+Shift+C", "Copy selection (needs a terminal that passes this key to apps; otherwise use Ctrl+C)"),
        ("Ctrl+Q / Ctrl+D", "Quit"),
        ("F1", "This help"),
        ("Alt+… on macOS", "Alt shortcuts need Option as Meta turned on in your terminal settings"),
    ]),
]


QUICK_START = [
    ("Ask", "type what you want done and press Enter"),
    ("Show", "paste or drop an image, or click image under the prompt (Alt+I); / for commands"),
    ("Review", "the agent asks before it edits files or runs commands: y allows, n denies"),
    ("Menu", "press Ctrl+P for every action: models, theme, chats, modes, image upload and more"),
    ("Stop", "press Esc at any time to interrupt"),
]


def _grid(key_width: int = 22) -> Table:
    grid = Table.grid(padding=(0, 3))
    grid.add_column(no_wrap=True, min_width=key_width)
    grid.add_column()
    return grid


def _section(title: str, width: int = 96) -> Text:
    line = Text(no_wrap=True)
    line.append(title.upper() + " ", style=f"bold {C.PRIMARY}")
    line.append("─" * max(4, width - len(title) - 1), style=C.BORDER)
    return line


def help_renderable() -> Group:
    parts: list = [_section("Quick start")]
    grid = _grid(10)
    for step, desc in QUICK_START:
        grid.add_row(Text(step, style=f"bold {C.ACCENT}"), Text(desc, style=C.TEXT))
    parts += [grid, Text("")]
    for title, rows in HELP_SECTIONS:
        parts.append(_section(title))
        grid = _grid()
        for key, desc in rows:
            grid.add_row(Text(key, style=C.SECONDARY), Text(desc, style=C.TEXT))
        parts += [grid, Text("")]
    parts.append(_section("Commands"))
    grid = _grid(32)
    for c in COMMANDS:
        grid.add_row(Text(f"/{c.name} {c.args}".rstrip(), style=C.SECONDARY), Text(c.description, style=C.TEXT))
    parts += [grid, Text(""), _section("Permission modes")]
    grid = _grid(32)
    for mode, desc in MODE_HELP.items():
        grid.add_row(Text(mode, style=f"bold {MODE_STYLES[mode]}"), Text(desc, style=C.TEXT))
    parts.append(grid)
    parts += [Text(""), credit_text()]
    return Group(*parts)


class HelpScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape,f1,q", "close", "Close", show=False)]

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.dismiss(None)

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield DialogHeader("Help", Text("shortcuts, commands and how things work", style=C.MUTED), glyph="?",
                               close="screen.close")
            with VerticalScroll(id="help-body"):
                yield Static(help_renderable())
            with DialogFooter():
                yield HintBar([("↑↓", "scroll", ("screen.scroll_help(-1)", "screen.scroll_help(1)")),
                               ("esc", "close", "screen.close")], classes="dialog-hints")

    def action_close(self) -> None:
        self.dismiss(None)

    def action_scroll_help(self, direction: int) -> None:
        body = self.query_one("#help-body", VerticalScroll)
        body.scroll_relative(y=3 * direction, animate=False)


class FilePicker(DirectoryTree):

    HIDDEN = {"node_modules", "__pycache__", "venv", "target", "dist", "build"}

    @classmethod
    def shown(cls, path: Path) -> bool:
        if path.name.startswith(".") or path.name in cls.HIDDEN:
            return False
        try:
            return path.is_dir() or path.suffix.lower() in IMAGE_EXTENSIONS
        except OSError:
            return False

    def filter_paths(self, paths: Iterable[Path]) -> Iterable[Path]:
        return [p for p in paths if self.shown(p)]


def folder_summary(path: Path) -> str:
    try:
        names = os.listdir(path)
    except PermissionError:
        return "no permission to open this folder"
    except OSError as e:
        return e.strerror or "cannot be read"
    shown = [n for n in names if FilePicker.shown(path / n)]
    if not shown:
        return "no images here"
    folders = sum((path / n).is_dir() for n in shown)
    images = len(shown) - folders
    parts = [f"{images} image{'s' if images != 1 else ''}"] if images else []
    if folders:
        parts.append(f"{folders} folder{'s' if folders != 1 else ''}")
    return " · ".join(parts)


class ImageUploadScreen(ModalScreen["list[Attachment]"]):

    BINDINGS = [
        Binding("escape", "done", "Done", show=False),
        Binding("down", "focus_tree", "Browse", show=False),
        Binding("alt+w", "place('project')", "Project", show=False),
        Binding("alt+h", "place('home')", "Home", show=False),
        Binding("alt+d", "place('downloads')", "Downloads", show=False),
        Binding("alt+p", "place('pictures')", "Pictures", show=False),
    ]

    def __init__(self, root: Path):
        super().__init__()
        self.root = root
        self.project = root
        self.chosen: dict[str, Attachment] = {}

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield DialogHeader("Upload image", Text("png, jpg, gif or webp", style=C.MUTED),
                               glyph="▣", close="screen.done")
            with Vertical(classes="dialog-body", id="attach-body"):
                yield ClipboardInput(placeholder="Paste or type a path. A folder opens, an image gets selected", id="attach-path")
                yield HintBar([("alt+w", "project", "screen.place('project')"), ("alt+h", "home", "screen.place('home')"),
                               ("alt+d", "downloads", "screen.place('downloads')"),
                               ("alt+p", "pictures", "screen.place('pictures')")],
                              prefix=Text("Go to   ", style=C.MUTED), id="attach-jump")
                yield Static(self._where(), id="attach-where")
                yield FilePicker(self.root, id="attach-tree")
                yield Static(self._status(), id="attach-status")
            with DialogFooter():
                with Horizontal(classes="buttons"):
                    yield Button("Clear selection", id="attach-clear", disabled=True)
                    yield Button(self._done_label(), id="attach-done", variant="primary")
                yield HintBar([("enter", "select / open", "screen.select"), ("tab", "switch between path and list", "screen.swap"),
                               ("esc", "done", "screen.done")], classes="dialog-hints")

    def on_mount(self) -> None:
        self.query_one("#attach-path", Input).focus()

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.action_done()

    def _done_label(self):
        n = len(self.chosen)
        return key_label(f"Upload {n} image{'s' if n != 1 else ''}" if n else "Done", "esc")

    def _where(self) -> Text:
        return Text.assemble((short_path(self.root), C.MUTED), (f"   {folder_summary(self.root)}", C.DIM),
                             no_wrap=True, overflow="ellipsis")

    def _status(self) -> Text:
        if not self.chosen:
            return Text("Nothing selected yet. Highlight an image and press Enter to pick it; pick as many as you like.",
                        style=C.MUTED)
        names = ", ".join(a.name for a in self.chosen.values())
        return Text.assemble((f"{icons().ok} ", f"bold {C.SUCCESS}"), (f"{len(self.chosen)} selected   ", C.TEXT),
                             (clip(names, 70), C.MUTED))

    def _refresh(self) -> None:
        self.query_one("#attach-status", Static).update(self._status())
        self.query_one("#attach-done", Button).label = self._done_label()
        self.query_one("#attach-clear", Button).disabled = not self.chosen

    @on(Button.Pressed, "#attach-clear")
    def _clear(self, event: Button.Pressed) -> None:
        event.stop()
        self.chosen.clear()
        self._refresh()
        self.query_one("#attach-path", Input).focus()

    @on(Button.Pressed, "#attach-done")
    def _done_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_done()

    def _toggle(self, path: Path) -> None:
        key = str(path.resolve())
        if key in self.chosen:
            del self.chosen[key]
        elif len(self.chosen) >= MAX_ATTACHMENTS:
            self.notify(f"At most {MAX_ATTACHMENTS} attachments fit in one message.", severity="warning",
                        timeout=4, markup=False)
        else:
            try:
                self.chosen[key] = add_image_path(path)
            except AttachmentError as e:
                self.notify(str(e), severity="warning", timeout=5, markup=False)
        self._refresh()

    async def _open_folder(self, folder: Path) -> None:
        self.root = folder
        body = self.query_one("#attach-body")
        await self.query_one("#attach-tree").remove()
        await body.mount(FilePicker(folder, id="attach-tree"), before=self.query_one("#attach-status"))
        self.query_one("#attach-where", Static).update(self._where())

    async def action_place(self, name: str) -> None:
        home = Path.home()
        target = {"project": self.project, "home": home, "downloads": home / "Downloads",
                  "pictures": home / "Pictures"}.get(name)
        if target is not None and target.is_dir():
            await self._open_folder(target)
        else:
            self.notify(f"{name.capitalize()} folder not found: {target}", severity="warning", timeout=4, markup=False)

    @on(Input.Submitted, "#attach-path")
    async def _path_entered(self, event: Input.Submitted) -> None:
        event.stop()
        raw = event.value.strip()
        if not raw:
            self.action_done()
            return
        path = resolve_user_path(raw, self.root)
        field = self.query_one("#attach-path", Input)
        if path is not None and path.is_dir():
            await self._open_folder(path.resolve())
            field.value = ""
        elif path is not None and path.is_file():
            self._toggle(path)
            field.value = ""
        else:
            self.notify(f"Nothing found at {raw}", severity="warning", timeout=4, markup=False)

    @on(DirectoryTree.FileSelected)
    def _file_selected(self, event: DirectoryTree.FileSelected) -> None:
        event.stop()
        self._toggle(Path(event.path))

    def action_select(self) -> None:
        if isinstance(self.focused, Input):
            field = self.query_one("#attach-path", Input)
            field.post_message(Input.Submitted(field, field.value))
        else:
            self.query_one("#attach-tree", FilePicker).action_select_cursor()

    def action_swap(self) -> None:
        if isinstance(self.focused, Input):
            self.query_one("#attach-tree", FilePicker).focus()
        else:
            self.query_one("#attach-path", Input).focus()

    def action_focus_tree(self) -> None:
        if isinstance(self.focused, Input):
            self.query_one("#attach-tree", FilePicker).focus()

    def action_done(self) -> None:
        self.dismiss(list(self.chosen.values()))


class AttachmentPreviewScreen(ModalScreen[None]):

    BINDINGS = [
        Binding("escape,enter,space,q", "close", "Close", show=False),
        Binding("o", "open_external", "Open", show=False),
    ]
    PREVIEW_LINES = 60
    MAX_ROWS = 20

    def __init__(self, attachment: Attachment):
        super().__init__()
        self.attachment = attachment

    def compose(self) -> ComposeResult:
        att = self.attachment
        with Vertical(id="dialog"):
            title = Text(no_wrap=True, overflow="ellipsis")
            title.append(att.name, style=f"bold {C.TEXT}")
            details = " · ".join(p for p in (att.describe(), att.media_type) if p)
            yield DialogHeader(title, Text(details, style=C.MUTED) if details else "",
                               glyph="▣" if att.is_image else "▤", glyph_color=attachment_color(att),
                               close="screen.close")
            body = self._body()
            with Vertical(classes="dialog-body"):
                if isinstance(body, Widget):
                    yield body
                else:
                    with VerticalScroll(id="preview"):
                        yield Static(body)
            with DialogFooter():
                with Horizontal(classes="buttons"):
                    if att.is_image:
                        yield Button(key_label("Open full size", "o"), id="open")
                    yield Button(key_label("Close", "esc"), id="close", variant="primary")

    def _columns(self) -> int:
        return max(30, min(104, int(self.app.size.width * 0.9)) - 8)

    def _body(self):
        att = self.attachment
        if att.is_image:
            cols = self._columns()
            graphics = terminal_image_class()
            if graphics is not None:
                try:
                    width, height = fit_cells(att.width or 16, att.height or 9, cols, self.MAX_ROWS)
                    widget = graphics(att.path)
                    widget.styles.width, widget.styles.height = width, height
                    widget.styles.margin = (0, 0, 1, 0)
                    return widget
                except Exception:
                    pass
            cells = thumbnail_cells(att.path, cols=cols, rows=self.MAX_ROWS)
            if cells is not None:
                return render_cells(cells)
            return Text("No preview here. Press o to open the image in your viewer.", style=C.DIM)
        try:
            lines = Path(att.path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as e:
            return Text(f"Could not read the file: {e.strerror or e}", style=C.ERROR)
        shown = "\n".join(lines[:self.PREVIEW_LINES])
        if len(lines) > self.PREVIEW_LINES:
            shown += f"\n… {len(lines) - self.PREVIEW_LINES} more lines"
        return code(shown, Syntax.guess_lexer(att.path, shown))

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.dismiss(None)

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "open":
            self.action_open_external()
        else:
            self.dismiss(None)

    def action_open_external(self) -> None:
        att = self.attachment
        if (att.is_image and open_viewer(att.path, att.name)) or open_external(att.path):
            self.notify("Opened in a viewer window", timeout=1.5)
        else:
            self.notify("Could not start a viewer on this system.", severity="warning", timeout=4)

    def action_close(self) -> None:
        self.dismiss(None)


class RenameChatScreen(ModalScreen["str | None"]):

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    def __init__(self, title: str):
        super().__init__()
        self.current = title

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog", classes="small"):
            yield DialogHeader("Rename chat", glyph="✎", close="screen.cancel")
            with Vertical(classes="dialog-body"):
                yield Static("Give this chat a name you will recognize in the list.", classes="dialog-lead")
                yield ClipboardInput(value=self.current, placeholder="Chat title", id="rename-input", max_length=80)
            with DialogFooter():
                with Horizontal(classes="buttons"):
                    yield Button(key_label("Cancel", "esc"), id="cancel")
                    yield Button(key_label("Save", "enter"), id="save", variant="primary")

    def on_mount(self) -> None:
        field = self.query_one("#rename-input", Input)
        field.focus()
        field.select_all()

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.dismiss(None)

    @on(Input.Submitted)
    def action_save(self) -> None:
        value = self.query_one("#rename-input", Input).value.strip()
        self.dismiss(value or None)

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "save":
            self.action_save()
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmScreen(ModalScreen[bool]):

    BINDINGS = [
        Binding("y", "confirm", "Yes", show=False),
        Binding("n,escape", "cancel", "No", show=False),
        Binding("left", "focus_button(-1)", show=False),
        Binding("right", "focus_button(1)", show=False),
    ]

    def __init__(self, title: str, detail: str = "", confirm: str = "Delete", danger: bool = True):
        super().__init__()
        self.title_text, self.detail, self.confirm_label, self.danger = title, detail, confirm, danger

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog", classes="small danger" if self.danger else "small"):
            yield DialogHeader(self.title_text, glyph="⚠" if self.danger else "?",
                               glyph_color=C.ERROR if self.danger else C.PRIMARY, close="screen.cancel")
            if self.detail:
                with Vertical(classes="dialog-body"):
                    yield Static(Text(self.detail, style=C.TEXT), classes="dialog-lead")
            with DialogFooter():
                with Horizontal(classes="buttons"):
                    yield Button(key_label("Cancel", "n"), id="no")
                    yield Button(key_label(self.confirm_label, "y"), id="yes",
                                 variant="error" if self.danger else "primary")

    def on_mount(self) -> None:
        self.query_one("#no", Button).focus()

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.dismiss(False)

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "yes")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_focus_button(self, direction: int) -> None:
        buttons = list(self.query(Button))
        current = next((i for i, b in enumerate(buttons) if b.has_focus), 0)
        buttons[(current + direction) % len(buttons)].focus()
