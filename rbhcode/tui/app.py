
from __future__ import annotations

import asyncio
import inspect
import math
import os
import subprocess
import threading
import time
from collections import deque
from functools import partial
from typing import Any, Callable, Iterable

from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.highlight import HighlightTheme
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Markdown, Static

from rbhcode.agent import Agent
from rbhcode.attachments import Attachment, has_note, history_attachments, visible_prompt
from rbhcode.commands import EXIT, PROMPTS, CommandHandler, skill_commands
from rbhcode.config import MODE_CYCLE, PERMISSION_MODES, data_dir
from rbhcode.models.base import Message
from rbhcode.palette import MODE_STYLES, PROMPT, SEP, SPINNER, C, stream_label
from rbhcode.reasoning import effort_display
from rbhcode.permissions import ApprovalRequest, Decision
from rbhcode.tools.base import Question
from rbhcode.updater import Outcome, start_background
from rbhcode.session import (
    SessionStore, attach_notices, count_all_sessions, foreign_chat_note, list_all_sessions, split_key, stamp_turn,
)
from rbhcode.tui import clipboard as system_clipboard
from rbhcode.tui.context_menu import ContextMenu, MenuItem
from rbhcode.tui.imageview import open_viewer
from rbhcode.tui.mascot import mood_for
from rbhcode.tui.command_palette import AgentPalette, Entry, EntryProvider
from rbhcode.tui.bridge import THINKING, TUIBridge
from rbhcode.tui.complete import Completer
from rbhcode.provider_service import ProviderService
from rbhcode.tui.provider_screens import ProvidersScreen
from rbhcode.tui.screens import (
    COMPACT_CONTEXT,
    ContextWindowScreen,
    EffortPickerScreen,
    format_window,
    ADD_PROVIDER,
    ApprovalScreen,
    QuestionScreen,
    AttachmentPreviewScreen,
    ImageUploadScreen,
    ConfirmScreen,
    HelpScreen,
    ModelPickerScreen,
    RenameChatScreen,
    ThemePickerScreen,
)
from rbhcode.tui.theme import DEFAULT_THEME, THEME_NAMES, THEMES, resolve_theme
from rbhcode.tui.widgets import (
    GROUP_PREFIX,
    PendingLine,
    THINK_IDLE_GAP,
    ThinkingBlock,
    ActionStatic,
    dot_wave,
    AssistantMessage,
    AttachmentTray,
    ChatList,
    ChatsPanel,
    CommandOutput,
    CompletionMenu,
    Mascot,
    Notice,
    TaskTime,
    PromptHistory,
    PromptInput,
    Sidebar,
    Composer,
    StatusBar,
    ToolCard,
    UserMessage,
    ChatLog,
    Welcome,
    human_duration,
    short_path,
    tool_label,
)

for _token, _style in list(HighlightTheme.STYLES.items()):
    HighlightTheme.STYLES[_token] = _style.replace(" underline", "")

CHATS_WIDTH = 38
IDLE_GAP = THINK_IDLE_GAP
STREAM_TICK = 1 / 30
PACE_FRACTION = 0.25
PACE_MIN_CHARS = 2
ACTIVITY_LABELS = {
    "waiting": "",
    "reasoning": "Thinking",
    "responding": "Writing",
    "preparing": "Preparing",
    "tool": "Running",
    "approval": "Waiting for approval",
    "cancelling": "Interrupting…",
    "command": "Working",
}


MODE_SHORT = {
    "plan": "Read-only, proposes a plan",
    "ask": "Asks before edits and commands",
    "edit": "Edits freely, asks before commands (default)",
    "auto": "Runs everything, never asks",
}


MASCOT_MIN_HOLD = 0.9
MASCOT_URGENT = frozenset({"waiting", "error", "happy"})

class AgentCommands(EntryProvider):

    def entries(self) -> list[Entry]:
        app: RBHCodeApp = self.app  # type: ignore[assignment]
        current = app.agent.permissions.mode
        entries: list[Entry] = [
            ("model", "Switch model", app.action_pick_model, "Choose a provider and model"),
            ("model", "Add provider…", app.action_add_provider, "Ollama, LM Studio, vLLM, a hosted API or a URL"),
            ("model", "Manage providers…", app.action_providers, "URLs, API keys and models (F4)"),
            ("model", "Reasoning effort…", app.action_change_effort,
             "How hard the current model thinks (auto, low, medium, high, …)"),
            ("model", "MCP servers", partial(app.dispatch, "/mcp"), "Status of the connected MCP servers"),
        ]
        if app.agent.registry.get("web_search") is not None:
            entries.append(("model", "Search the web", partial(app.prefill, "/web "),
                            "Research a question online, with sources"))
        entries += [
            ("chat", "Upload image…", app.action_upload_image, "Pick an image to send with your message"),
            ("chat", "New chat", app.action_new_chat, "The current chat stays saved (Ctrl+N)"),
            ("chat", "Chats panel", app.action_toggle_chats, "Saved conversations (F2)"),
            ("chat", "Clear all chats…", app.action_clear_chats, "Delete every saved chat from every project"),
            ("view", "Change theme", app.search_themes, "Pick a color theme"),
            ("view", "Details panel", app.action_toggle_sidebar, "Session, tasks and context usage (Ctrl+B / F3)"),
            ("view", "Hide mascot" if app.show_mascot else "Show mascot", app.action_toggle_mascot,
             "Bit in the details panel (Alt+M)"),
            ("view", "Tool output", app.action_toggle_tools, "Expand or collapse every tool call (Ctrl+T)"),
        ]
        for m in PERMISSION_MODES:
            help_text = MODE_SHORT.get(m, "") + ("  ·  current" if m == current else "")
            entries.append(("mode", f"Mode: {m}", partial(app.set_mode, m), help_text))
        for label, cmd, help_text in [
            ("Compact conversation", "/compact", "Summarize to free up context"),
            ("Undo last changes", "/undo", "Revert files changed in the last turn"),
            ("Show changes", "/diff", "Files changed: uncommitted changes, or this session's edits"),
            ("Review my changes", "/review", "Check only your uncommitted changes for bugs (needs Git)"),
            ("Fix vulnerabilities", "/secure", "Just /secure: check the whole project and fix issues"),
            ("Security report only", "/secure --report", "Same check, report only: no edits, no commands"),
            ("Commit changes", "/commit", "Ask the agent to commit"),
            ("Run tests", "/test", "Run the test suite and fix failures"),
            ("Generate AGENTS.md", "/init", "Document this project for agents"),
        ]:
            entries.append(("run", label, partial(app.dispatch, cmd), help_text))
        entries.append(("app", "Help", app.action_help, "Keyboard shortcuts and commands (F1)"))
        entries.append(("app", "Quit", app.action_quit, "Exit RBH Code"))
        return entries


class RBHCodeApp(App[None]):
    CSS_PATH = "app.tcss"
    TITLE = "RBH Code"
    COMMANDS = {AgentCommands}
    ENABLE_COMMAND_PALETTE = True
    VERTICAL_BREAKPOINTS = [(0, "-tiny"), (26, "-short"), (32, "-medium"), (38, "-roomy"), (48, "-tall")]

    BINDINGS = [
        Binding("ctrl+c", "ctrl_c", "Interrupt/Quit", show=False, priority=True),
        Binding("ctrl+shift+c", "copy_selection", "Copy", show=False, priority=True),
        Binding("escape", "interrupt", "Interrupt", show=False),
        Binding("ctrl+q", "quit", "Quit", show=False, priority=True),
        Binding("ctrl+d", "quit_if_empty", "Quit", show=False),
        Binding("ctrl+o", "pick_model", "Model", show=False),
        Binding("shift+tab", "cycle_mode", "Mode", show=False, priority=True),
        Binding("f2", "toggle_chats", "Chats", show=False, priority=True),
        Binding("alt+i", "upload_image", "Upload image", show=False, priority=True),
        Binding("f4", "providers", "Providers", show=False, priority=True),
        Binding("ctrl+n", "new_chat", "New chat", show=False, priority=True),
        Binding("ctrl+b", "toggle_sidebar", "Sidebar", show=False),
        Binding("f3", "toggle_sidebar", "Sidebar", show=False, priority=True),
        Binding("alt+m", "toggle_mascot", "Mascot", show=False, priority=True),
        Binding("ctrl+t", "toggle_tools", "Tool output", show=False),
        Binding("f1", "help", "Help", show=False),
        Binding("pageup", "scroll_chat(-1)", show=False),
        Binding("pagedown", "scroll_chat(1)", show=False),
    ]

    def __init__(
        self,
        agent: Agent,
        session: SessionStore,
        *,
        initial_prompt: str | None = None,
        resumed: bool = False,
        theme: str | None = None,
        on_theme_change: Callable[[str], None] | None = None,
        mascot: bool = True,
        on_mascot_change: Callable[[bool], None] | None = None,
        initial_attachments: list[Attachment] | None = None,
    ):
        super().__init__()
        self.agent = agent
        self.session = session
        self.bridge = TUIBridge(self)
        agent.ui = self.bridge
        agent.permissions.approver = self.bridge.approve
        agent.mentions_enabled = False
        self.commands = CommandHandler(agent, self.bridge, session)
        self.initial_prompt = initial_prompt
        given = list(initial_attachments or [])
        self.initial_attachments = [a for a in given if a.is_image]
        self._skipped_attachments = len(given) - len(self.initial_attachments)
        self.resumed = resumed
        self.on_theme_change = on_theme_change
        self.show_mascot = mascot
        self.on_mascot_change = on_mascot_change
        self.busy = False
        self.activity = "idle"
        self.activity_detail = ""
        self.queue: deque[tuple[str, list[Attachment]]] = deque()
        self.current_message: AssistantMessage | None = None
        self.current_card: ToolCard | None = None
        self.current_think: ThinkingBlock | None = None
        self.pending: PendingLine | None = None
        self._mounting_pending = False
        self._clock = time.monotonic()
        self._phase_since = self._clock
        self.streaming = False
        self.model_cache: dict[str, list[str]] = {}
        self.provider_service = ProviderService(agent.config)
        self.expand_tools = False
        self.ui_thread_id = threading.get_ident()
        self.branch: str | None = None
        self._text_lock = asyncio.Lock()
        self._job_started = 0.0
        self._task_ran = False
        self._task_stopped = False
        self._frame = 0
        self._mood_until = 0.0
        self._mood_reaction = ""
        self._shown_mood = ""
        self._shown_mood_at = 0.0
        self._last_ctrl_c = 0.0
        self._last_auto_copy = ""
        self._sidebar_pinned: bool | None = None
        self._chat_infos: dict[str, Any] = {}
        for t in THEMES:
            self.register_theme(t)
        self._initial_theme = resolve_theme(theme)
        self.completer = Completer(self.known_models, self._skill_completions)
        self.prompt_history = PromptHistory(data_dir() / "prompt_history.jsonl")

    def _skill_completions(self) -> list:
        if not self.agent.config.skills:
            return []
        return skill_commands(self.agent.config.workspace)


    def copy_to_clipboard(self, text: str) -> None:
        super().copy_to_clipboard(text)
        system_clipboard.copy(text)

    def _copy_with_notice(self, text: str) -> None:
        if text:
            self.copy_to_clipboard(text)
            self.notify("Copied to clipboard", timeout=1.5)

    def _selection(self) -> str:
        if isinstance(self.focused, PromptInput) and self.focused.selected_text:
            return self.focused.selected_text
        try:
            return self.screen.get_selected_text() or ""
        except Exception:
            return ""

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if not self.agent.config.auto_copy or event.button != 1 or isinstance(self.screen, ModalScreen):
            return

        def check() -> None:
            text = self._selection()
            if text and text != self._last_auto_copy:
                self._copy_with_notice(text)
            self._last_auto_copy = text

        self.call_after_refresh(check)

    def on_click(self, event: events.Click) -> None:
        if event.button != 1 or isinstance(self.screen, ModalScreen):
            return
        try:
            widget = self.screen.get_widget_at(event.screen_x, event.screen_y)[0]
        except Exception:
            return
        own = (ChatsPanel, Sidebar, ToolCard, ThinkingBlock, ActionStatic, CompletionMenu, PromptInput)
        if any(isinstance(w, own) for w in widget.ancestors_with_self):
            return

        def focus_prompt() -> None:
            if not self._selection() and self.focused is not self.prompt:
                self.prompt.focus()

        self.call_after_refresh(focus_prompt)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 3 and not isinstance(self.screen, ModalScreen):
            event.stop()
            self.open_context_menu(event.screen_x, event.screen_y)
            # Textual starts a selection on any mouse button but the release goes to the menu, so the selection never ends.
            base = self.screen_stack[0]
            base._selecting = False
            base._mouse_down_offset = None

    @staticmethod
    def _widget_text(widget: Any) -> str:
        if isinstance(widget, AssistantMessage):
            return widget.query_one(Markdown).source or ""
        if isinstance(widget, ToolCard):
            return "\n".join(p for p in (f"{tool_label(widget.tool_name)} {widget.summary}".strip(),
                                          widget.output or "") if p)
        if isinstance(widget, ThinkingBlock):
            return widget.text.strip()
        try:
            return str(widget.render())
        except Exception:
            return ""

    def open_context_menu(self, x: int, y: int) -> None:
        widget = self.screen.get_widget_at(x, y)[0]
        selected = self._selection()
        prompt = self.prompt
        items: list[MenuItem]
        if widget is prompt:
            has_sel = bool(prompt.selected_text)
            items = [
                ("Cut", prompt.action_cut if has_sel else None, "ctrl+x"),
                ("Copy", (lambda: self._copy_with_notice(prompt.selected_text)) if has_sel else None, "ctrl+c"),
                ("Paste", prompt.action_paste, "ctrl+v"),
                ("Select all", prompt.select_all, "ctrl+a"),
            ]
        else:
            target = next((w for w in widget.ancestors_with_self
                           if isinstance(w, (UserMessage, AssistantMessage, ToolCard, ThinkingBlock, Notice,
                                             CommandOutput))), None)
            message = self._widget_text(target) if target is not None else ""
            items = [
                ("Copy", (lambda: self._copy_with_notice(selected)) if selected else None, "ctrl+c"),
                ("Copy message", (lambda: self._copy_with_notice(message)) if message else None, ""),
                ("Paste into prompt", lambda: (self.prompt.focus(), self.prompt.action_paste()), "ctrl+v"),
            ]
        self.push_screen(ContextMenu(items, x, y), callback=lambda _: self.prompt.focus())


    def action_command_palette(self) -> None:
        if not AgentPalette.is_open(self):
            self.push_screen(AgentPalette(id="--command-palette"))

    def search_themes(self) -> None:
        themes = sorted(((name, t.dark) for name, t in self.available_themes.items() if name in THEME_NAMES),
                        key=lambda t: (t[0] != DEFAULT_THEME, t[0]))
        self.push_screen(ThemePickerScreen(self.theme, themes, self.preview_theme), self._theme_chosen)

    def preview_theme(self, name: str) -> None:
        self._previewing_theme = True
        try:
            self.theme = name
        except Exception:
            pass
        finally:
            self._previewing_theme = False

    def _theme_chosen(self, name: str | None) -> None:
        if name is None:
            return
        self.preview_theme(name)
        if name != self._initial_theme:
            self._initial_theme = name
            if self.on_theme_change:
                self.on_theme_change(name)


    def compose(self) -> ComposeResult:
        menu = CompletionMenu()
        with Horizontal(id="body"):
            yield ChatsPanel(id="chats", classes="hidden")
            with Vertical(id="main"):
                yield Welcome()
                yield ChatLog(id="chat")
                yield menu
                with Composer(id="composer"):
                    yield AttachmentTray(id="attachments")
                    with Horizontal(id="prompt-row"):
                        yield Static(PROMPT, classes="prompt-glyph")
                        yield PromptInput(self.completer, self.prompt_history, menu)
                yield StatusBar()
            yield Sidebar(id="sidebar")

    @property
    def chat(self) -> ChatLog:
        return self.query_one("#chat", ChatLog)

    @property
    def chats_panel(self) -> ChatsPanel:
        return self.query_one(ChatsPanel)

    @property
    def chats_visible(self) -> bool:
        return not self.chats_panel.has_class("hidden")

    @property
    def prompt(self) -> PromptInput:
        return self.query_one(PromptInput)

    async def on_mount(self) -> None:
        self.ui_thread_id = threading.get_ident()
        try:
            self.theme = self._initial_theme
        except Exception:
            self.theme = DEFAULT_THEME
        self.chat.display = False
        if self.resumed and self.agent.messages:
            await self.render_history(self.agent.messages)
        self.branch = self._git_branch()
        self._apply_responsive_layout()
        self.set_interval(STREAM_TICK, self.drain_text)
        self.set_interval(0.1, self._tick)
        self.refresh_chrome()
        self.refresh_chats()
        self.prompt.focus()
        for att in self.initial_attachments:
            self.prompt.add_attachment(att)
        if self._skipped_attachments:
            self.notify("Only images can be attached in the terminal; the other -a files were skipped.",
                        severity="warning", timeout=6)
        start_background(self.agent.config.auto_update, self._update_ready)
        if self.initial_prompt:
            self.dispatch(self.initial_prompt, attachments=list(self.prompt.attachments))
            self.prompt.clear_attachments()

    def _update_ready(self, outcome: Outcome) -> None:
        self.call_from_thread(self.notify, outcome.message(), timeout=10)

    def _apply_responsive_layout(self, width: int | None = None) -> None:
        if self._sidebar_pinned is None:
            room = 104 + (CHATS_WIDTH if self.chats_visible else 0)
            self.query_one(Sidebar).set_class((width or self.size.width) < room, "hidden")
            self._render_status()

    def on_resize(self, event: events.Resize) -> None:
        if self.is_mounted:
            self._apply_responsive_layout(event.size.width)

    def watch_theme(self, theme: str) -> None:
        if getattr(self, "_previewing_theme", False):
            return
        if self.is_mounted and self.on_theme_change and theme != self._initial_theme:
            self._initial_theme = theme
            self.on_theme_change(theme)

    def _git_branch(self) -> str | None:
        try:
            proc = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=self.agent.config.workspace,
                                  capture_output=True, timeout=5, text=True)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return proc.stdout.strip() if proc.returncode == 0 else None


    def refresh_chrome(self) -> None:
        self._render_status()
        agent = self.agent
        self.query_one(Sidebar).refresh_info(
            model=agent.provider.id,
            mode=agent.permissions.mode,
            folder=short_path(agent.config.workspace),
            used=agent.context_used(),
            estimated=agent.context_estimated(),
            window=agent.context_window(),
            todos=list(agent.ctx.todos),
        )
        composer = self.query_one("#composer")
        composer.set_class(self.busy, "busy")
        for m in PERMISSION_MODES:
            composer.set_class(agent.permissions.mode == m, f"mode-{m}")
        composer.border_title = f" {agent.permissions.mode} "
        self.prompt.set_busy(self.busy)
        self._render_hints(self.query_one(CompletionMenu).visible)

    def react(self, mood: str, seconds: float = 3.0) -> None:
        self._mood_reaction = mood
        self._mood_until = time.monotonic() + seconds
        self._update_mascots()

    def _update_mascots(self) -> None:
        if not self.show_mascot:
            return
        now = time.monotonic()
        mood = (self._mood_reaction if now < self._mood_until
                else mood_for(self.activity, self.busy))
        if mood != self._shown_mood:
            if (mood in MASCOT_URGENT or not self._shown_mood
                    or now - self._shown_mood_at >= MASCOT_MIN_HOLD):
                self._shown_mood, self._shown_mood_at = mood, now
        mood = self._shown_mood
        for m in self.query(Mascot):
            m.show(mood, self._frame)

    def _tick(self) -> None:
        self._clock = time.monotonic()
        self._frame += 1
        self._update_mascots()
        if self.busy:
            if self.streaming:
                self._follow_stream(self.bridge.stats())
            self._render_status()

    def _follow_stream(self, stats) -> None:
        live = ("waiting", "reasoning", "responding", "preparing")
        if stats.tool:
            if self.activity in live:
                label = stream_label(stats.tool, stats.target)
                if self.activity != "preparing" and self.current_message is not None:
                    self.current_message.remove_class("live")
                if self.current_think is not None and not self.bridge.backlog():
                    self._finish_think()
                if (self.activity, self.activity_detail) != ("preparing", label):
                    self.set_activity("preparing", label)
                self._sync_pending(label)
            return
        idle = time.monotonic() - stats.last_at if stats.last_at else 0.0
        if self.activity in ("reasoning", "responding") and idle >= IDLE_GAP:
            self.set_activity("waiting", since=stats.last_at)
        if self.activity == "waiting":
            self._sync_pending("")

    def _sync_pending(self, label: str) -> None:
        if self.pending is not None:
            self.pending.set_label(label)
        elif not self._mounting_pending:
            self._mounting_pending = True
            self.call_later(self._mount_pending, label)

    async def _mount_pending(self, label: str) -> None:
        try:
            if self.busy and self.streaming and self.pending is None and self.activity in ("waiting", "preparing"):
                line = PendingLine()
                line.started = self._phase_since
                line.label = label
                self.pending = line
                await self.chat.mount(line)
                if self.pending is not line:
                    line.remove()
        finally:
            self._mounting_pending = False

    def _render_status(self) -> None:
        left = Text(no_wrap=True, overflow="ellipsis")
        if self.busy:
            label = ACTIVITY_LABELS.get(self.activity, "Working")
            if self.activity == "tool" and self.activity_detail:
                label = f"{label} {self.activity_detail}"
            elif self.activity == "preparing":
                label = self.activity_detail or "Preparing"
            if self.activity in ("preparing", "responding", "reasoning"):
                label += "…"
            color = {"approval": C.WARNING, "cancelling": C.WARNING, "reasoning": C.SECONDARY}.get(
                self.activity, C.ACCENT)
            elapsed = human_duration(max(0.0, self._clock - self._phase_since))
            if self.activity == "waiting":
                left.append_text(dot_wave(self._frame))
                left.append(f"  {elapsed}", style=C.DIM)
            else:
                left.append(f"{SPINNER[self._frame % len(SPINNER)]} ", style=f"bold {color}")
                left.append(label, style=f"bold {C.TEXT}")
                left.append(f"  {elapsed}", style=C.DIM)
            if self.queue:
                left.append(f"  {SEP}  {len(self.queue)} queued", style=C.WARNING)
        else:
            left.append("Ready", style=C.DIM)
        right = Text(no_wrap=True)
        zones: list[tuple[int, int, str]] = []

        def part(text: str, style: str, action: str) -> None:
            if len(right):
                right.append(f"  {SEP}  ", style=C.DIM)
            if action:
                zones.append((len(right), len(right) + len(text), action))
            right.append(text, style=style)

        sidebar = self._sidebar_open()
        if not sidebar:
            mode = self.agent.permissions.mode
            part(mode, f"bold {MODE_STYLES.get(mode, C.TEXT)}", "app.cycle_mode")
        model = self.agent.provider.id
        part(model if len(model) <= 40 else model[:39] + "…", C.MUTED, "app.pick_model")
        effort = effort_display(self.agent.provider.effort_info())
        if effort:
            part(effort, C.SECONDARY, "app.change_effort")
        used, window = self.agent.context_used(), self.agent.context_window()
        if not sidebar and used is not None and window:
            pct = round(100 * used / window)
            part(f"{'~' if self.agent.context_estimated() else ''}{pct}% context", C.ERROR if pct > 80 else C.WARNING if pct >= 50 else C.DIM, "app.change_context")
        self.query_one(StatusBar).set_status(left, right, zones)
        self.query_one("#status-right").tooltip = "Click: mode (change) · model (switch) · effort (change) · context (change window)"

    def _sidebar_open(self) -> bool:
        try:
            return not self.query_one(Sidebar).has_class("hidden")
        except Exception:
            return False

    def _render_hints(self, menu_open: bool = False) -> None:
        if menu_open:
            pairs = [("↑↓", "choose", ("app.menu_move(-1)", "app.menu_move(1)")),
                     ("tab", "complete", "app.menu_complete"), ("esc", "close", "app.menu_close")]
        elif self.busy:
            pairs = [("esc", "interrupt", "app.interrupt"), ("enter", "queue message", "app.send_prompt"),
                     ("alt+i", "image", "app.upload_image"), ("ctrl+p", "menu", "app.command_palette"),
                     ("f2", "chats", "app.toggle_chats")]
        else:
            pairs = [("enter", "send", "app.send_prompt"), ("/", "commands", "app.insert_char('/')"),
                     ("alt+i", "image", "app.upload_image"),
                     ("ctrl+p", "menu", "app.command_palette"), ("f2", "chats", "app.toggle_chats"),
                     ("f1", "help", "app.help")]
        self.query_one(Composer).set_hints(pairs)

    def on_text_area_changed(self) -> None:
        self._render_hints(self.query_one(CompletionMenu).visible)


    async def ordered(self, fn: Callable[..., Any], *args: Any) -> Any:
        await self.drain_text(flush=True)
        result = fn(*args)
        if inspect.isawaitable(result):
            result = await result
        return result

    @staticmethod
    def _pace(backlog: int) -> int:
        return max(PACE_MIN_CHARS, math.ceil(backlog * PACE_FRACTION))

    async def drain_text(self, flush: bool = False) -> None:
        async with self._text_lock:
            backlog = self.bridge.backlog()
            if not backlog:
                return
            for kind, text in self.bridge.take(None if flush else self._pace(backlog)):
                if kind == THINKING:
                    await self._show_thinking(text)
                else:
                    await self._show_text(text)

    def _clear_pending(self) -> None:
        if self.pending is not None:
            line, self.pending = self.pending, None
            try:
                line.remove()
            except Exception:
                pass

    async def _show_thinking(self, text: str) -> None:
        self._clear_pending()
        await self._finish_message()
        self.set_activity("reasoning")
        if self.current_think is None:
            await self._open_think()
        self.current_think.add(text)

    async def _show_text(self, text: str) -> None:
        self._clear_pending()
        self._finish_think()
        if self.current_message is None:
            self.current_message = AssistantMessage()
            await self.chat.mount(self.current_message)
        if self.activity != "responding":
            self.set_activity("responding")
        await self.current_message.write(text)

    async def _open_think(self) -> None:
        self.current_think = ThinkingBlock(expanded=self.expand_tools, started=self._phase_since)
        await self.chat.mount(self.current_think)

    def _finish_think(self) -> None:
        if self.current_think is not None:
            self.current_think.finish()
            self.current_think = None

    async def _finish_message(self) -> None:
        if self.current_message is not None:
            await self.current_message.finish()
            self.current_message = None

    async def reply_from_reasoning(self, text: str) -> None:
        await self._finish_message()
        if self.current_think is not None:
            self.current_think.discard()
            self.current_think = None
        await self._show_text(text)

    async def begin_thinking(self) -> None:
        self.streaming = True
        await self._finish_message()
        self._finish_think()
        self._clear_pending()
        self.set_activity("waiting")
        self.pending = PendingLine()
        await self.chat.mount(self.pending)

    def set_activity(self, activity: str, detail: str = "", since: float | None = None) -> None:
        if self.activity == "cancelling" and self.busy:
            return
        if activity != self.activity:
            now = time.monotonic()
            think = self.current_think
            if activity == "reasoning" and think is not None and think.live:
                self._phase_since = now - think.worked(think.last_at)
            else:
                self._phase_since = since if since is not None else now
            self._clock = now
        self.activity = activity
        self.activity_detail = detail
        self._render_status()

    async def end_stream(self) -> None:
        await self.end_assistant()
        self.streaming = False
        if self.activity in ("waiting", "reasoning", "responding", "preparing"):
            self.set_activity("working")

    async def end_assistant(self) -> None:
        await self.drain_text(flush=True)
        self._clear_pending()
        await self._finish_message()
        self._finish_think()

    async def start_tool(self, name: str, summary: str, args: dict[str, Any], preview: str | None) -> None:
        await self.end_assistant()
        self._clear_pending()
        card = ToolCard(name, summary, args, preview, expanded=self.expand_tools)
        children = self.chat.children
        card.set_class(bool(children) and isinstance(children[-1], ToolCard), "chained")
        self.current_card = card
        await self.chat.mount(card)
        self.set_activity("tool", name)

    def finish_tool(self, output: str, is_error: bool) -> None:
        if self.current_card is not None:
            self.current_card.finish(output, is_error)
            self.current_card = None
        if is_error:
            self.react("error", 2.5)
        self.set_activity("waiting")
        self.refresh_chrome()

    async def deny_tool(self, message: str) -> None:
        if self.current_card is not None:
            self.current_card.finish(message, True, status="denied")
            self.current_card = None
        else:
            await self.chat.mount(Notice("error", message))

    async def add_notice(self, level: str, message: str) -> None:
        if level == "info" and message == "Started a new conversation.":
            return
        await self.end_assistant()
        if level == "error":
            self.react("error", 4.0)
        await self.chat.mount(Notice(level, message))
        if level == "info" and message.startswith(("Switched to", "Permission mode")):
            self.refresh_chrome()

    async def add_output(self, renderable: Any) -> None:
        await self.end_assistant()
        await self.chat.mount(CommandOutput(renderable))

    async def request_approval(self, request: ApprovalRequest) -> tuple[Decision, str | None]:
        if self.current_card is not None:
            self.current_card.set_awaiting()
        self.set_activity("approval", request.tool.name)
        self.bell()
        future: asyncio.Future = asyncio.get_running_loop().create_future()

        def done(result: tuple[Decision, str | None] | None) -> None:
            if not future.done():
                future.set_result(result or (Decision.DENY, None))

        await self.push_screen(ApprovalScreen(request), callback=done)
        result = await future
        if self.current_card is not None and result[0] != Decision.DENY:
            self.current_card.set_running()
            self.set_activity("tool", request.tool.name)
        return result

    async def request_answer(self, question: Question) -> str | None:
        if self.current_card is not None:
            self.current_card.set_awaiting()
        self.set_activity("approval", "ask_user")
        self.bell()
        future: asyncio.Future = asyncio.get_running_loop().create_future()

        def done(result: str | None) -> None:
            if not future.done():
                future.set_result(result)

        await self.push_screen(QuestionScreen(question), callback=done)
        answer = await future
        if self.current_card is not None:
            self.current_card.set_running()
            self.set_activity("tool", "ask_user")
        return answer


    def known_models(self) -> list[str]:
        models = [self.agent.provider.id]
        for name, pc in self.agent.config.providers.items():
            if pc.default_model:
                models.append(f"{name}/{pc.default_model}")
            else:
                models.append(f"{name}/")
        for cached in self.model_cache.values():
            models.extend(cached)
        return list(dict.fromkeys(models))

    def on_prompt_input_submitted(self, message: PromptInput.Submitted) -> None:
        text, atts = message.text, list(message.attachments)
        takes = bool(atts) and (not text.startswith("/") or text[1:].split(" ", 1)[0].lower() in PROMPTS)
        self.dispatch(text, attachments=atts if takes else None)
        if takes:
            self.prompt.clear_attachments()

    def on_prompt_input_attachments_changed(self, message: PromptInput.AttachmentsChanged) -> None:
        self.query_one(AttachmentTray).set_attachments(self.prompt.attachments)

    def on_paste(self, event: events.Paste) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        event.stop()
        event.prevent_default()
        self.prompt.focus()
        self.prompt.post_message(events.Paste(event.text))

    def dispatch(self, text: str, *, echo: bool = True, attachments: list[Attachment] | None = None) -> None:
        text = text.strip()
        atts = list(attachments or [])
        if not text and not atts:
            return
        if self.busy:
            self.queue.append((text, atts))
            self.chat.mount(UserMessage(text, queued=True, attachments=atts))
            self._render_status()
            return
        if text.startswith("/"):
            name, _, args = text[1:].partition(" ")
            name, args = name.lower(), args.strip()
            if name == "help":
                self.action_help()
                return
            if name in ("exit", "quit"):
                self.action_quit()
                return
            if name == "model" and not args:
                self.action_pick_model()
                return
            if name in ("providers", "provider"):
                self.action_providers(add=args.lower() == "add")
                return
            if name == "chats":
                self.action_toggle_chats()
                return
            if name == "clear-chats":
                self.action_clear_chats()
                return
            if name == "new":
                self.chat.remove_children()
                self.prompt.clear_attachments()
                echo = False
            if echo:
                self.chat.mount(UserMessage(text, command=True, attachments=atts))
            self._start_job("command", text, atts)
        else:
            if echo:
                self.chat.mount(UserMessage(text, attachments=atts))
            self._start_job("prompt", text, atts)


    def action_upload_image(self) -> None:
        def done(chosen: list[Attachment] | None) -> None:
            for att in chosen or []:
                self.prompt.add_attachment(att)
            self.prompt.focus()

        self.push_screen(ImageUploadScreen(self.agent.config.workspace), callback=done)

    def action_paste_image(self) -> None:
        self.prompt.focus()
        self.prompt.paste_from_clipboard(images_only=True)

    def action_preview_attachment(self, index: int) -> None:
        items = self.prompt.attachments
        if 0 <= index < len(items) and not isinstance(self.screen, ModalScreen):
            att = items[index]
            if att.is_image and open_viewer(att.path, att.name):
                return
            self.push_screen(AttachmentPreviewScreen(att), callback=lambda _: self.prompt.focus())

    def action_remove_attachment(self, index: int) -> None:
        self.prompt.remove_attachment(index)
        self.prompt.focus()

    def _restore_attachments(self, attachments: list[Attachment]) -> None:
        for att in attachments:
            self.prompt.add_attachment(att)

    def _start_job(self, kind: str, text: str, attachments: list[Attachment] | None = None) -> None:
        self.busy = True
        self.activity = "command" if kind == "command" else "waiting"
        self._phase_since = self._clock = self._job_started = time.monotonic()
        self.chat.resume_follow()
        self.chat.call_after_refresh(self.chat.scroll_end, animate=False)
        self.refresh_chrome()
        self.run_worker(partial(self._job, kind, text, list(attachments or [])), thread=True, group="agent",
                        exit_on_error=False, name=f"agent-{kind}")

    def _job(self, kind: str, text: str, attachments: list[Attachment] | None = None) -> None:
        original = text
        attachments = attachments or []
        try:
            if kind == "command":
                result = self.commands.handle(text)
                if result is EXIT:
                    self.call_from_thread(self.exit)
                    return
                if not isinstance(result, str):
                    if attachments:
                        self.call_from_thread(self._restore_attachments, attachments)
                    return
                text = result
            self.session.ensure_title(original)
            self._task_ran = True
            self.agent.run(text, attachments)
        except Exception as e:
            self.bridge.error(f"{type(e).__name__}: {e}")
        finally:
            attach_notices(self.agent.messages, self.bridge.drain_notices())
            try:
                self.session.save(self.agent.messages, self.agent.provider.id)
            except OSError as e:
                self.bridge.warn(f"Could not save session: {e}")
            try:
                self.call_from_thread(self._job_done)
            except RuntimeError:
                pass

    async def _job_done(self) -> None:
        await self.end_assistant()
        if self.current_card is not None:
            self.current_card.finish("Interrupted", True, status="denied")
            self.current_card = None
        if self.busy and self._task_ran and self._job_started:
            seconds = time.monotonic() - self._job_started
            if stamp_turn(self.agent.messages, seconds, self._task_stopped):
                try:
                    self.session.save(self.agent.messages, self.agent.provider.id)
                except OSError as e:
                    self.bridge.warn(f"Could not save session: {e}")
            await self.chat.mount(TaskTime(round(seconds, 1), stopped=self._task_stopped))
        self._task_ran = self._task_stopped = False
        self.busy = False
        self.activity = "idle"
        if time.monotonic() >= self._mood_until:
            self.react("happy", 3.0)
        self.branch = self._git_branch()
        self.refresh_chrome()
        self.refresh_chats()
        if self.queue:
            text, atts = self.queue.popleft()
            self.dispatch(text, echo=False, attachments=atts)

    async def render_history(self, messages: Iterable[Message],
                             notice: str | None = "Session resumed. Continue where you left off.") -> None:
        messages = list(messages)
        results = {m.tool_call_id: m for m in messages if m.role == "tool"}
        pending: list[tuple[ToolCard, Message | None, bool]] = []
        async def show_notices(m: Message, pos: str) -> None:
            for n in m.notices:
                if n.get("pos", "after") == pos and n.get("message"):
                    await self.chat.mount(Notice(n.get("level", "info"), n["message"]))

        for m in messages:
            if m.role == "user":
                shown = visible_prompt(m.content)
                content = shown if len(shown) <= 1500 else shown[:1500] + " …"
                await self.chat.mount(UserMessage(content, attachments=history_attachments(m.content, m.images)))
                await show_notices(m, "before")
            else:
                await show_notices(m, "before")
            if m.role == "assistant":
                if m.thinking.strip():
                    block = ThinkingBlock(expanded=self.expand_tools, restored=True, seconds=m.thinking_seconds)
                    block.add(m.thinking)
                    await self.chat.mount(block)
                    block.finish()
                if m.content.strip():
                    await self.chat.mount(AssistantMessage(m.content))
                for tc in m.tool_calls:
                    tool = self.agent.registry.get(tc.name)
                    summary = tool.summarize(tc.arguments) if tool else ""
                    card = ToolCard(tc.name, summary, tc.arguments, tc.preview)
                    await self.chat.mount(card)
                    pending.append((card, results.get(tc.id), tc.denied))
            await show_notices(m, "after")
            if m.task_seconds is not None and m.role in ("user", "assistant"):
                await self.chat.mount(TaskTime(m.task_seconds, stopped=m.task_stopped))
        for card, result, denied in pending:
            if result is None:
                card.finish("(no result)", True, status="denied")
            else:
                card.finish(result.content, result.is_error, status="denied" if denied else None)
        if notice:
            await self.chat.mount(Notice("info", notice))


    def action_send_prompt(self) -> None:
        prompt = self.query_one(PromptInput)
        prompt.submit()
        prompt.focus()

    def prefill(self, text: str) -> None:
        prompt = self.query_one(PromptInput)
        prompt.text = text
        prompt.move_cursor(prompt.document.end)
        prompt.focus()

    def action_insert_char(self, char: str) -> None:
        prompt = self.query_one(PromptInput)
        prompt.focus()
        prompt.insert(char)

    def action_menu_move(self, delta: int) -> None:
        self.query_one(CompletionMenu).move(delta)
        self.query_one(PromptInput).focus()

    def action_menu_complete(self) -> None:
        item = self.query_one(CompletionMenu).selected()
        prompt = self.query_one(PromptInput)
        if item is not None:
            prompt.accept_completion(item)
        prompt.focus()

    def action_menu_close(self) -> None:
        self.query_one(CompletionMenu).hide()
        self.query_one(PromptInput).focus()

    def _dismiss_agent_dialog(self) -> None:
        if isinstance(self.screen, ApprovalScreen):
            self.screen.dismiss((Decision.DENY, None))
        elif isinstance(self.screen, QuestionScreen):
            self.screen.dismiss(None)

    def action_interrupt(self) -> None:
        if not self.busy:
            return
        self.agent.cancel()
        self._task_stopped = True
        self._dismiss_agent_dialog()
        self.activity = "cancelling"
        self._render_status()

    def _selected_text(self) -> str | None:
        selected = None
        try:
            selected = self.screen.get_selected_text()
        except Exception:
            selected = None
        if not selected and isinstance(self.focused, PromptInput):
            selected = self.focused.selected_text or None
        return selected or None

    def action_copy_selection(self) -> None:
        selected = self._selected_text()
        if selected:
            self._copy_with_notice(selected)
        else:
            self.notify("Select some text first", timeout=1.5)

    def action_ctrl_c(self) -> None:
        selected = self._selected_text()
        if selected:
            self._copy_with_notice(selected)
            return
        if self.busy:
            self.action_interrupt()
            return
        if isinstance(self.screen, ModalScreen):
            self.screen.dismiss(None)
            return
        if self.prompt.text:
            self.prompt.text = ""
            return
        now = time.monotonic()
        if now - self._last_ctrl_c < 2.0:
            self.action_quit()
        else:
            self._last_ctrl_c = now
            self.notify("Press Ctrl+C again to quit", timeout=2)

    def action_quit(self) -> None:  # type: ignore[override]
        if self.busy:
            self.agent.cancel()
            self._dismiss_agent_dialog()
            try:
                self.agent.provider.close()
            except Exception:
                pass
            def force_exit() -> None:
                self.agent.shutdown()
                os._exit(0)

            watchdog = threading.Timer(5.0, force_exit)
            watchdog.daemon = True
            watchdog.start()
        self.exit()

    def action_quit_if_empty(self) -> None:
        if not self.prompt.text:
            self.action_quit()

    def action_pick_model(self) -> None:
        if self.busy:
            self.notify("Wait for the agent to finish (or press Esc) before switching models.", severity="warning")
            return

        def picked(result: tuple[str, bool] | None) -> None:
            self.prompt.focus()
            if not result:
                return
            model, save = result
            if model == ADD_PROVIDER:
                self.action_add_provider()
                return
            provider, _, name = model.partition("/")
            pc = self.agent.config.providers.get(provider)
            if pc is not None and name and not self._known_models(model) \
                    and not (pc.requires_key and not pc.resolve_api_key()):
                try:
                    if self.provider_service.add_model(provider, name):
                        self.notify(f"Saved {name} to {provider}'s model list", timeout=3)
                except Exception as e:
                    self.notify(f"Could not save the model name: {e}", severity="warning")
            self.dispatch(f"/model {model}" + (" --save" if save else ""))

        self.push_screen(
            ModelPickerScreen(self.agent.provider.id, self.agent.config.providers, self.model_cache,
                              self.commands.list_models,
                              add_model=self.provider_service.add_model,
                              remove_model=self.provider_service.remove_model),
            callback=picked,
        )

    def _known_models(self, model: str) -> bool:
        provider, _, name = model.partition("/")
        pc = self.agent.config.providers.get(provider)
        if pc is None or not name:
            return True
        return name == pc.default_model or name in pc.models or model in self.model_cache.get(provider, [])

    def action_change_effort(self) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        provider = self.agent.provider
        info = provider.effort_info()

        def chosen(result: str | None) -> None:
            self.prompt.focus()
            if result:
                self.dispatch(f"/effort {result}")

        self.push_screen(EffortPickerScreen(provider.id, info), callback=chosen)

    def action_providers(self, add: bool = False) -> None:
        if self.busy:
            self.notify("Wait for the agent to finish (or press Esc) before changing providers.", severity="warning")
            return

        def closed(result: tuple[str, str] | None) -> None:
            self.prompt.focus()
            self.model_cache.clear()
            if result:
                self.dispatch(f"/model {result[1]}")
            else:
                self.refresh_chrome()

        self.push_screen(ProvidersScreen(self.provider_service, self.agent.provider.id, start_add=add),
                         callback=closed)

    def action_add_provider(self) -> None:
        self.action_providers(add=True)

    def set_mode(self, mode: str) -> None:
        self.agent.permissions.mode = mode
        self.agent.refresh_system_prompt()
        self.notify(f"Permission mode: {mode}", timeout=2)
        self.refresh_chrome()

    def action_cycle_mode(self) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        current = self.agent.permissions.mode
        nxt = MODE_CYCLE[(MODE_CYCLE.index(current) + 1) % len(MODE_CYCLE)] if current in MODE_CYCLE else "edit"
        self.set_mode(nxt)

    def action_change_context(self) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        if self.busy:
            self.notify("Wait for the agent to finish before changing the context window.", severity="warning")
            return
        agent = self.agent
        configured = agent.provider.config.context_window or agent.config.context_window
        provider = agent.provider

        def probe() -> int | None:
            found = provider.detect_context_window(deep=True)
            if agent.provider is provider:
                agent.server_context, agent._server_context_for = found, provider.id
            return found

        def chosen(result: "int | str | None") -> None:
            self.prompt.focus()
            if result == COMPACT_CONTEXT:
                self.dispatch("/compact")
            elif isinstance(result, int):
                self.set_context_window(result)

        self.push_screen(ContextWindowScreen(configured, probe), callback=chosen)

    def set_context_window(self, tokens: int) -> None:
        pc = self.agent.provider.config
        try:
            self.provider_service.save(pc.name, {"context_window": tokens})
            saved = True
        except Exception as e:
            saved = False
            self.notify(f"Could not save the setting ({e}); it applies to this session only.", severity="warning")
        pc.context_window = tokens
        self.refresh_chrome()
        self.notify(f"Context window: {format_window(tokens)} tokens" + (" (saved)" if saved else ""), timeout=3)

    def action_toggle_sidebar(self) -> None:
        sidebar = self.query_one(Sidebar)
        sidebar.toggle_class("hidden")
        self._sidebar_pinned = not sidebar.has_class("hidden")
        self._render_status()

    def action_toggle_mascot(self) -> None:
        self.show_mascot = not self.show_mascot
        self.query_one(Sidebar).set_mascot_visible(self.show_mascot)
        if self.show_mascot:
            self._update_mascots()
        if self.on_mascot_change:
            self.on_mascot_change(self.show_mascot)


    def refresh_chats(self) -> None:
        if not self.is_mounted or not self.chats_visible:
            return

        def show(sessions: list, saved: bool, everywhere: int, current: str, home: str) -> None:
            self._chat_infos = {s.key: s for s in sessions}
            self.chats_panel.populate(sessions, current, saved, everywhere=everywhere, home=home)

        def load() -> None:
            sessions, saved, everywhere = list_all_sessions(), self.session.saved, count_all_sessions()
            current = f"{self.session.chat_workspace}\x1f{self.session.id}"
            home = str(self.session.workspace)
            try:
                self.call_from_thread(show, sessions, saved, everywhere, current, home)
            except RuntimeError:
                pass

        self.run_worker(load, thread=True, group="chats", exclusive=True, exit_on_error=False, name="chat-list")

    def action_toggle_chats(self) -> None:
        panel = self.chats_panel
        panel.toggle_class("hidden")
        self._apply_responsive_layout()
        if self.chats_visible:
            self.refresh_chats()
            panel.list.focus()
        else:
            self.prompt.focus()

    def _open_in_background(self, key: str) -> None:
        self.run_worker(self.open_session(key), exclusive=True, group="switch", exit_on_error=False)

    def action_chats_search(self) -> None:
        if not self.chats_visible:
            self.action_toggle_chats()
        self.chats_panel.focus_search()

    def action_chats_open(self) -> None:
        group = self.chats_panel.list.selected_group()
        if group is not None:
            self.chats_panel.toggle_group(group)
            return
        sid = self.chats_panel.list.selected_id()
        if sid:
            self._open_in_background(sid)

    def action_chats_rename(self) -> None:
        sid = self.chats_panel.list.selected_id()
        if sid:
            self.rename_session(sid)

    def action_chats_delete(self) -> None:
        sid = self.chats_panel.list.selected_id()
        if sid:
            self.delete_session(sid)

    def action_new_chat(self) -> None:
        if self.busy:
            self.notify("Wait for the agent to finish (or press Esc) before starting a new chat.",
                        severity="warning")
            return
        if self.agent.messages:
            self.dispatch("/new")
        self.prompt.focus()

    async def _show_chat(self, messages: list[Message] | None) -> None:
        agent = self.agent
        agent.reset()
        if messages:
            agent.messages = messages
            agent.restore_todos()
            agent.restore_context()
        agent.pending_notes.clear()
        agent.history.snapshots.clear()
        agent.history.turn = 0
        self.queue.clear()
        self.prompt.clear_attachments()
        await self.chat.remove_children()
        if messages:
            await self.render_history(messages, notice=None)
            self.chat.resume_follow()
            self.chat.call_after_refresh(self.chat.scroll_end, animate=False)
        self.refresh_chrome()
        self.refresh_chats()
        self.prompt.focus()

    def _chat_target(self, key: str) -> tuple[str, str]:
        info = self._chat_infos.get(key)
        if info is not None:
            return info.workspace, info.id
        workspace, sid = split_key(key)
        return workspace or str(self.session.workspace), sid

    async def open_session(self, key: str) -> None:
        if self.busy:
            self.notify("Wait for the agent to finish (or press Esc) before opening another chat.",
                        severity="warning")
            return
        workspace, session_id = self._chat_target(key)
        if self.session.is_current(session_id, workspace):
            self.prompt.focus()
            return
        messages = self.session.open(session_id, workspace)
        if messages is None:
            self.notify("That chat no longer exists or could not be read.", severity="error")
            self.refresh_chats()
            return
        await self._show_chat(messages)
        if self.session.foreign:
            note = foreign_chat_note(workspace, str(self.agent.config.workspace))
            if not has_note(self.agent.messages, note):
                self.agent.pending_notes.append(note)

    def rename_session(self, key: str) -> None:
        info = self._chat_infos.get(key)
        workspace, session_id = self._chat_target(key)
        title = info.title if info else self.session.title

        def done(value: str | None) -> None:
            if value and self.session.rename(session_id, value, workspace):
                self.refresh_chats()
            self.chats_panel.list.focus()

        self.push_screen(RenameChatScreen(title), callback=done)

    def delete_session(self, key: str) -> None:
        workspace, session_id = self._chat_target(key)
        is_open = self.session.is_current(session_id, workspace)
        if self.busy and is_open:
            self.notify("This chat is running. Interrupt it first (Esc).", severity="warning")
            return
        info = self._chat_infos.get(key)
        name = info.title if info else "this chat"

        async def remove() -> None:
            self.session.delete(session_id, workspace)
            if is_open:
                self.session.new()
                await self._show_chat(None)
            else:
                self.refresh_chats()
                self.chats_panel.list.focus()

        def done(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(remove(), exclusive=True, group="switch", exit_on_error=False)
            else:
                self.chats_panel.list.focus()

        shown = name if len(name) <= 50 else name[:49] + "…"
        self.push_screen(ConfirmScreen(f"Delete “{shown}”?", "The conversation is removed from disk. "
                                       "Files the agent changed are not touched."), callback=done)

    def action_clear_chats(self) -> None:
        if self.busy:
            self.notify("Wait for the agent to finish (or press Esc) before clearing chats.", severity="warning")
            return
        count = count_all_sessions()
        if not count and not self.agent.messages:
            self.notify("There are no saved chats to clear.", timeout=2)
            return

        def back() -> None:
            if self.chats_visible:
                self.chats_panel.list.focus()
            else:
                self.prompt.focus()

        async def remove() -> None:
            try:
                deleted = self.session.delete_all()
            except OSError as e:
                self.notify(f"Could not clear the chats: {e}", severity="error")
                return
            await self._show_chat(None)
            self.notify(f"Deleted {deleted} {'chat' if deleted == 1 else 'chats'}", timeout=3)
            back()

        def done(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(remove(), exclusive=True, group="switch", exit_on_error=False)
            else:
                back()

        noun = "chat" if count == 1 else "chats"
        self.push_screen(ConfirmScreen(f"Delete all {count} {noun}?",
                                       "Every saved chat from every project is removed from disk, not only this "
                                       "one's. This can't be undone. Files the agent changed are not touched.",
                                       confirm="Delete all"), callback=done)

    def on_chat_list_requested(self, event: ChatList.Requested) -> None:
        event.stop()
        sid = event.session_id
        if event.kind == "leave":
            self.prompt.focus()
        elif event.kind == "toggle" and sid:
            self.chats_panel.toggle_group(sid[len(GROUP_PREFIX):])
        elif event.kind == "fold":
            group = self.chats_panel.list.selected_group()
            if group is not None:
                self.chats_panel.toggle_group(group, collapse=not event.x)
            elif not event.x:
                self.chats_panel.select_group_of_highlighted()
        elif event.kind == "search":
            self.chats_panel.focus_search()
        elif event.kind == "new":
            self.action_new_chat()
        elif event.kind == "open" and sid:
            self._open_in_background(sid)
        elif event.kind == "rename" and sid:
            self.rename_session(sid)
        elif event.kind == "delete" and sid:
            self.delete_session(sid)
        elif event.kind == "clear":
            self.action_clear_chats()
        elif event.kind == "menu" and sid:
            items: list[MenuItem] = [
                ("Open", lambda: self._open_in_background(sid), "enter"),
                ("Rename", lambda: self.rename_session(sid), "r"),
                ("Delete", lambda: self.delete_session(sid), "d"),
                ("Clear all chats…", self.action_clear_chats, "D"),
            ]
            self.push_screen(ContextMenu(items, event.x, event.y), callback=lambda _: None)

    def action_toggle_tools(self) -> None:
        self.expand_tools = not self.expand_tools
        for card in self.query(ToolCard):
            if card.output is not None and card.expanded != self.expand_tools:
                card.action_toggle()
        for block in self.query(ThinkingBlock):
            if not block.live and block.expanded != self.expand_tools:
                block.action_toggle()

    def action_help(self) -> None:
        if not isinstance(self.screen, HelpScreen):
            self.push_screen(HelpScreen())

    def action_scroll_chat(self, direction: int) -> None:
        if direction < 0:
            self.chat.scroll_page_up()
        else:
            self.chat.scroll_page_down()
