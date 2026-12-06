
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from rbhcode import __version__
from rbhcode.attachments import Attachment, AttachmentError, add_path, attachments_dir, store_image
from rbhcode.branding import BRAND, BUILT_BY
from rbhcode.provider_service import check_connection, discover_models
from rbhcode.models import ProviderError
from rbhcode.reasoning import model_effort_info
from rbhcode.server.runtime import DELTAS, BadRequest, Busy, Runtime
from rbhcode.server.theme import theme_css
from rbhcode.session import count_all_sessions

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MAX_UPLOAD = 32 * 1024 * 1024
MAX_WS_MESSAGE = 1024 * 1024
MAX_PENDING_UPLOADS = 64
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}

LOCKED_PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>RBH Code</title><link rel="stylesheet" href="/theme.css"><link rel="icon" href="/static/icon.svg">
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--text);
font:15px/1.6 system-ui,sans-serif}main{max-width:440px;padding:32px;text-align:center}
img{width:56px;height:56px}h1{font-size:20px;margin:16px 0 8px}p{color:var(--text-muted);margin:0 0 12px}
code{background:var(--surface-2);border:1px solid var(--border-2);border-radius:6px;padding:2px 7px;color:var(--accent-2)}</style>
<main><img src="/static/icon.svg" alt=""><h1>This page is locked</h1>
<p>Open the link that <code>rbhcode web</code> printed in your terminal. It contains the access token.</p>
<p>If the token changed, restart the command and use the new link.</p></main>"""


def same_secret(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode("utf-8", "surrogatepass"), b.encode("utf-8", "surrogatepass"))


def content_security_policy(host: str | None) -> str:
    sockets = f" ws://{host} wss://{host}" if host else ""
    return (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        f"font-src 'self'; connect-src 'self'{sockets}; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'; manifest-src 'self'"
    )


def safe_upload_name(raw: str) -> str:
    name = Path(unquote(raw or "")).name.strip()
    cleaned = re.sub(r"[^\w.\- ]", "_", name).lstrip(". ")[:120]
    return cleaned or "file"


class NoCacheStatic(StaticFiles):
    async def get_response(self, path: str, scope):  # type: ignore[override]
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _workspace_of(body: dict[str, Any] | None) -> str | None:
    value = (body or {}).get("workspace")
    return value if isinstance(value, str) and value else None


def create_app(runtime: Runtime, token: str, *, port: int, allow_hosts: set[str] | None = None) -> FastAPI:
    cookie_name = f"rbhcode_token_{port}"
    hosts = LOCAL_HOSTS | (allow_hosts or set())
    uploads: dict[str, Attachment] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        runtime.loop = asyncio.get_running_loop()
        yield
        runtime.cancel()

    app = FastAPI(title="RBH Code", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)


    def host_ok(host_header: str | None) -> bool:
        if not host_header:
            return False
        host = host_header.rsplit(":", 1)[0] if not host_header.startswith("[") else host_header.split("]")[0] + "]"
        return "*" in hosts or host in hosts or host_header in hosts

    # Blocks other websites from sending requests to this local server (CSRF). Browsers always send Origin on cross-site writes.
    def origin_ok(origin: str | None, host_header: str | None) -> bool:
        if not origin:
            # Not a browser cross-origin request (curl, tests).
            return True
        return urlparse(origin).netloc == host_header

    def authed(cookies: dict[str, str], headers: Any) -> bool:
        supplied = cookies.get(cookie_name, "")
        bearer = headers.get("authorization", "")
        if bearer.lower().startswith("bearer "):
            supplied = bearer[7:].strip()
        return bool(supplied) and same_secret(supplied, token)

    # Every request is checked in order: host header (blocks DNS rebinding), then login token for /api/, then origin for writes.
    # The token gives full command access, so it must never be weakened.
    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not host_ok(request.headers.get("host")):
            return PlainTextResponse("Forbidden host", status_code=403)
        path = request.url.path
        if path.startswith("/api/"):
            if not authed(request.cookies, request.headers):
                return JSONResponse({"error": "Not signed in. Open the link printed by `rbhcode web`."}, status_code=401)
            if request.method not in ("GET", "HEAD") and not origin_ok(request.headers.get("origin"),
                                                                       request.headers.get("host")):
                return JSONResponse({"error": "Cross-origin request refused."}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        response.headers.setdefault("Content-Security-Policy", content_security_policy(request.headers.get("host")))
        if path in ("/", "/index.html") or path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(Busy)
    async def _busy(_: Request, e: Busy):
        return JSONResponse({"error": str(e)}, status_code=409)

    @app.exception_handler(BadRequest)
    async def _bad(_: Request, e: BadRequest):
        return JSONResponse({"error": str(e)}, status_code=400)


    @app.get("/", include_in_schema=False)
    async def index(request: Request, access: str | None = Query(None, alias="token")):
        if access is not None:
            if not same_secret(access, token):
                return HTMLResponse(LOCKED_PAGE, status_code=401)
            response = RedirectResponse("/", status_code=303)
            response.set_cookie(cookie_name, token, httponly=True, samesite="strict", path="/",
                                max_age=60 * 60 * 24 * 30, secure=request.url.scheme == "https")
            return response
        if not authed(request.cookies, request.headers):
            return HTMLResponse(LOCKED_PAGE, status_code=401)
        return FileResponse(WEB_DIR / "index.html", media_type="text/html")

    @app.get("/theme.css", include_in_schema=False)
    async def theme():
        return PlainTextResponse(theme_css(), media_type="text/css", headers={"Cache-Control": "no-cache"})

    @app.get("/health", include_in_schema=False)
    async def health():
        return {"ok": True, "version": __version__}


    @app.get("/api/state")
    async def state():
        return {**runtime.state(), "brand": BRAND, "built_by": BUILT_BY}

    @app.post("/api/mode")
    async def set_mode(body: dict[str, Any]):
        runtime.set_mode(str(body.get("mode", "")))
        return runtime.state()

    @app.get("/api/models")
    async def models():
        return {"groups": runtime.model_choices(), "current": runtime.agent.provider.id}

    @app.post("/api/model")
    async def set_model(body: dict[str, Any]):
        model = await asyncio.to_thread(runtime.set_model, str(body.get("model", "")), bool(body.get("save")))
        return {"model": model}

    @app.get("/api/commands")
    async def commands():
        return {"commands": runtime.commands_list(), "modes": runtime.state()["modes"]}

    @app.get("/api/tools")
    async def tools():
        return {"tools": runtime.tools()}

    @app.get("/api/context")
    async def context_info():
        return runtime.context_info()

    @app.post("/api/context/probe")
    async def context_probe():
        return await asyncio.to_thread(runtime.probe_context)

    @app.put("/api/context")
    async def set_context(body: dict[str, Any]):
        from rbhcode.ctxwindow import parse_window

        raw = body.get("tokens")
        tokens = raw if isinstance(raw, int) and not isinstance(raw, bool) else parse_window(str(raw or ""))
        if tokens is None:
            raise BadRequest("Enter a size of at least 1000 tokens, like 48000 or 48k.")
        return await asyncio.to_thread(runtime.set_context_window, tokens)

    @app.post("/api/compact")
    async def compact():
        runtime.compact()
        return {"ok": True}

    @app.get("/api/effort")
    async def effort_info():
        return runtime.effort_info()

    @app.put("/api/effort")
    async def set_effort(body: dict[str, Any]):
        return await asyncio.to_thread(
            runtime.set_effort, str(body.get("effort") or ""), str(body.get("scope") or "model")
        )

    @app.get("/api/reasoning")
    async def reasoning_info(api_type: str = Query("openai", alias="type"), model: str = "",
                             provider: str = "", base_url: str = ""):
        return model_effort_info(api_type, model, provider_name=provider, base_url=base_url)

    @app.get("/api/skills")
    async def skills():
        return runtime.skills_info()

    @app.post("/api/skills/reload")
    async def skills_reload():
        return await asyncio.to_thread(runtime.skills_reload)

    @app.post("/api/skills")
    async def skills_create(body: dict[str, Any]):
        return await asyncio.to_thread(runtime.skills_create, str(body.get("name", "")), str(body.get("description", "")).strip())


    @app.get("/api/mcp")
    async def mcp():
        return runtime.mcp_info()

    @app.post("/api/mcp/reconnect")
    async def mcp_reconnect(body: dict[str, Any] | None = None):
        name = (body or {}).get("name")
        return await asyncio.to_thread(runtime.mcp_reconnect, str(name) if name else None)


    @app.get("/api/chats")
    async def chats():
        chats, everywhere = await asyncio.to_thread(lambda: (runtime.chats(), count_all_sessions()))
        return {"chats": chats, "everywhere": everywhere}

    @app.delete("/api/chats")
    async def clear_chats():
        return {"deleted": await asyncio.to_thread(runtime.clear_chats)}

    @app.post("/api/chats")
    async def new_chat():
        runtime.new_chat()
        return {"ok": True}

    @app.post("/api/chats/{chat_id}/open")
    async def open_chat(chat_id: str, body: dict[str, Any] | None = None):
        await asyncio.to_thread(runtime.open_chat, chat_id, _workspace_of(body))
        return {"ok": True}

    @app.patch("/api/chats/{chat_id}")
    async def rename_chat(chat_id: str, body: dict[str, Any]):
        runtime.rename_chat(chat_id, str(body.get("title", "")), _workspace_of(body))
        return {"ok": True}

    @app.delete("/api/chats/{chat_id}")
    async def delete_chat(chat_id: str, workspace: str | None = None):
        await asyncio.to_thread(runtime.delete_chat, chat_id, workspace or None)
        return {"ok": True}


    @app.get("/api/files")
    async def files(q: str = ""):
        return {"files": await asyncio.to_thread(runtime.search_files, q)}

    @app.get("/api/diff")
    async def diff():
        return await asyncio.to_thread(runtime.diff)

    @app.post("/api/undo")
    async def undo():
        restored = await asyncio.to_thread(runtime.undo)
        return {"restored": restored}

    @app.post("/api/attachments")
    async def upload(request: Request):
        try:
            length = int(request.headers.get("content-length") or 0)
        except ValueError:
            raise BadRequest("Invalid Content-Length header.")
        if length > MAX_UPLOAD:
            raise BadRequest("That file is too large to attach (limit 32 MB).")
        chunks: list[bytes] = []
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > MAX_UPLOAD:
                raise BadRequest("That file is too large to attach (limit 32 MB).")
            chunks.append(chunk)
        data = b"".join(chunks)
        name = safe_upload_name(request.headers.get("x-filename") or "pasted")

        def store() -> Attachment:
            try:
                try:
                    return store_image(data, name)
                except AttachmentError:
                    pass
                folder = attachments_dir() / "uploads" / uuid.uuid4().hex[:12]
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                target = folder / name
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                return add_path(target)
            except (AttachmentError, OSError) as e:
                raise BadRequest(str(e)) from e

        attachment = await asyncio.to_thread(store)
        attachment_id = uuid.uuid4().hex[:12]
        while len(uploads) >= MAX_PENDING_UPLOADS:
            uploads.pop(next(iter(uploads)))
        uploads[attachment_id] = attachment
        return {"id": attachment_id, "name": attachment.name, "kind": attachment.kind, "size": attachment.size,
                "describe": attachment.describe()}

    @app.get("/api/attachments/{attachment_id}")
    async def attachment_preview(attachment_id: str):
        att = uploads.get(attachment_id)
        if att is None or not att.is_image:
            return JSONResponse({"error": "Not found"}, status_code=404)
        return FileResponse(att.path, media_type=att.media_type)


    @app.get("/api/providers")
    async def providers():
        return {"providers": runtime.provider_list(), "presets": runtime.presets()}

    @app.put("/api/providers/{name}")
    async def save_provider(name: str, body: dict[str, Any]):
        return await asyncio.to_thread(runtime.save_provider, name, body)

    @app.delete("/api/providers/{name}")
    async def delete_provider(name: str):
        await asyncio.to_thread(runtime.remove_provider, name)
        return {"ok": True}

    @app.post("/api/providers/detect")
    async def detect(body: dict[str, Any]):
        pc = runtime.probe_config(body)
        try:
            found = await asyncio.to_thread(discover_models, pc)
        except ProviderError as e:
            raise BadRequest(str(e)) from e
        return {"models": found}

    @app.post("/api/providers/test")
    async def test_provider(body: dict[str, Any]):
        pc = runtime.probe_config(body)
        model = str(body.get("model") or "").strip()
        if not model:
            raise BadRequest("Choose a model to test.")
        result = await asyncio.to_thread(check_connection, pc, model)
        return {"ok": result.ok, "seconds": round(result.seconds, 2), "message": result.message}


    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        if not host_ok(websocket.headers.get("host")) or not authed(websocket.cookies, websocket.headers) \
                or not origin_ok(websocket.headers.get("origin"), websocket.headers.get("host")):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        client = runtime.attach(asyncio.get_running_loop())

        async def sender() -> None:
            while True:
                batch = [await client.queue.get()]
                while not client.queue.empty():
                    nxt = client.queue.get_nowait()
                    last = batch[-1]
                    if nxt["type"] in DELTAS and last["type"] == nxt["type"]:
                        batch[-1] = {**last, "text": last["text"] + nxt["text"]}
                    else:
                        batch.append(nxt)
                await websocket.send_text(json.dumps(batch))

        task = asyncio.create_task(sender())
        try:
            while True:
                raw = await websocket.receive_text()
                if len(raw) > MAX_WS_MESSAGE:
                    await websocket.close(code=1009)
                    return
                msg = json.loads(raw)
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("type")
                try:
                    if kind == "send":
                        ids = msg.get("attachments", [])
                        atts = [uploads.pop(i) for i in (ids if isinstance(ids, list) else [])
                                if isinstance(i, str) and i in uploads]
                        runtime.submit(str(msg.get("text", "")), atts)
                    elif kind == "cancel":
                        runtime.cancel()
                    elif kind == "approval":
                        runtime.resolve_approval(str(msg.get("id", "")), str(msg.get("decision", "deny")),
                                                 msg.get("feedback"))
                    elif kind == "answer":
                        answer = msg.get("answer")
                        runtime.resolve_answer(str(msg.get("id", "")), answer if isinstance(answer, str) else None)
                    elif kind == "ping":
                        client.queue.put_nowait({"type": "pong", "t": time.time()})
                except (Busy, BadRequest) as e:
                    client.queue.put_nowait({"type": "notice", "level": "warn", "message": str(e)})
        except WebSocketDisconnect:
            pass
        except (json.JSONDecodeError, RuntimeError):
            pass
        finally:
            runtime.detach(client)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                cur = asyncio.current_task()
                if not task.cancelled() or (cur is not None and cur.cancelling() > 0):
                    raise
            except (WebSocketDisconnect, RuntimeError):
                pass

    app.mount("/static", NoCacheStatic(directory=str(WEB_DIR)), name="static")
    return app
