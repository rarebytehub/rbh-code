
from __future__ import annotations

import copy
import os
import re
from dataclasses import dataclass
from urllib.parse import urlparse

from rich.cells import cell_len
from rich.text import Text
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, RadioButton, RadioSet, SelectionList, Static
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection

from rbhcode.config import PROVIDER_NAME_RE, ConfigError, ProviderConfig, clean_api_key
from rbhcode.palette import icons
from rbhcode.provider_presets import PRESETS, Preset, suggest_name
from rbhcode.provider_service import (
    ProviderService,
    check_connection,
    discover_models,
    normalize_base_url,
)
from rbhcode.models import ProviderError
from rbhcode.reasoning import (
    AUTO,
    default_text,
    effort_label,
    normalize_effort,
    resolve_effort,
    support_for,
)
from rbhcode.tui.dialog import (
    Choice,
    DialogFooter,
    DialogHeader,
    SectionTitle,
    StatusLine,
    clicked_outside,
    key_label,
)
from rbhcode.tui import clipboard
from rbhcode.tui.hoverlist import HoverList
from rbhcode.tui.screens import ConfirmScreen
from rbhcode.tui.theme import C
from rbhcode.tui.widgets import ClipboardInput, HintBar, clip

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LOCAL = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"}

KEY_NONE, KEY_ENV, KEY_PASTE = "none", "env", "paste"

class KeyInput(Input):

    def _take(self, text: str) -> None:
        key = clean_api_key(text)
        if key:
            self.insert_text_at_cursor(key)

    async def _on_paste(self, event: events.Paste) -> None:
        event.stop()
        event.prevent_default()
        self._take(event.text)

    def action_paste(self) -> None:
        text = clipboard.paste()
        if text is None:
            hint = getattr(self.screen, "_set_status", None)
            if hint:
                hint("warn", "Can't read the clipboard from here. Paste with Ctrl+Shift+V (Cmd+V on Mac, "
                             "right-click in some terminals).")
            return
        self._take(text)


@dataclass
class FormResult:
    name: str
    model: str | None
    use: bool


class PresetPickerScreen(ModalScreen["Preset | None"]):

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    GROUPS = (
        ("On this computer or your network", lambda p: p.local),
        ("Hosted services (need an API key)", lambda p: not p.local and bool(p.base_url)),
        ("Something else", lambda p: not p.base_url),
    )

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield DialogHeader("Add a provider", Text("step 1 of 2  ·  what do you want to connect to?", style=C.MUTED),
                               glyph="+", close="screen.cancel")
            with Vertical(classes="dialog-body"):
                yield HoverList(id="presets")
                yield Static("", id="preset-detail")
            with DialogFooter():
                yield HintBar([("↑↓", "move"), ("enter", "choose", "screen.choose"), ("esc", "cancel", "screen.cancel")],
                              classes="dialog-hints")

    def on_mount(self) -> None:
        options = self.query_one("#presets", OptionList)
        first = True
        width = max(len(p.label) for p in PRESETS) + 3
        for title, wanted in self.GROUPS:
            group = [p for p in PRESETS if wanted(p)]
            if not group:
                continue
            if not first:
                options.add_option(Option(Text(""), disabled=True))
            first = False
            options.add_option(Option(Text(title.upper(), style=f"bold {C.MUTED}"), disabled=True))
            for p in group:
                label = Text(no_wrap=True)
                label.append("  " + p.label.ljust(width), style=f"bold {C.TEXT}")
                label.append(p.blurb, style=C.MUTED)
                options.add_option(Option(label, id=p.key))
        options.highlighted = 1
        options.focus()
        self._detail(PRESETS[0])

    def _detail(self, preset: Preset | None) -> None:
        text = Text()
        if preset is not None:
            if preset.base_url:
                text.append("Address  ", style=C.DIM)
                text.append(preset.base_url, style=C.ACCENT)
            else:
                text.append("You will type the server address on the next screen.", style=C.MUTED)
            text.append("\n")
            if preset.key_env:
                text.append(f"Needs an API key (usually {preset.key_env}); you set it on the next screen.",
                            style=C.MUTED)
            elif preset.local:
                text.append("No API key needed.", style=C.MUTED)
            else:
                text.append("Ask whoever runs the server whether it needs an API key.", style=C.MUTED)
        self.query_one("#preset-detail", Static).update(text)

    @on(OptionList.OptionHighlighted, "#presets")
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        self._detail(next((p for p in PRESETS if p.key == event.option.id), None))

    @on(OptionList.OptionSelected, "#presets")
    def _selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(next((p for p in PRESETS if p.key == event.option.id), None))

    def action_choose(self) -> None:
        options = self.query_one("#presets", OptionList)
        if options.highlighted is not None:
            options.action_select()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.dismiss(None)


class ModelList(SelectionList[str]):

    BINDINGS = [
        Binding("enter", "make_default", "Make default", show=False),
        Binding("d", "make_default", "Make default", show=False),
    ]

    class MakeDefault(Message):
        def __init__(self, value: str) -> None:
            super().__init__()
            self.value = value

    def action_make_default(self) -> None:
        if self.highlighted is not None:
            self.post_message(self.MakeDefault(self.get_option_at_index(self.highlighted).value))


class ProviderFormScreen(ModalScreen["FormResult | None"]):

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("ctrl+s", "save(False)", "Save", show=False, priority=True),
        Binding("ctrl+u", "save(True)", "Save and use", show=False, priority=True),
        Binding("ctrl+r", "detect", "Detect models", show=False, priority=True),
        Binding("ctrl+t", "test", "Test", show=False, priority=True),
    ]

    def __init__(self, service: ProviderService, *, existing: ProviderConfig | None = None,
                 preset: Preset | None = None):
        super().__init__()
        self.service = service
        self.existing = existing
        self.preset = preset
        taken = set(service.providers)
        if existing:
            self.p_name, self.p_url, self.p_type = existing.name, existing.base_url, existing.type
            self.p_default = existing.default_model or ""
            self.saved = list(existing.models)
            self.p_context = str(existing.context_window or "")
            self.p_effort = existing.reasoning_effort or ""
            if existing.api_key:
                self.key_mode, self.key_env = KEY_PASTE, existing.api_key_env or ""
            elif existing.api_key_env:
                self.key_mode, self.key_env = KEY_ENV, existing.api_key_env
            else:
                self.key_mode, self.key_env = KEY_NONE, ""
        else:
            preset = preset or PRESETS[0]
            self.p_name, self.p_url, self.p_type = suggest_name(preset.name, taken), preset.base_url, preset.type
            self.p_default, self.saved, self.p_context = preset.default_model, [], ""
            self.p_effort = ""
            self.key_env = preset.key_env
            if preset.key_env:
                self.key_mode = KEY_ENV if os.environ.get(preset.key_env) else KEY_PASTE
            else:
                self.key_mode = KEY_NONE
        self.pool: list[str] = list(self.saved) + ([self.p_default] if self.p_default and self.p_default not in self.saved else [])
        self.checked: set[str] = set(self.saved)
        self.default = self.p_default
        self._rebuilding = False
        self._dirty = False
        self._auto_detect = False


    def compose(self) -> ComposeResult:
        if self.existing:
            subtitle = Text.assemble((self.existing.name, C.SECONDARY),
                                     (f"   {self.service.origin(self.existing.name)}", C.DIM))
            header = DialogHeader("Edit provider", subtitle, glyph="✎", close="screen.cancel")
        else:
            subtitle = Text(self.preset.label if self.preset else "", style=C.MUTED)
            header = DialogHeader("Add provider", subtitle, glyph="+", close="screen.cancel")
        with Vertical(id="dialog"):
            yield header
            with VerticalScroll(id="form-body"):
                with Vertical(classes="field"):
                    with Horizontal(classes="form-row"):
                        yield Static("Name", classes="form-label")
                        yield ClipboardInput(self.p_name, id="f-name", compact=True, max_length=64,
                                    placeholder="a short nickname, e.g. my-gpu", disabled=self.existing is not None)
                    yield Static("", id="name-note", classes="field-note")
                with Vertical(classes="field"):
                    with Horizontal(classes="form-row"):
                        yield Static("Server address", classes="form-label")
                        yield ClipboardInput(self.p_url, id="f-url", compact=True, select_on_focus=False,
                                    placeholder="localhost:11434  or  https://api.example.com/v1")
                    yield Static("", id="url-note", classes="field-note")
                with Vertical(classes="field"):
                    with Horizontal(classes="form-row"):
                        yield Static("API key", classes="form-label")
                        with RadioSet(id="f-keymode", classes="choice"):
                            yield Choice("None", value=self.key_mode == KEY_NONE, id="key-none")
                            yield Choice("Env variable", value=self.key_mode == KEY_ENV, id="key-env")
                            yield Choice("Paste key", value=self.key_mode == KEY_PASTE, id="key-paste")
                    with Horizontal(classes="form-row", id="key-row"):
                        yield Static("", classes="form-label")
                        yield KeyInput("", id="f-key", compact=True)
                    yield Static("", id="key-note", classes="field-note")

                with Horizontal(classes="section-row"):
                    yield SectionTitle("Models")
                    yield Button(key_label("Detect models", "ctrl+r"), id="detect", classes="ghost",
                                 tooltip="Ask the server which models it has")
                    yield Button(key_label("Test", "ctrl+t"), id="test", classes="ghost",
                                 tooltip="Send one tiny request to the default model")
                with Vertical(classes="field"):
                    with Horizontal(classes="form-row"):
                        yield Static("Default model", classes="form-label")
                        yield ClipboardInput(self.p_default, id="f-default", compact=True, placeholder="e.g. qwen3.8:27b")
                yield Static("", id="models-empty")
                with Horizontal(classes="form-row", id="models-row"):
                    yield Static("Your models", classes="form-label")
                    yield Static("", id="models-head")
                yield ModelList(id="f-models")
                yield Static(Text.assemble(("space ", C.SECONDARY), ("ticks a model    ", C.DIM),
                                           ("enter ", C.SECONDARY), ("makes it the default", C.DIM)),
                             id="models-keys", classes="field-note")
                with Vertical(classes="field", id="add-field"):
                    with Horizontal(classes="form-row"):
                        yield Static("Add a model", classes="form-label")
                        yield ClipboardInput("", id="f-add", compact=True, placeholder="type a name, press Enter")

                with Vertical(classes="field", id="type-field"):
                    with Horizontal(classes="form-row"):
                        yield Static("Works like", classes="form-label")
                        with RadioSet(id="f-type", classes="choice"):
                            yield Choice("OpenAI-compatible", value=self.p_type == "openai", id="type-openai")
                            yield Choice("Anthropic", value=self.p_type == "anthropic", id="type-anthropic")
                            yield Choice("Gemini", value=self.p_type == "gemini", id="type-gemini")
                    yield Static("Ollama, LM Studio, vLLM and most gateways are OpenAI-compatible. Gemini is Google's own API.",
                                 classes="field-note")
                with Vertical(classes="field", id="context-field"):
                    with Horizontal(classes="form-row"):
                        yield Static("Context size", classes="form-label")
                        yield ClipboardInput(self.p_context, id="f-context", compact=True, type="integer",
                                    placeholder="e.g. 32000")
                    yield Static("How many tokens the model can hold; lets long chats compact themselves.",
                                 classes="field-note")
                with Vertical(classes="field", id="effort-field"):
                    with Horizontal(classes="form-row"):
                        yield Static("Reasoning effort", classes="form-label")
                        yield Static("", id="effort-head")
                    yield HoverList(id="f-effort")
                    yield Static("", id="effort-note", classes="field-note")
            with DialogFooter():
                yield StatusLine(id="form-status")
                with Horizontal(classes="buttons"):
                    yield Button(key_label("Cancel", "esc"), id="cancel")
                    yield Button(key_label("Save & use", "ctrl+u"), id="save-use")
                    yield Button(key_label("Save", "ctrl+s"), id="save", variant="primary")


    def on_mount(self) -> None:
        wanted = (self.preset or PRESETS[0]).name
        note = self.query_one("#name-note", Static)
        if not self.existing and self.p_name != wanted:
            note.update(Text(f"“{wanted}” is already in your list, so this one is named “{self.p_name}”.",
                             style=C.DIM))
        else:
            note.display = False
        self._refresh_key_row()
        self._refresh_url_note()
        self._refresh_models()
        self._refresh_effort()
        self.query_one("#f-url", Input).focus()
        self.query_one("#f-url", Input).action_end()
        preset = self.preset
        if not self.existing and preset and preset.local and self.p_url:
            self.action_detect(auto=True)
        elif not self.existing and preset and preset.key_env and self.key_mode == KEY_ENV:
            self._set_status("ok", f"{preset.key_env} is set in your environment; it will be used as the API key.")
        else:
            self._set_status("info", self._idle_tip())

    def _idle_tip(self) -> str:
        if self.existing:
            return "Change anything, then press Save."
        if self.p_url:
            return "Press Detect models to see what the server offers, or just type a model name."
        return "Enter the server address, then press Detect models."

    def _set_status(self, kind: str, message: str) -> None:
        self.query_one("#form-status", StatusLine).show(kind, message)


    def _type(self) -> str:
        if self.query_one("#type-anthropic", RadioButton).value:
            return "anthropic"
        return "gemini" if self.query_one("#type-gemini", RadioButton).value else "openai"

    def _mode(self) -> str:
        if self.query_one("#key-env", RadioButton).value:
            return KEY_ENV
        if self.query_one("#key-paste", RadioButton).value:
            return KEY_PASTE
        return KEY_NONE

    def _url(self) -> str:
        return normalize_base_url(self.query_one("#f-url", Input).value, self._type())

    def _refresh_url_note(self) -> None:
        raw = self.query_one("#f-url", Input).value.strip()
        note = self.query_one("#url-note", Static)
        shown = self._url()
        note.display = bool(raw) and bool(shown) and shown != raw
        if note.display:
            note.update(Text.assemble(("→ ", C.DIM), (shown, C.ACCENT), ("   will be used", C.DIM)))

    def _refresh_key_row(self) -> None:
        mode = self._mode()
        key = self.query_one("#f-key", Input)
        row = self.query_one("#key-row")
        row.display = mode != KEY_NONE
        if mode == KEY_ENV:
            key.password = False
            key.placeholder = "name of the environment variable, e.g. TOGETHER_API_KEY"
            if not key.value and self.key_env:
                key.value = self.key_env
        elif mode == KEY_PASTE:
            key.password = True
            stored = bool(self.existing and self.existing.api_key)
            key.placeholder = "a key is stored; type to replace it" if stored else "paste your API key (input hidden)"
            if key.value == self.key_env:
                key.value = ""
        self._refresh_key_note()

    def _refresh_key_note(self) -> None:
        note = self.query_one("#key-note", Static)
        mode, url = self._mode(), self._url()
        parsed = urlparse(url)
        text = Text()
        if mode == KEY_PASTE:
            typed = clean_api_key(self.query_one("#f-key", Input).value)
            if typed:
                shown = f"{typed[:4]}…{typed[-4:]}" if len(typed) > 12 else "…"
                text.append(f"{icons().ok} Key received: {len(typed)} characters ({shown}). "
                            "Stored in providers.toml, readable only by you.", style=C.SUCCESS)
            elif self.existing and self.existing.api_key:
                text.append("Nothing pasted yet: Save keeps the key already stored. Paste a new one to replace it.",
                            style=C.WARNING)
            else:
                text.append("Stored in providers.toml, readable only by you.", style=C.DIM)
        elif mode == KEY_ENV:
            name = self.query_one("#f-key", Input).value.strip()
            if name and _ENV_NAME.match(name):
                if os.environ.get(name):
                    text.append(f"{icons().ok} {name} is set", style=C.SUCCESS)
                else:
                    text.append(f"{name} is not set in this terminal yet; export it before using the provider",
                                style=C.WARNING)
        elif parsed.scheme == "https" and parsed.hostname not in _LOCAL and parsed.hostname and "." in parsed.hostname:
            text.append("Hosted servers usually need an API key.", style=C.WARNING)
        if mode != KEY_NONE and parsed.scheme == "http" and parsed.hostname not in _LOCAL and parsed.hostname \
                and "." in parsed.hostname:
            text.append("   The key would be sent over plain http.", style=C.WARNING)
        note.update(text)
        note.display = bool(text.plain)

    def _effort_model(self) -> str:
        return self.query_one("#f-default", Input).value.strip() or self.p_default

    def _effort_support(self, model: str | None = None):
        return support_for(self._type(), model or self._effort_model(),
                           provider_name=self._pname() or "provider", base_url=self._url())

    def _refresh_effort(self) -> None:
        head = self.query_one("#effort-head", Static)
        note = self.query_one("#effort-note", Static)
        lst = self.query_one("#f-effort", OptionList)
        model = self._effort_model()
        support = self._effort_support(model)
        lst.clear_options()
        head.update(Text(model or "this model", style=C.SECONDARY))
        if not support.levels:
            lst.display = False
            note.update(Text("This model does not expose a reasoning effort setting.", style=C.DIM))
            return
        lst.display = True
        default = default_text(support) or "model default"
        lst.add_option(Option(Text.assemble(("Auto", C.TEXT), (f"   model default ({default})", C.DIM)),
                              id=AUTO))
        for level in support.levels:
            lst.add_option(Option(Text.assemble((effort_label(level), C.TEXT), (f"   {level}", C.DIM)), id=level))
        stored = normalize_effort(self.p_effort) or AUTO
        wanted = AUTO if stored == AUTO else (resolve_effort(stored, support) or AUTO)
        lst.highlighted = 0 if wanted == AUTO else 1 + support.levels.index(wanted)
        message = f"Supported: {', '.join(support.levels)}   ·   default: {default}"
        if stored != AUTO and wanted != stored:
            message += f"   ·   '{stored}' is not available here; using '{wanted}'"
        note.update(Text(message, style=C.DIM))

    @on(OptionList.OptionSelected, "#f-effort")
    def _effort_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        value = event.option.id or AUTO
        self.p_effort = "" if value == AUTO else value
        self._dirty = True
        self._refresh_effort()
        self._set_status("ok", f"Reasoning effort: {effort_label(value)}.")


    def _label(self, model: str) -> Text:
        t = Text()
        t.append(model, style=f"bold {C.TEXT}" if model == self.default else C.TEXT)
        if model == self.default:
            t.append("   ★ default", style=C.ACCENT)
        return t

    def _refresh_models(self, keep: str | None = None) -> None:
        lst = self.query_one(ModelList)
        head = self.query_one("#models-head", Static)
        empty = self.query_one("#models-empty", Static)
        keys = self.query_one("#models-keys", Static)
        row = self.query_one("#models-row")
        add = self.query_one("#add-field")
        previous = lst.get_option_at_index(lst.highlighted).value if lst.highlighted is not None and lst.option_count \
            else None
        wanted = keep or previous
        self._rebuilding = True
        try:
            lst.clear_options()
            lst.add_options([Selection(self._label(m), m, m in self.checked) for m in self.pool])
        finally:
            self._rebuilding = False
        if self.pool:
            lst.highlighted = self.pool.index(wanted) if wanted in self.pool else 0
        lst.display = bool(self.pool)
        empty.display = not self.pool
        empty.update(Text("No models yet. Press Detect models, or type a model name above.", style=C.DIM))
        n = len(self.checked)
        head.update(Text(f"{n} shown in your model picker" if n else "tick the ones to show in your model picker",
                         style=C.MUTED))
        row.display = keys.display = add.display = bool(self.pool)

    def _add_to_pool(self, model: str, *, keep: bool = True) -> None:
        if model not in self.pool:
            self.pool.append(model)
        if keep:
            self.checked.add(model)

    @on(SelectionList.SelectedChanged, "#f-models")
    def _toggled(self, event: SelectionList.SelectedChanged) -> None:
        event.stop()
        selected = set(event.selection_list.selected)
        if self._rebuilding or selected == self.checked:
            return
        self.checked = selected
        self._dirty = True
        if not self.default and self.checked:
            first = next(m for m in self.pool if m in self.checked)
            self._set_default(first)
        else:
            self._refresh_models()

    @on(ModelList.MakeDefault)
    def _make_default(self, event: ModelList.MakeDefault) -> None:
        event.stop()
        self.checked.add(event.value)
        self._set_default(event.value)

    def _set_default(self, model: str) -> None:
        self.default = model
        self._dirty = True
        self.query_one("#f-default", Input).value = model
        self._refresh_models(keep=model)
        self._refresh_effort()
        self._set_status("ok", f"{model} is the default for {self._pname() or 'this provider'}.")

    def _pname(self) -> str:
        return self.query_one("#f-name", Input).value.strip()


    @on(Input.Changed)
    def _changed(self, event: Input.Changed) -> None:
        self._dirty = True
        if event.input.id == "f-url":
            self._refresh_url_note()
            self._refresh_key_note()
            self._refresh_effort()
        elif event.input.id == "f-key":
            self._refresh_key_note()
        elif event.input.id == "f-name":
            self._refresh_effort()
        elif event.input.id == "f-default":
            self.default = event.value.strip()
            self._refresh_effort()
            if self.pool:
                self._refresh_models()

    @on(Input.Blurred, "#f-url")
    def _tidy_url(self) -> None:
        url = self.query_one("#f-url", Input)
        shown = self._url()
        if shown and shown != url.value.strip():
            url.value = shown

    @on(Input.Submitted, "#f-url")
    def _url_submitted(self) -> None:
        self._tidy_url()
        self.action_detect()

    @on(Input.Blurred, "#f-default")
    def _default_left(self) -> None:
        model = self.query_one("#f-default", Input).value.strip()
        if model and model not in self.pool:
            self._add_to_pool(model)
            self.default = model
            self._refresh_models(keep=model)
        self._refresh_effort()

    @on(Input.Submitted, "#f-name, #f-key")
    def _next_field(self, event: Input.Submitted) -> None:
        event.stop()
        self.focus_next()

    @on(Input.Submitted, "#f-default")
    def _default_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        model = event.value.strip()
        if model:
            self._add_to_pool(model)
            self._set_default(model)
        self.focus_next()

    @on(Input.Submitted, "#f-add")
    def _add_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        model = event.value.strip()
        if not model:
            self.action_save(False)
            return
        self._add_to_pool(model)
        event.input.value = ""
        if not self.default:
            self._set_default(model)
        else:
            self._refresh_models(keep=model)
            self._set_status("ok", f"Added {model}.")

    @on(Input.Submitted, "#f-context")
    def _context_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.action_save(False)

    @on(RadioSet.Changed)
    def _radio(self, event: RadioSet.Changed) -> None:
        event.stop()
        self._dirty = True
        if event.radio_set.id == "f-keymode":
            self._refresh_key_row()
        else:
            self._refresh_url_note()
            self._refresh_key_note()
            self._refresh_effort()


    def _collect(self, *, probe: bool = False) -> dict:
        name = self._pname()
        if not probe and not self.existing:
            if not PROVIDER_NAME_RE.match(name):
                raise ConfigError("Name: use letters, digits, '.', '_' or '-' (it is used as name/model)")
            if name in self.service.providers:
                raise ConfigError(f"A provider called '{name}' already exists. Pick another name, "
                                  "or edit that one from the providers list.")
        url = self._url()
        if not url:
            raise ConfigError("Enter the server address first, e.g. localhost:11434")
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ConfigError(f"'{url}' is not a valid http(s) address")
        fields: dict = {"type": self._type(), "base_url": url}
        mode = self._mode()
        key = self.query_one("#f-key", Input).value.strip()
        if mode == KEY_PASTE:
            key = clean_api_key(key)
        if mode == KEY_NONE:
            fields.update(api_key_env="", api_key="")
        elif mode == KEY_ENV:
            if not _ENV_NAME.match(key):
                raise ConfigError("Enter the name of the environment variable that holds the key "
                                  "(e.g. TOGETHER_API_KEY), or choose 'Paste key'")
            fields.update(api_key_env=key, api_key="")
        else:
            if key:
                fields.update(api_key=key, api_key_env="")
            elif not (self.existing and self.existing.api_key):
                raise ConfigError("Paste your API key, or choose 'None' / 'Env variable'")
        default = self.query_one("#f-default", Input).value.strip()
        fields["default_model"] = default
        fields["models"] = [m for m in self.pool if m in self.checked and m != default]
        raw_effort = (self.p_effort or "").strip()
        if not raw_effort:
            fields["reasoning_effort"] = ""
        else:
            effort = normalize_effort(raw_effort) or AUTO
            if effort == AUTO:
                fields["reasoning_effort"] = AUTO
            else:
                support = self._effort_support(default)
                fields["reasoning_effort"] = resolve_effort(effort, support) or effort
        context = self.query_one("#f-context", Input).value.strip()
        if context:
            if not context.isdigit() or int(context) <= 0:
                raise ConfigError("Context must be a positive number of tokens, e.g. 32000")
            fields["context_window"] = int(context)
        return fields

    def _draft(self, fields: dict) -> ProviderConfig:
        base = copy.deepcopy(self.existing) if self.existing else ProviderConfig(
            name="draft", type=fields["type"], base_url=fields["base_url"])
        for k, v in fields.items():
            setattr(base, k, v)
        base.__post_init__()
        base.validate()
        return base


    def action_detect(self, auto: bool = False) -> None:
        try:
            draft = self._draft(self._collect(probe=True))
        except ConfigError as e:
            self._set_status("error", str(e))
            return
        self._set_status("info", f"Asking {urlparse(draft.base_url).netloc} for its models…")
        self._auto_detect = auto
        self._detect_worker(draft)

    @work(thread=True, exclusive=True, group="probe", exit_on_error=False)
    def _detect_worker(self, draft: ProviderConfig) -> None:
        try:
            models, error = discover_models(draft), ""
        except (ProviderError, ConfigError) as e:
            models, error = [], str(e)
        except Exception as e:
            models, error = [], repr(e)
        self._deliver(self._detected, models, error)

    def _deliver(self, fn, *args) -> None:
        try:
            self.app.call_from_thread(fn, *args)
        except Exception:
            pass

    def _detected(self, models: list[str], error: str) -> None:
        if error:
            if self._auto_detect:
                self._set_status("warn", f"No server answered at {urlparse(self._url()).netloc}. If it runs "
                                         "somewhere else, change the address above and press Enter.")
            else:
                self._set_status("error", f"{error} You can still add models by name.")
            return
        if not models:
            self._set_status("warn", "Connected, but the server lists no models. Add one by name below.")
            return
        for m in models:
            if m not in self.pool:
                self.pool.append(m)
        self._refresh_models()
        self._set_status("ok", f"Found {len(models)} model{'s' if len(models) != 1 else ''}. "
                               "Press Space to keep the ones you want, Enter to make one the default.")
        if len(models) and not self.pool_checked_any():
            self.query_one(ModelList).focus()

    def pool_checked_any(self) -> bool:
        return bool(self.checked) or bool(self.default)

    def action_test(self) -> None:
        try:
            draft = self._draft(self._collect(probe=True))
        except ConfigError as e:
            self._set_status("error", str(e))
            return
        model = self.query_one("#f-default", Input).value.strip() or next(
            (m for m in self.pool if m in self.checked), "")
        if not model:
            self._set_status("warn", "Pick or type a model first; the test sends one tiny request to it.")
            return
        self._set_status("info", f"Sending a tiny request to {model}…")
        self._test_worker(draft, model)

    @work(thread=True, exclusive=True, group="probe", exit_on_error=False)
    def _test_worker(self, draft: ProviderConfig, model: str) -> None:
        result = check_connection(draft, model)
        self._deliver(self._tested, model, result.ok, result.seconds, result.message)

    def _tested(self, model: str, ok: bool, seconds: float, message: str) -> None:
        if ok:
            self._set_status("ok", f"{model} {message} in {seconds:.1f}s. This provider works.")
        else:
            self._set_status("error", message)


    def action_save(self, use: bool = False) -> None:
        try:
            fields = self._collect()
            default = fields.get("default_model") or None
            if use and not default:
                raise ConfigError("Pick or type a default model first, then you can switch to it.")
            name = self.existing.name if self.existing else self._pname()
            pc = self.service.save(name, fields)
        except (ConfigError, OSError) as e:
            self._set_status("error", str(e))
            return
        self.dismiss(FormResult(name=name, model=pc.default_model, use=use))

    def action_cancel(self) -> None:
        if not self._dirty:
            self.dismiss(None)
            return

        def discard(yes: bool | None) -> None:
            if yes:
                self.dismiss(None)

        self.app.push_screen(
            ConfirmScreen("Discard your changes?", "Nothing has been saved yet.", confirm="Discard", danger=True),
            callback=discard,
        )

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        {"save": lambda: self.action_save(False), "save-use": lambda: self.action_save(True),
         "detect": self.action_detect, "test": self.action_test}.get(event.button.id, self.action_cancel)()


class ProvidersScreen(ModalScreen["tuple[str, str] | None"]):

    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("a", "add", "Add", show=False),
        Binding("e", "edit", "Edit", show=False),
        Binding("d", "remove", "Remove", show=False),
        Binding("u", "use", "Use", show=False),
        Binding("t", "test", "Test", show=False),
    ]

    def __init__(self, service: ProviderService, current: str, *, start_add: bool = False):
        super().__init__()
        self.service = service
        self.current = current
        self.start_add = start_add
        self.reload = False

    @property
    def active(self) -> str:
        return self.current.split("/", 1)[0]

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield DialogHeader("Providers", glyph="◆", close="screen.close", id="prov-head")
            with Vertical(classes="dialog-body"):
                yield Static("", id="prov-columns")
                yield HoverList(id="prov-list")
                yield Static("", id="prov-detail")
            with DialogFooter():
                yield StatusLine(id="prov-status")
                with Horizontal(classes="buttons many"):
                    yield Button(key_label("Remove", "d"), id="remove")
                    yield Button(key_label("Test", "t"), id="test")
                    yield Button(key_label("Edit", "e"), id="edit")
                    yield Button(key_label("Add provider", "a"), id="add")
                    yield Button(key_label("Use", "u"), id="use", variant="primary")
                yield HintBar([("↑↓", "choose"), ("enter", "edit", "screen.edit"), ("esc", "close", "screen.close")],
                              classes="dialog-hints")

    def on_mount(self) -> None:
        self._populate(select=self.active)
        self.query_one("#prov-list", OptionList).focus()
        self.call_after_refresh(self._populate)
        if self.start_add:
            self.call_after_refresh(self.action_add)

    def on_resize(self, event: events.Resize) -> None:
        self._populate()

    def on_click(self, event: events.Click) -> None:
        if clicked_outside(self, event):
            self.action_close()

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.query_one("#prov-list", OptionList).focus()
        {"remove": self.action_remove, "test": self.action_test, "edit": self.action_edit,
         "add": self.action_add, "use": self.action_use}[event.button.id]()


    @staticmethod
    def _pad(text: str, width: int) -> str:
        shown = clip(text, width)
        return shown + " " * max(0, width - cell_len(shown))

    def _auth_display(self, auth: str, width: int | None = None) -> tuple[str, str]:
        if auth == "stored key":
            return "key stored", C.SUCCESS
        for suffix, tail, style in ((" missing", " not set", C.WARNING), (" set", " is set", C.SUCCESS)):
            if auth.endswith(suffix):
                name = auth.removesuffix(suffix)
                if width is not None:
                    name = clip(name, max(1, width - len(tail)))
                return name + tail, style
        return "no key needed", C.DIM

    def _row_width(self) -> int:
        options = self.query_one("#prov-list", OptionList)
        width = options.size.width or max(40, round((self.app.size.width or 100) * 0.9) - 9)
        return max(30, width - 7)

    def _column_widths(self, providers: dict) -> tuple[int, int, int]:
        names = list(providers)
        avail = self._row_width()
        w_name = max(6, min(18, max((cell_len(n) for n in names), default=8) + 2))
        w_auth = max(8, min(24, max((cell_len(self._auth_display(pc.auth_status())[0]) for pc in providers.values()),
                                    default=8) + 2))
        fixed = w_name + w_auth
        if avail - fixed < 10:
            shrink = min(fixed - 14, fixed - (avail - 10))
            take_name = min(w_name - 6, shrink)
            w_name -= take_name
            w_auth -= shrink - take_name
            fixed = w_name + w_auth
        w_model = max(6, avail - fixed)
        return w_name, w_model, w_auth

    def _populate(self, select: str | None = None) -> None:
        options = self.query_one("#prov-list", OptionList)
        keep = select or self._selected_name()
        options.clear_options()
        providers = self.service.providers
        names = list(providers)
        w_name, w_model, w_auth = self._column_widths(providers)
        columns = Text(no_wrap=True, overflow="ellipsis")
        columns.append("  " + self._pad("PROVIDER", w_name) + self._pad("DEFAULT MODEL", w_model)
                       + self._pad("API KEY", w_auth), style=f"bold {C.DIM}")
        self.query_one("#prov-columns", Static).update(columns)
        for name in names:
            pc = providers[name]
            auth, auth_style = self._auth_display(pc.auth_status(), width=w_auth - 2)
            label = Text(no_wrap=True, overflow="ellipsis")
            label.append("● " if name == self.active else "  ", style=C.ACCENT)
            label.append(self._pad(name, w_name), style=f"bold {C.TEXT}")
            model = pc.default_model or "no default model"
            if pc.models:
                model = f"{model}  +{len(pc.models)}"
            label.append(self._pad(model, w_model), style=C.SECONDARY if pc.default_model else C.WARNING)
            label.append(self._pad(auth, w_auth), style=auth_style)
            options.add_option(Option(label, id=name))
        if keep in names:
            options.highlighted = names.index(keep)
        elif names:
            options.highlighted = 0
        sub = Text.assemble((f"{len(names)} connected", C.MUTED), ("    ● in use  ", C.ACCENT), (self.current, C.SECONDARY))
        self.query_one("#prov-head", DialogHeader).set_title(subtitle=sub)
        self._detail(self._selected_name())

    def _detail(self, name: str | None) -> None:
        pc = self.service.providers.get(name) if name else None
        text = Text()
        if pc is not None:
            text.append(pc.base_url, style=C.ACCENT)
            text.append("   ·   ", style=C.DIM)
            text.append({"anthropic": "Anthropic API", "gemini": "Google Gemini API"}.get(pc.type, "OpenAI-compatible API"), style=C.DIM)
            text.append("   ·   ", style=C.DIM)
            text.append(self.service.origin(name), style=C.DIM)
            if pc.reasoning_effort:
                text.append("   ·   ", style=C.DIM)
                text.append(f"reasoning effort {pc.reasoning_effort}", style=C.DIM)
            if pc.models:
                shown = ", ".join(pc.models[:4]) + (f" and {len(pc.models) - 4} more" if len(pc.models) > 4 else "")
                text.append("\nsaved models: ", style=C.DIM)
                text.append(shown, style=C.MUTED)
            if pc.model_efforts:
                shown = ", ".join(f"{m}={level}" for m, level in list(pc.model_efforts.items())[:4])
                if len(pc.model_efforts) > 4:
                    shown += f" and {len(pc.model_efforts) - 4} more"
                text.append("\nmodel effort: ", style=C.DIM)
                text.append(shown, style=C.MUTED)
        self.query_one("#prov-detail", Static).update(text)

    @on(OptionList.OptionHighlighted, "#prov-list")
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        self._detail(event.option.id)

    def _selected_name(self) -> str | None:
        options = self.query_one("#prov-list", OptionList)
        if options.highlighted is None or not options.option_count:
            return None
        return options.get_option_at_index(options.highlighted).id

    def _status(self, kind: str, message: str) -> None:
        self.query_one("#prov-status", StatusLine).show(kind, message)


    @on(OptionList.OptionSelected, "#prov-list")
    def _enter(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.action_edit()

    def _after_form(self, result: FormResult | None) -> None:
        if result is None:
            return
        if result.use and result.model:
            self.dismiss(("use", f"{result.name}/{result.model}"))
            return
        if result.name == self.active:
            self.reload = True
        self._populate(select=result.name)
        self._status("ok", f"Saved {result.name}." + ("" if result.model else
                     " It has no default model yet: press e and add one."))

    def action_add(self) -> None:
        def chosen(preset: Preset | None) -> None:
            if preset is not None:
                self.app.push_screen(ProviderFormScreen(self.service, preset=preset), callback=self._after_form)

        self.app.push_screen(PresetPickerScreen(), callback=chosen)

    def action_edit(self) -> None:
        name = self._selected_name()
        if name:
            self.app.push_screen(ProviderFormScreen(self.service, existing=self.service.providers[name]),
                                 callback=self._after_form)

    def action_remove(self) -> None:
        name = self._selected_name()
        if not name:
            return
        if name == self.active:
            self._status("warn", f"{name} is in use. Switch to another model first, then remove it.")
            return
        if not self.service.can_remove(name):
            origin = self.service.origin(name)
            self._status("warn", f"{name} is " + (
                "built in: edit it to change its URL, there is nothing to remove." if origin == "built-in"
                else "defined in config.toml: remove it there."))
            return
        reset = name in self.service.builtin_names()
        question = f"Reset {name} to its defaults?" if reset else f"Remove {name}?"
        detail = ("Your URL, key and model changes for it are forgotten." if reset
                  else "Its URL, stored key and model list are deleted from providers.toml.")

        def confirmed(yes: bool | None) -> None:
            if yes:
                try:
                    self.service.remove(name)
                except (ConfigError, OSError) as e:
                    self._status("error", str(e))
                    return
                self._populate()
                self._status("ok", f"{'Reset' if reset else 'Removed'} {name}.")

        self.app.push_screen(ConfirmScreen(question, detail, confirm="Reset" if reset else "Remove",
                                           danger=not reset), callback=confirmed)

    def action_use(self) -> None:
        name = self._selected_name()
        if not name:
            return
        pc = self.service.providers[name]
        if not pc.default_model:
            self._status("warn", f"{name} has no default model yet: press e and add one.")
            return
        self.dismiss(("use", f"{name}/{pc.default_model}"))

    def action_test(self) -> None:
        name = self._selected_name()
        if not name:
            return
        pc = self.service.providers[name]
        if not pc.default_model:
            self._status("warn", f"{name} has no default model to test with: press e and add one.")
            return
        self._status("info", f"Testing {name}/{pc.default_model}…")
        self._test_worker(name, pc)

    @work(thread=True, exclusive=True, group="probe", exit_on_error=False)
    def _test_worker(self, name: str, pc: ProviderConfig) -> None:
        result = check_connection(pc, pc.default_model or "_")
        text = (f"{name}/{pc.default_model} {result.message} in {result.seconds:.1f}s." if result.ok
                else f"{name}: {result.message}")
        try:
            self.app.call_from_thread(self._status, "ok" if result.ok else "error", text)
        except Exception:
            pass

    def action_close(self) -> None:
        self.dismiss((("reload", self.current) if self.reload else None))
