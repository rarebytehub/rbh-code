
from __future__ import annotations

import asyncio
import shlex
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from rbhcode import __version__
from rbhcode.agent import Agent
from rbhcode.attachments import Attachment
from rbhcode.commands import COMMANDS, EXIT, CommandHandler, skill_commands
from rbhcode.ctxwindow import CONTEXT_PRESETS, format_window
from rbhcode.config import MODE_CYCLE, PERMISSION_MODES, ConfigError, ProviderConfig
from rbhcode.filesearch import FileIndex, fuzzy_score
from rbhcode.models import ProviderError, create_provider
from rbhcode.palette import MODE_HELP, MODE_STYLES, tool_label
from rbhcode.permissions import ApprovalRequest, Decision
from rbhcode.provider_service import ProviderService
from rbhcode.provider_store import ProviderStore
from rbhcode.reasoning import (
    AUTO,
    LEVELS,
    canonical_effort,
    model_effort_info,
    resolve_effort,
    support_for,
    updated_model_efforts,
)
from rbhcode.server.bridge import WebBridge
from rbhcode.server.serialize import clip, messages_to_json
from rbhcode.attachments import has_note
from rbhcode.session import (
    SessionStore, attach_notices, chat_exists, delete_chat_in, foreign_chat_note, list_all_sessions, rename_chat_in,
    stamp_turn,
)
from rbhcode.tools.base import Question, ToolError
from rbhcode.tools.git import git

MAX_REPLAY_EVENTS = 4000
DELTAS = ("text_delta", "thinking_delta")


class Busy(Exception):
    pass


class BadRequest(Exception):
    pass


@dataclass(eq=False)
class Client:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)


@dataclass
class PendingApproval:
    id: str
    event: threading.Event = field(default_factory=threading.Event)
    decision: Decision = Decision.DENY
    feedback: str | None = None


@dataclass
class PendingQuestion:
    id: str
    event: threading.Event = field(default_factory=threading.Event)
    answer: str | None = None


class Runtime:
    def __init__(self, agent: Agent, session: SessionStore, bridge: WebBridge):
        self.agent = agent
        self.session = session
        self.bridge = bridge
        bridge.attach(self)
        self.commands = CommandHandler(agent, bridge, session)
        self.providers = ProviderService(agent.config)
        self.files = FileIndex(agent.config.workspace)
        self.loop: asyncio.AbstractEventLoop | None = None

        self._lock = threading.RLock()
        self._clients: set[Client] = set()
        self._turn_events: list[dict[str, Any]] = []
        self._notices: list[dict[str, Any]] = []
        self._turn_base = 0
        self._approvals: dict[str, PendingApproval] = {}
        self._questions: dict[str, PendingQuestion] = {}
        self.busy = False
        self._stopped = False
        self._thread: threading.Thread | None = None
        self.warnings: list[str] = []
        if agent.mcp is not None:
            agent.mcp.on_change = self.broadcast_state


    def record_notice(self, level: str, message: str) -> None:
        with self._lock:
            self._notices.append({"level": level, "message": message, "at": len(self.agent.messages)})

    def emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            if self.busy:
                last = self._turn_events[-1] if self._turn_events else None
                if event["type"] in DELTAS and last is not None and last["type"] == event["type"]:
                    last["text"] += event["text"]
                else:
                    self._turn_events.append(dict(event))
                if len(self._turn_events) > MAX_REPLAY_EVENTS:
                    del self._turn_events[: len(self._turn_events) - MAX_REPLAY_EVENTS]
            clients = list(self._clients)
        for client in clients:
            client.loop.call_soon_threadsafe(self._put, client, event)

    def _put(self, client: Client, event: dict[str, Any]) -> None:
        if client.queue.qsize() > 20_000:
            self._clients.discard(client)
            client.queue.put_nowait({"type": "dropped"})
            return
        client.queue.put_nowait(event)

    def attach(self, loop: asyncio.AbstractEventLoop) -> Client:
        client = Client(loop)
        with self._lock:
            self._clients.add(client)
            client.queue.put_nowait(self._snapshot())
        return client

    def detach(self, client: Client) -> None:
        with self._lock:
            self._clients.discard(client)

    def _snapshot(self) -> dict[str, Any]:
        messages = self.agent.messages[: self._turn_base] if self.busy else self.agent.messages
        return {
            "type": "snapshot",
            "state": self.state(),
            "messages": messages_to_json(messages, self.agent.registry),
            "replay": list(self._turn_events) if self.busy else [],
            "now": int(time.time() * 1000),
        }

    def broadcast_snapshot(self) -> None:
        with self._lock:
            event = self._snapshot()
            clients = list(self._clients)
        for client in clients:
            client.loop.call_soon_threadsafe(self._put, client, event)

    def broadcast_state(self) -> None:
        self.emit({"type": "state", "state": self.state()})


    def state(self) -> dict[str, Any]:
        agent = self.agent
        todos = [{"content": t.content, "status": t.status} for t in agent.ctx.todos]
        return {
            "version": __version__,
            "workspace": str(agent.config.workspace),
            "workspace_name": agent.config.workspace.name or str(agent.config.workspace),
            "model": agent.provider.id,
            "mode": agent.permissions.mode,
            "modes": [{"name": m, "help": MODE_HELP.get(m, ""), "color": MODE_STYLES.get(m, "")} for m in PERMISSION_MODES],
            "mode_cycle": list(MODE_CYCLE),
            "busy": self.busy,
            "context": {"used": agent.context_used(), "window": agent.known_context_window(),
                        "estimated": agent.context_estimated()},
            "usage": ({"input": usage.input_tokens, "output": usage.output_tokens}
                      if (usage := agent.exact_usage()) is not None else None),
            "session": {"id": self.session.id, "title": self.session.title},
            "todos": todos,
            "web": agent.registry.get("web_search") is not None,
            "warnings": self.warnings,
            "mcp": self._mcp_summary(),
            "reasoning": agent.provider.effort_info(),
        }

    def _mcp_summary(self) -> dict[str, int] | None:
        configured = self.agent.config.mcp_servers
        if not configured:
            return None
        manager = self.agent.mcp
        statuses = [manager.servers[n].status if manager else "not started" for n in configured]
        return {"total": len(statuses), "ready": statuses.count("ready"), "failed": statuses.count("failed"),
                "starting": statuses.count("starting")}


    def mcp_info(self) -> dict[str, Any]:
        from rbhcode.config import user_config_file
        from rbhcode.mcp.manager import tool_name

        manager = self.agent.mcp
        servers = []
        for name, cfg in self.agent.config.mcp_servers.items():
            state = manager.servers.get(name) if manager else None
            client = state.client if state is not None and state.status == "ready" else None
            ready = client is not None
            servers.append({
                "name": name, "transport": cfg.transport, "enabled": cfg.enabled,
                "target": shlex.join([cfg.command, *cfg.args]) if cfg.command else cfg.url,
                "status": state.status if state is not None else "not started",
                "error": state.error if state is not None else "",
                "server": {"name": str(client.server_info.get("name") or ""),
                           "version": str(client.server_info.get("version") or "")} if ready else None,
                "protocol": client.protocol_version if ready else None,
                "tools": [{
                    "name": str(t.get("name", "")), "id": tool_name(name, str(t.get("name", ""))),
                    "description": str(t.get("description") or t.get("title") or "").strip(),
                    "read_only": isinstance(t.get("annotations"), dict) and bool(t["annotations"].get("readOnlyHint")),
                    "auto_approved": "*" in cfg.auto_approve or t.get("name") in cfg.auto_approve,
                } for t in (state.tools if ready else [])],
                "resources": len(state.resources) + len(state.templates) if ready else 0,
                "prompts": [{"name": str(p.get("name", "")), "description": str(p.get("description") or "").strip(),
                             "arguments": [str(a.get("name", "")) for a in p.get("arguments") or [] if isinstance(a, dict)]}
                            for p in (state.prompts if ready else [])],
            })
        return {"servers": servers, "started": manager is not None, "config_file": str(user_config_file())}

    def mcp_reconnect(self, name: str | None = None) -> dict[str, Any]:
        self._require_idle("reconnecting MCP servers")
        manager = self.agent.mcp
        if manager is None:
            raise BadRequest("MCP servers were not started for this session (--no-mcp, or none configured).")
        if name is not None:
            if name not in manager.servers:
                raise BadRequest(f"No MCP server named '{name}'.")
            if not manager.servers[name].config.enabled:
                raise BadRequest(f"{name} is turned off in the config (enabled = false).")
        manager.reconnect(name)
        return self.mcp_info()


    def submit(self, text: str, attachments: list[Attachment] | None = None) -> None:
        text = text.strip()
        attachments = attachments or []
        if not text and not attachments:
            raise BadRequest("Write a message first.")
        if text.lower() == "/clear-chats" and not attachments:
            self.clear_chats()
            return
        with self._lock:
            if self.busy:
                raise Busy("The agent is still working. Stop it first, or wait until it is done.")
            self.busy = True
            self._turn_events = []
            self._notices = []
            self._stopped = False
            self._turn_base = len(self.agent.messages)
            self.bridge.reset_calls()
        self._thread = threading.Thread(target=self._run_turn, args=(text, attachments), daemon=True, name="turn")
        self._thread.start()

    def _run_turn(self, text: str, attachments: list[Attachment]) -> None:
        names = [a.name for a in attachments]
        started = time.monotonic()
        task: dict[str, Any] | None = None
        try:
            self.emit({"type": "turn_start"})
            self.emit({"type": "user_message", "text": text, "attachments": names})
            self.broadcast_state()
            prompt: str | None = text
            reset = False
            if text.startswith("/") and not attachments:
                name = text[1:].split(" ", 1)[0].lower()
                result = self.commands.handle(text)
                prompt = result if isinstance(result, str) else None
                if result is EXIT:
                    self.bridge.info("This is the web version: close the browser tab to leave. The server keeps running in your terminal (Ctrl+C stops it).")
                reset = name == "new"
            if prompt is not None:
                self.session.ensure_title(text or (names[0] if names else ""))
                self.agent.run(prompt, attachments)
                seconds, stopped = time.monotonic() - started, self._stopped
                if stamp_turn(self.agent.messages, seconds, stopped):
                    task = {"seconds": round(seconds, 1), "stopped": stopped}
                with self._lock:
                    notices, self._notices = self._notices, []
                attach_notices(self.agent.messages, notices)
                try:
                    self.session.save(self.agent.messages, self.agent.provider.id)
                except OSError as e:
                    self.bridge.warn(f"Could not save the chat: {e}")
            if reset:
                self.agent.history.snapshots.clear()
                self.agent.history.turn = 0
        except Exception as e:
            self.bridge.error(f"{type(e).__name__}: {e}")
        finally:
            with self._lock:
                self.busy = False
                for pending in self._approvals.values():
                    pending.event.set()
                self._approvals.clear()
                for asked in self._questions.values():
                    asked.event.set()
                self._questions.clear()
            self.emit({"type": "turn_end", "error": self.agent.last_error, "task": task})
            self.broadcast_state()
            self.emit({"type": "chats_changed"})
            if text.startswith("/") and text[1:].split(" ", 1)[0].lower() == "new":
                self.broadcast_snapshot()

    def cancel(self) -> None:
        self._stopped = True
        self.agent.cancel()
        with self._lock:
            for pending in self._approvals.values():
                pending.event.set()
            for asked in self._questions.values():
                asked.event.set()

    def request_approval(self, request: ApprovalRequest) -> tuple[Decision, str | None]:
        pending = PendingApproval(uuid.uuid4().hex[:12])
        with self._lock:
            self._approvals[pending.id] = pending
        self.emit({
            "type": "approval_request", "id": pending.id,
            "tool": request.tool.name, "label": tool_label(request.tool.name),
            "summary": request.summary, "command": request.command,
            "preview": clip(request.preview) if request.preview else None,
            "dangerous": request.dangerous, "remember_label": request.remember_label,
        })
        while not pending.event.wait(0.5):
            if self.agent.cancel_event.is_set():
                break
        with self._lock:
            self._approvals.pop(pending.id, None)
        self.emit({"type": "approval_resolved", "id": pending.id, "decision": pending.decision.value})
        if self.agent.cancel_event.is_set() and pending.event.is_set() and pending.decision is Decision.DENY:
            return Decision.DENY, None
        return pending.decision, pending.feedback

    def request_answer(self, question: Question) -> str | None:
        pending = PendingQuestion(uuid.uuid4().hex[:12])
        with self._lock:
            self._questions[pending.id] = pending
        self.emit({
            "type": "question_request", "id": pending.id, "question": question.question,
            "reason": question.reason, "options": list(question.options),
        })
        while not pending.event.wait(0.5):
            if self.agent.cancel_event.is_set():
                break
        with self._lock:
            self._questions.pop(pending.id, None)
        answer = None if self.agent.cancel_event.is_set() else pending.answer
        self.emit({"type": "question_resolved", "id": pending.id, "answer": answer})
        return answer

    def resolve_answer(self, question_id: str, answer: str | None) -> bool:
        with self._lock:
            pending = self._questions.get(question_id)
        if pending is None:
            return False
        text = (answer or "").strip()
        pending.answer = text[:4000] or None
        pending.event.set()
        return True

    def resolve_approval(self, approval_id: str, decision: str, feedback: str | None = None) -> bool:
        with self._lock:
            pending = self._approvals.get(approval_id)
        if pending is None:
            return False
        try:
            pending.decision = Decision(decision)
        except ValueError:
            raise BadRequest(f"Unknown decision '{decision}'.")
        pending.feedback = (feedback or "").strip() or None
        pending.event.set()
        return True


    def _require_idle(self, what: str) -> None:
        if self.busy:
            raise Busy(f"Wait for the agent to finish (or stop it) before {what}.")

    def set_mode(self, mode: str) -> None:
        if mode not in PERMISSION_MODES:
            raise BadRequest(f"Unknown mode '{mode}'. Choose from: {', '.join(PERMISSION_MODES)}")
        self.agent.permissions.mode = mode
        self.agent.refresh_system_prompt()
        self.broadcast_state()

    def set_model(self, model: str, save: bool = False) -> str:
        self._require_idle("switching models")
        model = model.strip()
        if not model:
            raise BadRequest("Choose a model.")
        provider_name, _, name = model.partition("/")
        pc = self.agent.config.providers.get(provider_name)
        try:
            if pc is not None and name and name != pc.default_model and name not in pc.models \
                    and not (pc.requires_key and not pc.resolve_api_key()):
                try:
                    self.providers.add_model(provider_name, name)
                except Exception:
                    pass
            provider = create_provider(model, self.agent.config)
            if save:
                ProviderStore().set_default_model(provider.id)
        except (ConfigError, ProviderError, OSError) as e:
            raise BadRequest(str(e)) from e
        self.agent.provider.close()
        self.agent.provider = provider
        self.broadcast_state()
        return provider.id

    def effort_info(self) -> dict[str, Any]:
        provider = self.agent.provider
        info = provider.effort_info()
        pc = provider.config
        info.update({
            "model": provider.id,
            "provider": pc.name,
            "provider_effort": pc.reasoning_effort or "",
            "model_effort": pc.model_efforts.get(provider.id) or pc.model_efforts.get(provider.model) or "",
            "global_effort": self.agent.config.reasoning_effort,
        })
        return info

    def set_effort(self, effort: str, scope: str = "model") -> dict[str, Any]:
        self._require_idle("changing reasoning effort")
        provider = self.agent.provider
        pc = provider.config
        try:
            choice = canonical_effort(effort)
        except ValueError:
            raise BadRequest(f"Unknown reasoning effort '{effort}'. Choose auto or {', '.join(LEVELS)}.") from None
        choice = choice or AUTO
        if scope == "provider":
            saved = choice
            try:
                pc = self.providers.save(pc.name, {"reasoning_effort": saved})
                stored = True
            except (ConfigError, OSError):
                pc.reasoning_effort = saved or None
                stored = False
            self._refresh_active_provider(pc.name)
            self.broadcast_state()
            return {**self.effort_info(), "saved": stored}
        support = support_for(pc.type, provider.model, provider_name=pc.name, base_url=pc.base_url)
        effective = None if choice == AUTO else resolve_effort(choice, support)
        if choice != AUTO and effective is None:
            raise BadRequest(f"{provider.id} has no reasoning effort setting.")
        overrides = updated_model_efforts(
            pc.model_efforts, provider.model, choice, effective, provider_name=pc.name,
            provider_effort=pc.reasoning_effort, global_effort=self.agent.config.reasoning_effort)
        stored = True
        try:
            if overrides != pc.model_efforts:
                pc = self.providers.save(pc.name, {"model_efforts": overrides})
        except (ConfigError, OSError):
            pc.model_efforts = overrides
            stored = False
        self._refresh_active_provider(pc.name)
        self.broadcast_state()
        return {**self.effort_info(), "saved": stored}

    def chats(self) -> list[dict[str, Any]]:
        home = str(self.agent.config.workspace)
        cur_ws, cur_id = self.session.chat_workspace, self.session.id
        return [{
            "id": s.id, "title": s.title, "updated": s.updated, "model": s.model,
            "workspace": s.workspace,
            "workspace_name": s.workspace_name,
            "folder": s.folder,
            "here": s.workspace == home,
            "current": s.workspace == cur_ws and s.id == cur_id,
        } for s in list_all_sessions()]

    def _show_chat(self, messages: list | None) -> None:
        agent = self.agent
        agent.reset()
        if messages:
            agent.messages = messages
            agent.restore_todos()
            agent.restore_context()
        agent.pending_notes.clear()
        agent.history.snapshots.clear()
        agent.history.turn = 0
        self.bridge.reset_calls()
        self.broadcast_snapshot()
        self.emit({"type": "chats_changed"})

    def new_chat(self) -> None:
        self._require_idle("starting a new chat")
        self.session.new()
        self._show_chat(None)

    def _workspace_arg(self, workspace: str | None) -> str:
        return str(workspace) if workspace else str(self.agent.config.workspace)

    def _is_current(self, session_id: str, ws: str) -> bool:
        return session_id == self.session.id and ws == self.session.chat_workspace

    def open_chat(self, session_id: str, workspace: str | None = None) -> None:
        self._require_idle("opening another chat")
        ws = self._workspace_arg(workspace)
        if self._is_current(session_id, ws):
            return
        messages = self.session.open(session_id, ws) if chat_exists(ws, session_id) else None
        if messages is None:
            raise BadRequest("That chat no longer exists or could not be read.")
        self._show_chat(messages)
        if self.session.foreign:
            note = foreign_chat_note(ws, str(self.agent.config.workspace))
            if not has_note(self.agent.messages, note):
                self.agent.pending_notes.append(note)

    def rename_chat(self, session_id: str, title: str, workspace: str | None = None) -> None:
        ws = self._workspace_arg(workspace)
        if self._is_current(session_id, ws):
            ok = self.session.rename(session_id, title)
        else:
            ok = chat_exists(ws, session_id) and rename_chat_in(ws, session_id, title)
        if not ok:
            raise BadRequest("The chat could not be renamed.")
        self.broadcast_state()
        self.emit({"type": "chats_changed"})

    def delete_chat(self, session_id: str, workspace: str | None = None) -> None:
        ws = self._workspace_arg(workspace)
        if not self._is_current(session_id, ws):
            if not delete_chat_in(ws, session_id):
                raise BadRequest("That chat no longer exists.")
            self.emit({"type": "chats_changed"})
            return
        if self.busy:
            raise Busy("This chat is running. Stop it first.")
        if not delete_chat_in(ws, session_id):
            raise BadRequest("That chat no longer exists.")
        self.session.new()
        self._show_chat(None)

    def clear_chats(self) -> int:
        self._require_idle("clearing chats")
        try:
            deleted = self.session.delete_all()
        except OSError as e:
            raise BadRequest(str(e)) from e
        self._show_chat(None)
        return deleted


    def search_files(self, query: str, limit: int = 12) -> list[dict[str, str]]:
        scored = [(s, f) for f in self.files.files() if (s := fuzzy_score(query, f)) is not None]
        scored.sort(key=lambda t: (-t[0], len(t[1])))
        return [{"path": f} for _, f in scored[:limit]]

    def commands_list(self) -> list[dict[str, str]]:
        cmds = [c for c in COMMANDS if c.name not in ("exit", "chats")]
        out = [{"name": c.name, "args": c.args, "description": c.description, "skill": False} for c in cmds]
        if self.agent.config.skills:
            out += [{"name": c.name, "args": c.args, "description": c.description, "skill": True}
                    for c in skill_commands(self.agent.config.workspace)]
        return out

    def diff(self) -> dict[str, Any]:
        ctx = self.agent.ctx
        try:
            stat = git(ctx, "diff", "HEAD", "--stat")
            diff = git(ctx, "diff", "HEAD", "--no-ext-diff")
            return {"source": "git", "stat": stat, "diff": clip(diff, 400_000)}
        except ToolError as e:
            if "not a git repository" not in str(e).lower():
                raise BadRequest(str(e)) from e
        stat, diff = self.agent.history.session_diff(ctx.rel)
        return {"source": "session", "stat": stat, "diff": clip(diff, 400_000)}

    def undo(self) -> list[str]:
        self._require_idle("undoing")
        agent = self.agent
        restored = agent.history.undo_last()
        names = []
        for path in restored:
            agent.ctx.read_state.pop(path, None)
            names.append(agent.ctx.rel(path))
        if restored:
            agent.pending_notes.append(
                f"[Note: the user reverted your most recent file changes to: {', '.join(names)}. "
                "Re-read files before editing.]"
            )
        return names

    def provider_json(self, pc: ProviderConfig) -> dict[str, Any]:
        effort = model_effort_info(
            pc.type, pc.default_model or "", provider_name=pc.name, base_url=pc.base_url,
            provider_effort=pc.reasoning_effort, model_efforts=pc.model_efforts,
            global_effort=self.agent.config.reasoning_effort,
        )
        return {
            "name": pc.name, "type": pc.type, "base_url": pc.base_url,
            "api_key_env": pc.api_key_env or "", "has_key": bool(pc.resolve_api_key()),
            "key_stored": bool(pc.api_key), "requires_key": pc.requires_key,
            "auth": pc.auth_status(), "default_model": pc.default_model or "", "models": list(pc.models),
            "context_window": pc.context_window, "builtin": pc.builtin,
            "origin": self.providers.origin(pc.name), "removable": self.providers.can_remove(pc.name),
            "current": self.agent.provider.id.split("/", 1)[0] == pc.name,
            "reasoning_effort": pc.reasoning_effort or "",
            "model_efforts": dict(pc.model_efforts),
            "effort_levels": effort["levels"], "effort_default": effort["default"],
            "effort_default_note": effort["default_text"],
        }

    def provider_list(self) -> list[dict[str, Any]]:
        return [self.provider_json(pc) for pc in self.agent.config.providers.values()]

    def model_choices(self) -> list[dict[str, Any]]:
        groups = []
        for pc in self.agent.config.providers.values():
            names = [pc.default_model] if pc.default_model else []
            names += [m for m in pc.models if m not in names]
            models = [f"{pc.name}/{m}" for m in names]
            info = {
                full: model_effort_info(
                    pc.type, model, provider_name=pc.name, base_url=pc.base_url,
                    provider_effort=pc.reasoning_effort, model_efforts=pc.model_efforts,
                    global_effort=self.agent.config.reasoning_effort,
                ) for full, model in zip(models, names)
            }
            groups.append({
                "provider": pc.name, "type": pc.type, "ready": not pc.requires_key or bool(pc.resolve_api_key()),
                "auth": pc.auth_status(), "models": models, "info": info,
            })
        return groups

    def save_provider(self, name: str, body: dict[str, Any]) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        for key in ("type", "base_url", "api_key_env", "default_model"):
            if key in body:
                fields[key] = str(body[key] or "").strip()
        if "reasoning_effort" in body:
            fields["reasoning_effort"] = str(body["reasoning_effort"] or "").strip()
        if isinstance(body.get("model_efforts"), dict):
            fields["model_efforts"] = {
                str(model).strip(): str(effort).strip()
                for model, effort in body["model_efforts"].items() if str(model).strip()
            }
        if isinstance(body.get("models"), list):
            fields["models"] = [str(m).strip() for m in body["models"] if str(m).strip()]
        if body.get("context_window") not in (None, ""):
            try:
                fields["context_window"] = int(body["context_window"])
            except (TypeError, ValueError):
                raise BadRequest("Context window must be a whole number.")
        key = str(body.get("api_key") or "").strip()
        if key:
            fields["api_key"] = key
        elif body.get("clear_key"):
            fields["api_key"] = ""
        try:
            pc = self.providers.save(name, fields)
        except (ConfigError, OSError) as e:
            raise BadRequest(str(e)) from e
        self._refresh_active_provider(name)
        self.broadcast_state()
        return self.provider_json(pc)

    def _refresh_active_provider(self, name: str | None = None) -> None:
        current = self.agent.provider
        if name is not None and current.id.split("/", 1)[0] != name:
            return
        if self.busy:
            return
        try:
            provider = create_provider(current.id, self.agent.config)
        except (ConfigError, ProviderError, OSError):
            return
        current.close()
        self.agent.provider = provider

    def remove_provider(self, name: str) -> None:
        if not self.providers.can_remove(name):
            raise BadRequest("Built-in providers can't be removed, only changed.")
        if self.agent.provider.id.split("/", 1)[0] == name:
            raise BadRequest("This provider is in use. Switch to another model first.")
        self.providers.remove(name)

    def probe_config(self, body: dict[str, Any]) -> ProviderConfig:
        from rbhcode.provider_service import normalize_base_url

        name = str(body.get("name") or "probe")
        existing = self.agent.config.providers.get(name)
        api_type = str(body.get("type") or "openai")
        try:
            base_url = normalize_base_url(str(body.get("base_url") or "").strip(), api_type)
        except ConfigError as e:
            raise BadRequest(str(e)) from e
        if not base_url:
            raise BadRequest("Enter the server URL first.")
        same_server = existing is not None and normalize_base_url(existing.base_url, existing.type) == base_url
        typed_key = str(body.get("api_key") or "").strip()
        env_name = str(body.get("api_key_env") or "").strip() or None
        effort = str(body.get("reasoning_effort") or "").strip()
        effort_value = (effort or None) if "reasoning_effort" in body else (
            existing.reasoning_effort if same_server and existing else None)
        try:
            pc = ProviderConfig(
                name=name, type=api_type, base_url=base_url,
                api_key_env=env_name if same_server or not existing else None,
                api_key=typed_key or (existing.api_key if same_server and existing else None),
                timeout=existing.timeout if existing else 60.0,
                headers=dict(existing.headers) if same_server and existing else {},
                extra_body=dict(existing.extra_body) if same_server and existing else {},
                reasoning_effort=effort_value,
                model_efforts=dict(existing.model_efforts) if same_server and existing else {},
            )
        except ConfigError as e:
            raise BadRequest(str(e)) from e
        return pc

    def presets(self) -> list[dict[str, Any]]:
        from rbhcode.provider_presets import PRESETS

        return [{"key": p.key, "label": p.label, "blurb": p.blurb, "name": p.name, "type": p.type,
                 "base_url": p.base_url, "key_env": p.key_env, "local": p.local} for p in PRESETS]

    def tools(self) -> list[dict[str, Any]]:
        return [{"name": t.name, "label": tool_label(t.name), "permission": getattr(t.permission, "value", ""),
                 "description": (getattr(t, "description", "") or "").strip().split("\n\n")[0].replace("\n", " ")[:300]}
                for t in self.agent.registry.all()]


    def context_info(self) -> dict[str, Any]:
        agent = self.agent
        configured = agent.provider.config.context_window or agent.config.context_window
        return {
            "configured": configured, "window": agent.known_context_window(), "used": agent.context_used(),
            "estimated": agent.context_estimated(),
            "server_limit": agent.server_context, "presets": CONTEXT_PRESETS, "provider": agent.provider.id,
            "label": format_window(configured),
        }

    def probe_context(self) -> dict[str, Any]:
        agent, provider = self.agent, self.agent.provider
        found = provider.detect_context_window(deep=True)
        if agent.provider is provider:
            agent.server_context, agent._server_context_for = found, provider.id
            self.broadcast_state()
        return {"server_limit": found}

    def set_context_window(self, tokens: int) -> dict[str, Any]:
        self._require_idle("changing the context window")
        if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens < 1000:
            raise BadRequest("Enter a size of at least 1000 tokens, like 48000 or 48k.")
        pc = self.agent.provider.config
        saved = True
        try:
            self.providers.save(pc.name, {"context_window": tokens})
        except Exception:
            saved = False
        pc.context_window = tokens
        self.broadcast_state()
        return {**self.context_info(), "saved": saved}

    def compact(self) -> None:
        self.submit("/compact")


    def skills_info(self) -> dict[str, Any]:
        from rbhcode.skills import discover_skills

        if not self.agent.config.skills:
            return {"enabled": False, "skills": [], "warnings": []}
        found = discover_skills(self.agent.config.workspace)
        return {"enabled": True, "warnings": list(found.warnings), "skills": [
            {"name": s.name, "description": s.description, "hint": s.argument_hint, "source": s.source,
             "runnable": s.user_invocable, "automatic": s.model_invocable, "path": str(s.path)} for s in found]}

    def skills_reload(self) -> dict[str, Any]:
        self.agent.refresh_system_prompt()
        return self.skills_info()

    def skills_create(self, name: str, description: str) -> dict[str, Any]:
        from rbhcode.skills import create_skill

        try:
            path = create_skill(self.agent.config.workspace, name, description)
        except ValueError as e:
            raise BadRequest(str(e)) from e
        self.agent.refresh_system_prompt()
        return {**self.skills_info(), "created": str(path)}

    def close(self) -> None:
        self.cancel()
        self.agent.provider.close()
        self.agent.shutdown()
