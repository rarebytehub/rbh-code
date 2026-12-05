
from __future__ import annotations

import queue
import re
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterator

from rbhcode import tokens
from rbhcode.config import Config
from rbhcode.context import build_system_prompt
from rbhcode.diagnostics import run_diagnostics
from rbhcode.history import FileHistory
from rbhcode.loop_detector import LoopDetector, LoopVerdict
from rbhcode.mcp import MCPManager
from rbhcode.attachments import Attachment, expand_attachments, wrap_notes
from rbhcode.mentions import expand_mentions
from rbhcode.models.base import (
    Message,
    Provider,
    ProviderError,
    ReasoningAsReply,
    ServerSearch,
    StreamEnd,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolDelta,
    ToolSpec,
    Usage,
)
from rbhcode.palette import shorten_path
from rbhcode.permissions import ApprovalRequest, Decision, PermissionManager
from rbhcode.skills import discover_skills
from rbhcode.tools import ToolRegistry
from rbhcode.tools.base import (OutsideAccessTool, Permission, Question, Tool, ToolContext, ToolError,
                                ToolResult)
from rbhcode.tools.testing import detect_test_command
from rbhcode.tools.todo import format_todos, open_todos, parse_todos
from rbhcode.ui import UI
from rbhcode.vision import looks_like_vision_refusal, prompt_section, vision_support

# When the conversation uses more than 80 percent of the context window, it is summarized automatically.
COMPACT_THRESHOLD = 0.8

OK, DENIED, LOOP = "ok", "denied", "loop"

COMPACT_PROMPT = """\
Summarize this conversation so work can continue in a fresh context. Do not call tools.
Include:
1. The user's requests and intent, including any constraints or preferences.
2. Key technical context: relevant files (with paths), functions, and decisions made.
3. Changes made so far and their verification status (tests run, results).
4. Errors encountered and how they were resolved.
5. Unfinished work and the exact next steps.
Be specific and complete but concise."""


@dataclass
class _Job:

    tool: Tool
    args: dict
    done: threading.Event = field(default_factory=threading.Event)
    result: ToolResult | None = None
    error: BaseException | None = None


class Agent:
    def __init__(
        self,
        config: Config,
        provider: Provider,
        registry: ToolRegistry,
        permissions: PermissionManager,
        ui: UI | None = None,
    ):
        self.config = config
        self.provider = provider
        self.registry = registry
        self.permissions = permissions
        self.ui = ui or UI()
        for tool in registry.all():
            tool.display_root = config.workspace
        self.history = FileHistory()
        self.cancel_event = threading.Event()
        self.ctx = ToolContext(
            workspace=config.workspace, config=config, history=self.history, cancel=self.cancel_event,
            ask=self._ask_user, outside_approve=self._approve_outside,
        )
        self._outside_lock = threading.Lock()
        self._no_vision: set[str] = set()
        self.ctx.vision = self.vision
        self.messages: list[Message] = []
        self.mentions_enabled = True
        self.usage = Usage()
        self.pending_notes: list[str] = []
        self.last_error: str | None = None
        self._last_context_tokens = 0
        self._reported_context: int | None = None
        self._reported_for: str | None = None
        self._anchor_tokens: int | None = None
        self._anchor_reply: Message | None = None
        self._calibration = tokens.Calibration()
        self._request_estimate = 0
        tokens.warm_up()
        self.server_context: int | None = None
        self._server_context_for: str | None = None
        self._truncation: tuple[str, StreamEnd] | None = None
        self.loop = LoopDetector(config.loop_warn_after, config.loop_stop_after)
        self._loop_stop: LoopVerdict | None = None
        self._gate_nudges = 0
        self._gate_told: set[str] = set()
        self._edited: list[str] = []
        self._verify: str | None = None
        self._todos_touched = False
        self._can_verify: bool | None = None
        self.system_prompt = ""
        self.mcp: MCPManager | None = None
        self._skill_warned: set[str] = set()
        self._skills_listed = False
        self.report_only_next = False
        self.refresh_system_prompt()

    @property
    def ui(self) -> UI:
        return self._ui

    @ui.setter
    def ui(self, value: UI) -> None:
        before = getattr(self, "_ui", None)
        self._ui = value
        if hasattr(self, "system_prompt") and getattr(before, "can_ask", False) != getattr(value, "can_ask", False):
            self.refresh_system_prompt()

    def skills_enabled(self) -> bool:
        return self.config.skills and self.registry.get("use_skill") is not None

    def asking_enabled(self) -> bool:
        return (self.config.ask_user and self.config.max_questions > 0 and self.permissions.mode != "auto"
                and self.registry.get("ask_user") is not None and bool(getattr(self.ui, "can_ask", False)))

    def _ask_user(self, question: Question) -> str | None:
        self._check_cancel()
        if self.permissions.mode == "auto":
            return None
        self.ui.end_text()
        answer = self.ui.ask(question)
        self._check_cancel()
        return answer

    def _approve_outside(self, path: Path, for_write: bool) -> str | None:
        if self.permissions.mode == "auto" or self.permissions.approver is None:
            return None
        with self._outside_lock:
            if self.ctx._outside_ok(path):
                return "once"
            self._check_cancel()
            request = ApprovalRequest(
                tool=OutsideAccessTool(for_write), args={"path": str(path)},
                summary=f"{'Write to' if for_write else 'Read'} {path}\n(outside the workspace {self.config.workspace})",
                command=None, preview=None, dangerous=False,
                remember_label=f"always allow access to {path if path.is_dir() else path.parent} this session",
            )
            decision, _ = self.permissions.approver(request)
        if decision == Decision.ALLOW_ALWAYS:
            return "always"
        return "once" if decision == Decision.ALLOW else None

    def refresh_system_prompt(self) -> None:
        enabled = self.skills_enabled()
        self.system_prompt = build_system_prompt(
            self.config, read_only=self.permissions.read_only, skills=enabled,
            mcp=self.mcp.instructions() if self.mcp else None, ask=self.asking_enabled(),
            auto=self.permissions.mode == "auto",
        )
        self._skills_listed = False
        if enabled:
            found = discover_skills(self.config.workspace)
            self._skills_listed = bool(found.model_visible())
            for warning in found.warnings:
                if warning not in self._skill_warned:
                    self._skill_warned.add(warning)
                    self.ui.warn(f"Skills: {warning}")

    def reset(self) -> None:
        self.messages = []
        self.ctx.read_state.clear()
        self.ctx.todos.clear()
        self.loop.reset()
        self._last_context_tokens = 0
        self._reported_context = None
        self._anchor_tokens, self._anchor_reply = None, None
        self.refresh_system_prompt()

    def restore_context(self) -> None:
        self._last_context_tokens = 0
        self._reported_context, self._reported_for = None, None
        self._anchor_tokens, self._anchor_reply = None, None
        for msg in reversed(self.messages):
            if msg.role == "assistant" and msg.context_tokens:
                if msg.context_source == self.provider.id:
                    self._reported_context, self._reported_for = msg.context_tokens, msg.context_source
                    self._last_context_tokens = msg.context_tokens
                    self._anchor_tokens, self._anchor_reply = msg.context_tokens, msg
                return

    def restore_todos(self) -> None:
        self.ctx.todos.clear()
        for msg in reversed(self.messages):
            for tc in reversed(msg.tool_calls if msg.role == "assistant" else []):
                if tc.name == "todo_write" and not tc.parse_error:
                    try:
                        self.ctx.todos[:] = parse_todos(tc.arguments.get("todos"))
                    except ToolError:
                        continue
                    return

    def vision(self) -> bool | None:
        return vision_support(self.provider, self._no_vision)

    def _system(self) -> str:
        return f"{self.system_prompt}\n\n{prompt_section(self.vision())}"

    def _messages_for_model(self, messages: list[Message]) -> list[Message]:
        if self.vision() is not False or not any(m.images for m in messages):
            return messages
        out: list[Message] = []
        for m in messages:
            if not m.images:
                out.append(m)
                continue
            n = len(m.images)
            note = f"[{n} image{'s' if n != 1 else ''} not sent: this model cannot read images]"
            out.append(replace(m, images=[], content=f"{m.content}\n\n{note}" if m.content else note))
        return out

    def tool_specs(self) -> list[ToolSpec]:
        specs = self.registry.specs(read_only=self.permissions.read_only)
        hidden = set()
        if self.vision() is False:
            hidden.add("view_image")
        if not self._skills_listed:
            hidden.add("use_skill")
        if not self.asking_enabled():
            hidden.add("ask_user")
        return [s for s in specs if s.name not in hidden] if hidden else specs

    def attach_mcp(self, manager: MCPManager) -> None:
        self.mcp = manager

    def _sync_mcp(self, wait: bool = False) -> None:
        if self.mcp is None:
            return
        if wait and self.mcp.starting():
            self.ui.info(f"Waiting for MCP servers to start: {', '.join(self.mcp.starting())}")
            self.mcp.wait_ready()
        if self.mcp.sync(self.registry):
            for tool in self.registry.all():
                tool.display_root = self.config.workspace
            self.refresh_system_prompt()

    def shutdown(self) -> None:
        self.ctx.processes.close()
        if self.mcp is not None:
            self.mcp.close()

    def cancel(self) -> None:
        self.cancel_event.set()
        abort = getattr(self.provider, "abort", None)
        if abort is not None:
            try:
                abort()
            except Exception:
                pass

    def _stream_model(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> Iterator[StreamEvent]:
        begin = getattr(self.provider, "begin_request", None)
        if begin is not None:
            begin()
        events: queue.Queue = queue.Queue()
        stop = threading.Event()

        def reader() -> None:
            try:
                for event in self.provider.stream(system, messages, tools):
                    if stop.is_set():
                        return
                    events.put(("event", event))
                events.put(("end", None))
            except BaseException as e:  # noqa: BLE001
                events.put(("error", e))

        threading.Thread(target=reader, name="rbhcode-model-stream", daemon=True).start()
        try:
            while True:
                try:
                    kind, value = events.get(timeout=0.05)
                except queue.Empty:
                    self._check_cancel()
                    continue
                if kind == "event":
                    yield value
                elif kind == "error":
                    raise value
                else:
                    return
        finally:
            stop.set()
            if self.cancel_event.is_set():
                self.cancel()

    def _check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise KeyboardInterrupt


    def run(self, prompt: str, attachments: list[Attachment] | tuple[Attachment, ...] = ()) -> str:
        self.permissions.report_only = self.report_only_next
        self.report_only_next = False
        try:
            return self._run(prompt, attachments)
        finally:
            self.permissions.report_only = False

    # Main agent loop. Each step: compact if needed, call the model, run any tool calls, repeat.
    # It ends when the model replies without tool calls, the user denies an action, the loop detector fires, or max_steps is reached.
    def _run(self, prompt: str, attachments: list[Attachment] | tuple[Attachment, ...] = ()) -> str:
        self.history.begin_turn()
        self.last_error = None
        self.cancel_event.clear()
        files = list(attachments)
        chips = [Path(a.path) for a in files if not a.is_image]
        attached: list[str] = []
        if self.mentions_enabled:
            prompt, attached = expand_mentions(prompt, self.ctx, skip=chips)
        if attached:
            self.ui.info(f"Attached {', '.join(attached)}")
        prompt, images, warnings = expand_attachments(prompt, files, self.ctx.workspace)
        for warning in warnings:
            self.ui.warn(warning)
        if images and self.vision() is False:
            self.ui.warn(f"{self.provider.id} cannot read images, so the attached image"
                         f"{'s' if len(images) != 1 else ''} will not be sent. Switch to a model with vision using /model.")
        for att in files:
            path = Path(att.path)
            if not att.is_image and path.is_relative_to(self.ctx.workspace):
                try:
                    self.ctx.mark_read(path)
                except OSError:
                    pass
        if self.pending_notes:
            prompt = wrap_notes(self.pending_notes) + prompt
            self.pending_notes.clear()
        self.messages.append(Message("user", prompt, images=images))
        self._begin_turn_state()
        final = ""
        recovered = False
        try:
            self._sync_mcp(wait=True)
            for _ in range(self.config.max_steps):
                self._maybe_compact()
                self._sync_mcp()
                reply = self._call_model()
                if self._truncation:
                    kind, event = self._truncation
                    if kind == "context" and not recovered and len(self.messages) >= 2:
                        recovered = True
                        self.ui.info("The server's context window filled up; compacting the conversation and retrying...")
                        self.compact(continuing=True)
                        continue
                    self.ui.warn(self._truncation_message(kind, event))
                self.messages.append(reply)
                final = reply.content
                if not reply.tool_calls:
                    if self._completion_gate():
                        continue
                    return final
                outcome = self._run_tool_calls(reply.tool_calls)
                if outcome == DENIED:
                    return final
                if outcome == LOOP:
                    stop = self._loop_stop
                    summary = stop.summary if stop else "the same action was repeated"
                    self.ui.warn(f"Stopped: {summary} without making progress. Give more guidance or rephrase to continue.")
                    self.pending_notes.append(
                        f"[The previous turn was stopped by the loop detector: {summary}. "
                        "Do not repeat it; take a different approach.]"
                    )
                    return final
            self.ui.warn(f"Stopped after {self.config.max_steps} steps. Send a message to continue.")
        except KeyboardInterrupt:
            self._repair_history()
            self.ui.end_text()
            self.ui.warn("Interrupted.")
        except ProviderError as e:
            self._repair_history()
            self.ui.end_text()
            self.ui.error(str(e) + self._image_hint(str(e)))
            self.last_error = str(e)
        return final

    _IMAGE_ERROR = re.compile(r"API error (400|415|422)\b|image|vision|multimodal|modalit", re.IGNORECASE)

    def _image_hint(self, error: str) -> str:
        if not any(m.images for m in self.messages) or not self._IMAGE_ERROR.search(error):
            return ""
        if looks_like_vision_refusal(error):
            self._no_vision.add(self.provider.id)
            return ("\nThis model cannot read images; images are no longer sent to it in this session. Switch to a "
                    "model with vision using /model. If it can read images, say so with model_vision in the "
                    "provider's settings.")
        return ("\nThis chat contains images. If the model can't read images, switch to one that can "
                "with /model (the images stay in the chat).")

    _TARGET_KEYS = re.compile(r'"(path|file_path|filepath|filename|command|pattern|query|url)"\s*:\s*"((?:[^"\\]|\\.)*)"')
    _PATH_KEYS = {"path", "file_path", "filepath", "filename"}
    _TARGET_MAX = 38

    def _stream_target(self, partial_args: str) -> str:
        m = self._TARGET_KEYS.search(partial_args)
        if not m:
            return ""
        key, value = m.group(1), m.group(2).replace("\\\\", "\\").replace('\\"', '"').replace("\\/", "/")
        value = value.splitlines()[0] if value.strip() else ""
        if key in self._PATH_KEYS:
            return shorten_path(self.ctx.rel_display(value), self._TARGET_MAX)
        return value if len(value) <= self._TARGET_MAX else "…" + value[-(self._TARGET_MAX - 1):]

    def _call_model(self) -> Message:
        self.ui.thinking()
        self._truncation = None
        self._apply_output_cap()
        self._request_estimate = self._local_estimate()
        text: list[str] = []
        thought: list[str] = []
        tool_args, tool_target = "", ""
        think_since: float | None = None
        think_total = 0.0

        def close_thinking() -> None:
            nonlocal think_since, think_total
            if think_since is None:
                return
            seconds = round(time.monotonic() - think_since, 1)
            think_since = None
            think_total += seconds
            self.ui.thinking_end(seconds)

        try:
            for event in self._stream_model(self._system(), self._messages_for_model(self.messages), self.tool_specs()):
                self._check_cancel()
                if isinstance(event, ThinkingDelta):
                    if think_since is None:
                        think_since = time.monotonic()
                elif isinstance(event, ReasoningAsReply):
                    think_since, think_total = None, 0.0
                else:
                    close_thinking()
                if isinstance(event, TextDelta):
                    text.append(event.text)
                    self.ui.text_delta(event.text)
                elif isinstance(event, ThinkingDelta):
                    thought.append(event.text)
                    self.ui.thinking_delta(event.text)
                elif isinstance(event, ToolDelta):
                    if event.chars == 0:
                        tool_args, tool_target = "", ""
                    self.ui.tool_streaming(event.name, event.chars)
                    if event.args and len(tool_args) < 4000:
                        tool_args += event.args
                    target = self._stream_target(tool_args)
                    if target != tool_target:
                        tool_target = target
                        self.ui.tool_target(event.name, target)
                elif isinstance(event, ReasoningAsReply):
                    thought.clear()
                    self.ui.reply_from_reasoning(event.text)
                elif isinstance(event, ServerSearch):
                    self._show_server_search(event)
                elif isinstance(event, StreamEnd):
                    self.ui.end_text()
                    self.usage.add(event.usage)
                    if not event.usage.estimated and event.usage.input_context:
                        self._calibration.observe(self.provider, event.usage.input_context, self._request_estimate)
                    reported = self._context_after(event)
                    self._last_context_tokens = reported or event.usage.input_tokens + event.usage.output_tokens
                    self._reported_context, self._reported_for = reported, self.provider.id
                    self._anchor_tokens, self._anchor_reply = (reported, event.message) if reported else (None, None)
                    if reported:
                        event.message.context_tokens, event.message.context_source = reported, self.provider.id
                    self._detect_server_context()
                    if event.stop_reason in ("max_tokens", "length"):
                        self._truncation = (self._truncation_kind(event), event)
                    if thought and not event.message.thinking:
                        event.message.thinking = "".join(thought)
                    if thought and think_total > 0:
                        event.message.thinking_seconds = round(think_total, 1)
                    return event.message
        except KeyboardInterrupt:
            if text:
                self.messages.append(Message("assistant", "".join(text) + "\n\n[interrupted by user]"))
            raise
        raise ProviderError("The model stream ended without a final message")

    def _context_after(self, event: StreamEnd) -> int | None:
        usage = event.usage
        if usage.context_tokens is None:
            return None
        return usage.input_context + self.provider.persisted_output(usage, event.message)

    def _show_server_search(self, event: ServerSearch) -> None:
        self.ui.end_text()
        query = event.query or "(query unknown)"
        if event.error:
            self.ui.warn(f"Web search failed ({event.error}): {query}")
        else:
            count = f"{event.results} result{'s' if event.results != 1 else ''}"
            self.ui.info(f"Web search: {query}  \u00b7  {count}")

    def _truncation_kind(self, event: StreamEnd) -> str:
        limit, out = self.provider.effective_max_tokens, event.usage.output_tokens
        used = event.usage.input_tokens + out
        if used >= self.context_window() * 0.9:
            return "context"
        return "context" if out < limit * 0.9 else "output"

    def _truncation_message(self, kind: str, event: StreamEnd) -> str:
        limit, out = self.provider.effective_max_tokens, event.usage.output_tokens
        exact = not event.usage.estimated
        head = "The response was cut off"
        if kind == "context":
            facts = []
            if exact and event.usage.context_tokens:
                window = self.known_context_window()
                facts.append(f"{event.usage.context_tokens} tokens used" + (f" of {window}" if window else ""))
            if self.server_context:
                facts.append(f"the server runs this model with a {self.server_context}-token context")
            cause = (f"after only {out} output tokens, well below max_tokens={limit}" if exact
                     else f"before reaching max_tokens={limit}")
            return (
                f"{head} {cause}, so the server's context window is full"
                f"{' (' + '; '.join(facts) + ')' if facts else ''}. For Ollama raise the context: set "
                "OLLAMA_CONTEXT_LENGTH=32768 before `ollama serve` (the /v1 endpoint ignores options.num_ctx), "
                "or use a Modelfile with `PARAMETER num_ctx 32768`; then set the same value as `context_window` "
                "in config.toml. /compact also frees space."
            )
        generated = f"; {out} tokens generated" if exact else ""
        return (
            f"{head} at the max_tokens limit ({limit}{generated}). Thinking models spend "
            "many of these on reasoning: raise `max_tokens` in config.toml, or /compact to shrink the context."
        )

    def _apply_output_cap(self) -> None:
        used = self.estimate_tokens() + 256
        room = self.context_window() - used
        self.provider.output_cap = max(1024, room) if room < self.provider.max_tokens else None

    def _detect_server_context(self, force: bool = False) -> None:
        if not force and self._server_context_for == self.provider.id:
            return
        self._server_context_for = self.provider.id
        try:
            detected = self.provider.detect_context_window()
        except Exception:
            detected = None
        self.server_context = detected
        if detected:
            overhead = tokens.count_text(self.system_prompt) + tokens.count_tools(self.tool_specs())
            if overhead > detected * 0.5:
                self.ui.warn(
                    f"The server runs this model with only {detected} tokens of context, and the system prompt "
                    f"and tool definitions alone take up much of it. Raise it (Ollama: OLLAMA_CONTEXT_LENGTH=32768) "
                    "or the agent will keep running out of room."
                )

    def _run_tool_calls(self, calls: list[ToolCall]) -> str:
        i = 0
        while i < len(calls):
            self._check_cancel()
            batch = self._parallel_batch(calls, i)
            if len(batch) >= 2:
                self._run_parallel(batch)
                i += len(batch)
                continue
            call = calls[i]
            result, stop = self._execute(call)
            self._add_tool_result(call, result)
            if stop:
                for skipped in calls[i + 1 :]:
                    skipped.denied = True
                    self._add_tool_result(skipped, ToolResult("Skipped: the user denied a previous action.", True))
                return DENIED
            i += 1
        return LOOP if self._loop_stop else OK

    def _add_tool_result(self, call: ToolCall, result: ToolResult) -> None:
        self.messages.append(
            Message("tool", result.output, tool_call_id=call.id, name=call.name, is_error=result.is_error,
                    images=list(result.images))
        )

    PREVIEW_LIMIT = 60_000

    def _record_preview(self, call: ToolCall, tool: Tool, args: dict) -> None:
        if tool.permission != Permission.WRITE:
            return
        try:
            preview = tool.preview(self.ctx, args)
        except Exception:
            return
        if preview:
            if len(preview) > self.PREVIEW_LIMIT:
                preview = preview[: self.PREVIEW_LIMIT] + f"\n… {len(preview) - self.PREVIEW_LIMIT} more characters"
            call.preview = preview

    # Every tool call goes through the permission check here. The tool never runs unless permissions.check allows it.
    def _execute(self, call: ToolCall) -> tuple[ToolResult, bool]:
        tool, args, error = self.registry.prepare(call)
        if error:
            if tool:
                self.ui.tool_call(tool, call.arguments)
            result = self._track(call, ToolResult(f"Error: {error}", is_error=True))
            call.denied = True
            self.ui.tool_denied(tool, result.output)
            return result, False
        assert tool is not None
        self.ctx.outside_once.clear()
        self._record_preview(call, tool, args)
        self.ui.tool_call(tool, args)
        verdict = self.permissions.check(tool, args, self.ctx)
        if verdict.decision:
            call.approval = {"decision": verdict.decision, "detail": verdict.detail or ""}
        if not verdict.allowed:
            message = verdict.reason
            if verdict.feedback:
                message += f"\nUser feedback: {verdict.feedback}"
            call.denied = True
            self.ui.tool_denied(tool, message)
            return self._track(call, ToolResult(message, is_error=True)), verdict.user_denied and not verdict.feedback
        result = self._after_run(call, tool, args, self.registry.run(tool, args, self.ctx))
        self.ui.tool_result(tool, result)
        return result, False


    # Only read-only tools and pre-approved network calls run in parallel. Anything that needs approval runs alone.
    def _parallel_candidate(self, call: ToolCall) -> tuple[Tool, dict] | None:
        if not self.config.parallel_tools:
            return None
        tool, args, error = self.registry.prepare(call)
        if error or tool is None or not tool.parallel_safe:
            return None
        if tool.permission == Permission.READ or self.permissions.network_pre_approved(tool, args):
            return tool, args
        return None

    def _parallel_batch(self, calls: list[ToolCall], start: int) -> list[tuple[ToolCall, Tool, dict]]:
        batch: list[tuple[ToolCall, Tool, dict]] = []
        for call in calls[start:]:
            candidate = self._parallel_candidate(call)
            if candidate is None:
                break
            batch.append((call, *candidate))
        return batch

    def _run_parallel(self, batch: list[tuple[ToolCall, Tool, dict]]) -> None:
        slots = threading.BoundedSemaphore(max(1, self.config.max_parallel_tools))
        jobs = [_Job(tool, args) for _, tool, args in batch]

        def work(job: _Job) -> None:
            try:
                with slots:
                    job.result = self.registry.run(job.tool, job.args, self.ctx)
            except BaseException as e:
                job.error = e
            finally:
                job.done.set()

        for job in jobs:
            threading.Thread(target=work, args=(job,), daemon=True).start()
        for (call, tool, args), job in zip(batch, jobs):
            self.ui.tool_call(tool, args)
            while not job.done.wait(0.1):
                self._check_cancel()
            if job.error is not None:
                raise job.error
            assert job.result is not None
            result = self._after_run(call, tool, args, job.result)
            self.ui.tool_result(tool, result)
            self._add_tool_result(call, result)


    # After a file change, mark tests as stale and run diagnostics, so the model sees problems it caused right away.
    # The completion gate uses this state later.
    def _after_run(self, call: ToolCall, tool: Tool, args: dict, result: ToolResult) -> ToolResult:
        output = result.output
        if tool.permission == Permission.WRITE and not result.is_error:
            try:
                paths = tool.touched_paths(self.ctx, args)
            except ToolError:
                paths = []
            for path in paths:
                rel = self.ctx.rel(path)
                if rel not in self._edited:
                    self._edited.append(rel)
                self._verify = "stale"
                self._gate_told.clear()
                report = run_diagnostics(path, self.ctx)
                if report:
                    output += "\n\n" + report
        elif tool.name == "run_tests" and not result.is_error:
            self._verify = "passed" if "Result: PASSED" in output.split("\n\n", 1)[0] else "failed"
        elif tool.name == "run_command" and not args.get("background") and not result.is_error and self._verify == "stale":
            self._verify = "ran"
        elif tool.name == "todo_write" and not result.is_error:
            self._todos_touched = True
        return self._track(call, ToolResult(output, result.is_error, result.images))

    def _track(self, call: ToolCall, result: ToolResult) -> ToolResult:
        if not self.config.loop_detection:
            return result
        verdict = self.loop.record(call, result)
        if verdict is None:
            return result
        if verdict.level == "stop":
            self._loop_stop = verdict
        return ToolResult(f"{result.output}\n\n{verdict.message}", result.is_error, result.images)


    def _begin_turn_state(self) -> None:
        self._gate_nudges = 0
        self._gate_told = set()
        self._edited = []
        self._verify = None
        self._todos_touched = False
        self._can_verify = None
        self._loop_stop = None
        self.ctx.images_viewed = 0
        self.ctx.questions_asked = 0
        self.ctx.outside_denied.clear()
        self.ctx.outside_once.clear()
        self.loop.reset()
        if self.ctx.todos and not open_todos(self.ctx.todos):
            self.ctx.todos.clear()

    def _tests_available(self) -> bool:
        if self._can_verify is None:
            ok = self.registry.get("run_tests") is not None
            if ok:
                try:
                    detect_test_command(self.ctx.workspace, self.config.test_command, None, None)
                except ToolError:
                    ok = False
            self._can_verify = ok
        return self._can_verify

    def _gate_problems(self) -> list[str]:
        problems: list[str] = []
        pending = open_todos(self.ctx.todos) if self._todos_touched else []
        if pending:
            lines = "\n".join(f"- [{t.status}] {t.content}" for t in pending)
            problems.append(
                f"These todos are not completed:\n{lines}\n"
                "Keep working through them and update the list with todo_write as you go. If an item is no "
                "longer needed or you are blocked, remove it from the list (or leave it) and explain why in "
                "your final answer; only mark an item completed when it is actually done."
            )
        if self._edited and self._tests_available():
            files = ", ".join(self._edited[:5]) + (" ..." if len(self._edited) > 5 else "")
            if self._verify in ("stale", "failed") and self._verify in self._gate_told:
                pass
            elif self._verify == "stale":
                problems.append(
                    f"You changed files ({files}) but have not run any tests or commands since. Verify the "
                    "change now with run_tests (or a relevant run_command). If verification is impossible, "
                    "say so explicitly in your final answer."
                )
            elif self._verify == "failed":
                problems.append(
                    f"The last run_tests run FAILED after your changes to {files}. Fix the cause and re-run, or "
                    "explain precisely why the failures are unrelated or unavoidable."
                )
        return problems

    # Stops the model from finishing too early. If it edited files but did not run tests, or left todos open,
    # it is sent back to work. The number of nudges is limited so it cannot loop forever.
    def _completion_gate(self) -> bool:
        if not self.config.completion_gate or self.permissions.read_only or self._truncation:
            return False
        problems = self._gate_problems()
        if not problems:
            return False
        limit = self.config.completion_gate_max_nudges
        if self._gate_nudges >= limit:
            self.ui.warn("Finished with unresolved items: " + problems[0].splitlines()[0].rstrip(":"))
            return False
        self._gate_nudges += 1
        if self._verify in ("stale", "failed"):
            self._gate_told.add(self._verify)
        self.ui.info(f"Completion check ({self._gate_nudges}/{limit}): not finished yet, continuing...")
        self.messages.append(
            Message("user", "[completion check] You stopped, but the work is not finished.\n\n" + "\n\n".join(problems))
        )
        return True

    # After an interrupt, every tool call must still have a result. Providers reject a history with unanswered tool calls.
    def _repair_history(self) -> None:
        for idx in range(len(self.messages) - 1, -1, -1):
            msg = self.messages[idx]
            if msg.role == "assistant" and msg.tool_calls:
                answered = {m.tool_call_id for m in self.messages[idx + 1 :] if m.role == "tool"}
                for call in msg.tool_calls:
                    if call.id not in answered:
                        self._add_tool_result(call, ToolResult("Interrupted by the user before completion.", True))
                return
            if msg.role == "user":
                return


    def _local_estimate(self) -> int:
        try:
            return (tokens.count_text(self._system()) + tokens.count_tools(self.tool_specs())
                    + tokens.count_messages(self._messages_for_model(self.messages)))
        except Exception:
            return 0

    def _anchor(self) -> tuple[int, int] | None:
        reply = self._anchor_reply
        if self._anchor_tokens is None or reply is None or self._reported_for != self.provider.id:
            return None
        for i in range(len(self.messages) - 1, -1, -1):
            if self.messages[i] is reply:
                return self._anchor_tokens, i + 1
        return None

    def estimate_tokens(self) -> int:
        try:
            factor = self._calibration.factor(self.provider)
            anchor = self._anchor()
            if anchor:
                base, covered = anchor
                return base + round(tokens.count_messages(self._messages_for_model(self.messages[covered:])) * factor)
            return round(self._local_estimate() * factor)
        except Exception:
            return self._last_context_tokens

    def context_estimated(self) -> bool:
        return bool(self.messages) and not (self._reported_for == self.provider.id and self._reported_context is not None)

    def context_used(self) -> int | None:
        if not self.messages:
            return 0
        if not self.context_estimated():
            return self._reported_context
        return self.estimate_tokens()

    def known_context_window(self) -> int:
        return self.context_window()

    def exact_usage(self) -> Usage | None:
        return None if self.usage.estimated else self.usage

    def context_window(self) -> int:
        configured = self.provider.config.context_window or self.config.context_window
        if self.server_context and self.server_context < configured:
            return self.server_context
        return configured

    def _maybe_compact(self) -> None:
        if len(self.messages) > 2 and self.estimate_tokens() > self.context_window() * COMPACT_THRESHOLD:
            self.ui.info("Context is getting large; compacting conversation...")
            self.compact(continuing=True)

    # Replaces the whole history with one model written summary. Read state is cleared,
    # so files must be read again before they can be edited.
    def compact(self, continuing: bool = False) -> bool:
        if len(self.messages) < 2:
            return False
        if not continuing:
            self.cancel_event.clear()
        request = self.messages + [Message("user", COMPACT_PROMPT)]
        summary = ""
        self.ui.thinking()
        for event in self._stream_model(self._system(), self._messages_for_model(request), self.tool_specs()):
            self._check_cancel()
            if isinstance(event, StreamEnd):
                summary = event.message.content
                self.usage.add(event.usage)
        self.ui.end_text()
        if not summary.strip():
            raise ProviderError("Compaction failed: the model returned an empty summary")
        content = f"[This conversation was compacted. Summary of the earlier conversation:]\n\n{summary}"
        if self.ctx.todos:
            content += f"\n\nCurrent todo list (update it with todo_write):\n{format_todos(self.ctx.todos)}"
        if continuing:
            content += "\n\nContinue the current task from where you left off."
        self.messages = [Message("user", content)]
        self._last_context_tokens = 0
        self._reported_context = None
        self._anchor_tokens, self._anchor_reply = None, None
        self.ctx.read_state.clear()
        return True
