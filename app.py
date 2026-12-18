"""Clodo PT — FastAPI local web server, SQLite persistence & SSE streaming API.

Designed to run both locally on Windows and 24/7 on a 1 GB RAM Linux VM
(Google Cloud Free Tier e2-micro) with `--workers 1` and Tailscale Serve.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import sqlite3
import string
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, AsyncGenerator, Iterator, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from orchestrator import (
    MODEL_PROFILES,
    Orchestrator,
    get_git_diff,
    get_git_info,
    get_tailscale_info,
    inspect_cli,
    validate_cwd,
)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
DB_FILE = DATA_DIR / "clodo_pt.db"
QUOTA_FILE = DATA_DIR / "quota_state.json"
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

app = FastAPI(title="Clodo PT", version="1.2.0")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

orchestrator = Orchestrator(quota_state_path=QUOTA_FILE)

# 30-second cache for CLI & Tailscale inspection (avoids spawning binaries on every click)
_STATUS_CACHE_TTL = 30.0
_status_cache: dict[str, Any] = {"ts": 0.0, "clis": None, "tailscale": None}


# ---------------------------------------------------------------------------
# Multi-Device Real-Time Sync Hub (PC <-> Phone SSE Broadcast)
# ---------------------------------------------------------------------------


class SyncHub:
    """Broadcasts live conversation & streaming events to all connected clients."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._active_runs: dict[str, dict[str, Any]] = {}

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=400)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def publish(self, event: dict[str, Any]) -> None:
        conv_id = event.get("conversation_id")
        etype = event.get("type")
        if conv_id:
            if etype == "sync_run_start":
                self._active_runs[conv_id] = {
                    "run_id": event.get("run_id"),
                    "plan": None,
                    "text": "",
                    "model": "gemini-4-neon",
                    "status": "Initialisation…",
                }
            elif conv_id in self._active_runs:
                run = self._active_runs[conv_id]
                if etype == "plan":
                    run["plan"] = event.get("plan")
                elif etype == "status":
                    run["model"] = event.get("model") or run["model"]
                    run["status"] = event.get("message") or ""
                elif etype == "step_start":
                    run["model"] = event.get("model") or run["model"]
                    run["status"] = f"Step {event.get('step_id')}: {event.get('title')}"
                elif etype == "token":
                    run["text"] += str(event.get("content") or "")
                elif etype in ("done", "error", "cancelled", "plan_review"):
                    self._active_runs.pop(conv_id, None)

        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def get_active_run(self, conv_id: str) -> Optional[dict[str, Any]]:
        run = self._active_runs.get(conv_id)
        return dict(run) if run else None


sync_hub = SyncHub()


# ---------------------------------------------------------------------------
# Lightweight SQLite Conversation Store (zero external DB footprint)
# ---------------------------------------------------------------------------


class SQLiteConversationStore:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = asyncio.Lock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    cwd TEXT NOT NULL,
                    agy_session_id TEXT,
                    claude_session_id TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    plan_json TEXT,
                    models_json TEXT,
                    attachments_json TEXT,
                    timestamp REAL NOT NULL,
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_messages_conv_ts
                    ON messages(conversation_id, timestamp);
                """
            )
            # Safe migration for existing SQLite databases created before attachments support
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(messages)").fetchall()
            }
            if "attachments_json" not in cols:
                conn.execute("ALTER TABLE messages ADD COLUMN attachments_json TEXT;")
            conv_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(conversations)").fetchall()
            }
            if "agy_session_id" not in conv_cols:
                conn.execute("ALTER TABLE conversations ADD COLUMN agy_session_id TEXT;")
            if "claude_session_id" not in conv_cols:
                conn.execute("ALTER TABLE conversations ADD COLUMN claude_session_id TEXT;")

    def list_summaries(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.title, c.cwd, c.created_at, c.updated_at,
                       COUNT(m.id) AS message_count
                FROM conversations c
                LEFT JOIN messages m ON m.conversation_id = c.id
                GROUP BY c.id
                ORDER BY c.updated_at DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def get(self, conv_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            conv_row = conn.execute(
                """
                SELECT id, title, cwd, agy_session_id, claude_session_id, created_at, updated_at
                FROM conversations WHERE id = ?
                """,
                (conv_id,),
            ).fetchone()
            if not conv_row:
                return None
            msg_rows = conn.execute(
                """
                SELECT id, role, content, plan_json, models_json, attachments_json, timestamp
                FROM messages
                WHERE conversation_id = ?
                ORDER BY timestamp ASC, rowid ASC
                """,
                (conv_id,),
            ).fetchall()

        messages: list[dict[str, Any]] = []
        for row in msg_rows:
            item: dict[str, Any] = {
                "id": row["id"],
                "role": row["role"],
                "content": row["content"],
                "timestamp": row["timestamp"],
            }
            if row["plan_json"]:
                try:
                    item["plan"] = json.loads(row["plan_json"])
                except json.JSONDecodeError:
                    item["plan"] = None
            if row["models_json"]:
                try:
                    item["models_used"] = json.loads(row["models_json"])
                except json.JSONDecodeError:
                    item["models_used"] = []
            if row["attachments_json"]:
                try:
                    item["attachments"] = json.loads(row["attachments_json"])
                except json.JSONDecodeError:
                    item["attachments"] = []
            messages.append(item)

        conv = dict(conv_row)
        conv["messages"] = messages
        return conv

    async def create(self, cwd: str, title: str = "Nouvelle session") -> dict[str, Any]:
        async with self._lock:
            now = time.time()
            conv_id = uuid.uuid4().hex[:12]
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO conversations (id, title, cwd, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (conv_id, title, cwd, now, now),
                )
            return {
                "id": conv_id,
                "title": title,
                "cwd": cwd,
                "created_at": now,
                "updated_at": now,
                "messages": [],
            }

    async def update(
        self,
        conv_id: str,
        *,
        title: Optional[str] = None,
        cwd: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        async with self._lock:
            existing = self.get(conv_id)
            if not existing:
                return None
            new_title = title.strip() if (title is not None and title.strip()) else existing["title"]
            new_cwd = cwd if cwd is not None else existing["cwd"]
            now = time.time()
            with self._connect() as conn:
                conn.execute(
                    "UPDATE conversations SET title = ?, cwd = ?, updated_at = ? WHERE id = ?",
                    (new_title, new_cwd, now, conv_id),
                )
            return self.get(conv_id)

    async def append_message(self, conv_id: str, message: dict[str, Any]) -> None:
        async with self._lock:
            now = float(message.get("timestamp") or time.time())
            plan_json = (
                json.dumps(message["plan"], ensure_ascii=False)
                if message.get("plan") is not None
                else None
            )
            models_json = (
                json.dumps(message["models_used"], ensure_ascii=False)
                if message.get("models_used") is not None
                else None
            )
            attachments_json = (
                json.dumps(message["attachments"], ensure_ascii=False)
                if message.get("attachments")
                else None
            )
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT title FROM conversations WHERE id = ?", (conv_id,)
                ).fetchone()
                if not row:
                    return
                conn.execute(
                    """
                    INSERT INTO messages (id, conversation_id, role, content, plan_json, models_json, attachments_json, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        message["id"],
                        conv_id,
                        message["role"],
                        message["content"],
                        plan_json,
                        models_json,
                        attachments_json,
                        now,
                    ),
                )
                new_title = row["title"]
                if message.get("role") == "user" and new_title in (
                    "Nouvelle session",
                    "Nouvelle conversation",
                ):
                    first_line = str(message.get("content", "")).strip().splitlines()[0]
                    new_title = (first_line[:52] + "…") if len(first_line) > 52 else first_line
                conn.execute(
                    "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                    (new_title, now, conv_id),
                )

    async def update_sessions(
        self,
        conv_id: str,
        *,
        agy_session_id: Optional[str] = None,
        claude_session_id: Optional[str] = None,
    ) -> None:
        async with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE conversations
                    SET agy_session_id = COALESCE(?, agy_session_id),
                        claude_session_id = COALESCE(?, claude_session_id)
                    WHERE id = ?
                    """,
                    (agy_session_id, claude_session_id, conv_id),
                )

    async def delete(self, conv_id: str) -> bool:
        async with self._lock:
            with self._connect() as conn:
                cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
                return cur.rowcount > 0


store = SQLiteConversationStore(DB_FILE)


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------


class CreateConversationRequest(BaseModel):
    cwd: str = Field(default_factory=lambda: str(BASE_DIR))
    title: str = "Nouvelle session"


class UpdateConversationRequest(BaseModel):
    title: Optional[str] = None
    cwd: Optional[str] = None


class ValidateCwdRequest(BaseModel):
    cwd: str


class UploadFileRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=255)
    content_base64: str = Field(..., min_length=1)
    mime_type: str = "application/octet-stream"


class ChatStreamRequest(BaseModel):
    conversation_id: Optional[str] = None
    client_id: Optional[str] = None
    message: str = Field(..., min_length=1)
    cwd: str = Field(default_factory=lambda: str(BASE_DIR))
    routing_mode: str = Field(
        default="auto_fast",
        pattern="^(auto|auto_fast|auto_neon|neon|hydrogen|opus|strict_neon|strict_hydrogen|strict_opus)$",
    )
    effort: str = Field(
        default="auto",
        pattern="^(auto|low|medium|high|max)$",
    )
    auto_escalate: bool = True
    plan_only: bool = False
    attachments: list[dict[str, Any]] = Field(default_factory=list)


class ExecutePlanRequest(BaseModel):
    conversation_id: str
    client_id: Optional[str] = None
    cwd: str = Field(default_factory=lambda: str(BASE_DIR))
    plan: dict[str, Any]
    routing_mode: str = Field(
        default="auto_fast",
        pattern="^(auto|auto_fast|auto_neon|neon|hydrogen|opus|strict_neon|strict_hydrogen|strict_opus)$",
    )
    effort: str = Field(
        default="auto",
        pattern="^(auto|low|medium|high|max)$",
    )
    auto_escalate: bool = True


# ---------------------------------------------------------------------------
# Routes — UI & Health
# ---------------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "default_cwd": str(BASE_DIR),
        },
    )


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "busy": orchestrator.is_busy}


@app.get("/api/events")
async def api_events(request: Request) -> StreamingResponse:
    """Global SSE channel synchronizing conversations & live streaming across PC and mobile."""
    queue = sync_hub.subscribe()

    async def stream() -> AsyncGenerator[str, None]:
        try:
            yield 'data: {"type":"sync_connected"}\n\n'
            while True:
                if await request.is_disconnected():
                    break
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            sync_hub.unsubscribe(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Routes — CLI & Workspace Status (Strictly Sequential for 1 GB RAM)
# ---------------------------------------------------------------------------


@app.get("/api/status")
async def api_status(
    cwd: Optional[str] = Query(default=None),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    target_cwd = cwd or str(BASE_DIR)
    now = time.monotonic()
    if refresh or _status_cache["clis"] is None or (now - _status_cache["ts"]) > _STATUS_CACHE_TTL:
        # Run sequentially to keep peak RAM low on 1 GB e2-micro VMs
        agy_status = await asyncio.to_thread(inspect_cli, "agy")
        claude_status = await asyncio.to_thread(inspect_cli, "claude")
        tailscale_info = await asyncio.to_thread(get_tailscale_info)
        _status_cache["clis"] = {"agy": agy_status, "claude": claude_status}
        _status_cache["tailscale"] = tailscale_info
        _status_cache["ts"] = now

    git_info = await asyncio.to_thread(get_git_info, target_cwd)
    return {
        "clis": _status_cache["clis"],
        "tailscale": _status_cache["tailscale"],
        "quotas": orchestrator.quotas.snapshot(),
        "models": MODEL_PROFILES,
        "default_cwd": str(BASE_DIR),
        "git": git_info,
        "busy": orchestrator.is_busy,
    }


# ---------------------------------------------------------------------------
# Routes — File & Image Attachments
# ---------------------------------------------------------------------------


@app.post("/api/upload")
async def api_upload(payload: UploadFileRequest) -> dict[str, Any]:
    raw_b64 = payload.content_base64
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        data = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Contenu base64 invalide.") from exc

    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Fichier trop volumineux (max 15 Mo).")

    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    att_id = uuid.uuid4().hex[:10]
    clean_name = SAFE_FILENAME_RE.sub("_", Path(payload.filename).name).strip("._") or "file"
    stored_name = f"{att_id}_{clean_name}"
    dest = (UPLOADS_DIR / stored_name).resolve()
    if dest.parent != UPLOADS_DIR.resolve():
        raise HTTPException(status_code=400, detail="Nom de fichier invalide.")

    dest.write_bytes(data)
    return {
        "attachment": {
            "id": att_id,
            "name": Path(payload.filename).name,
            "stored_name": stored_name,
            "path": str(dest),
            "url": f"/api/uploads/{stored_name}",
            "mime_type": payload.mime_type,
            "size": len(data),
        }
    }


@app.get("/api/uploads/{stored_name}")
async def api_get_upload(stored_name: str) -> FileResponse:
    if "/" in stored_name or "\\" in stored_name or ".." in stored_name:
        raise HTTPException(status_code=400, detail="Nom de fichier invalide.")
    target = (UPLOADS_DIR / stored_name).resolve()
    if not target.is_file() or target.parent != UPLOADS_DIR.resolve():
        raise HTTPException(status_code=404, detail="Pièce jointe introuvable.")
    return FileResponse(path=str(target))


@app.post("/api/cwd/validate")
async def api_validate_cwd(payload: ValidateCwdRequest) -> dict[str, Any]:
    try:
        resolved = validate_cwd(payload.cwd)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    git_info = await asyncio.to_thread(get_git_info, str(resolved))
    return {
        "valid": True,
        "cwd": str(resolved),
        "name": resolved.name or str(resolved),
        "git": git_info,
    }


@app.get("/api/cwd/browse")
async def api_browse_cwd(path: Optional[str] = Query(default=None)) -> dict[str, Any]:
    """List subdirectories so the user can pick a project directory in the UI."""
    if not path:
        if os.name == "nt":
            drives = [
                {"name": f"{letter}:\\", "path": f"{letter}:\\"}
                for letter in string.ascii_uppercase
                if Path(f"{letter}:\\").exists()
            ]
            return {"current": "", "parent": None, "directories": drives}
        path = str(Path.home())

    try:
        current = validate_cwd(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    dirs: list[dict[str, str]] = []
    try:
        for entry in sorted(current.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_dir() and not entry.name.startswith("."):
                dirs.append({"name": entry.name, "path": str(entry)})
    except PermissionError:
        pass

    parent = str(current.parent) if current.parent != current else ""
    return {
        "current": str(current),
        "parent": parent,
        "directories": dirs[:120],
    }


@app.get("/api/git/diff")
async def api_git_diff(cwd: str = Query(...)) -> dict[str, Any]:
    try:
        validate_cwd(cwd)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await asyncio.to_thread(get_git_diff, cwd)


# ---------------------------------------------------------------------------
# Routes — Conversations
# ---------------------------------------------------------------------------


@app.get("/api/conversations")
async def list_conversations() -> dict[str, Any]:
    return {"conversations": store.list_summaries()}


@app.post("/api/conversations")
async def create_conversation(payload: CreateConversationRequest) -> dict[str, Any]:
    try:
        resolved = validate_cwd(payload.cwd)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    conv = await store.create(cwd=str(resolved), title=payload.title)
    return {"conversation": conv}


@app.get("/api/conversations/{conv_id}")
async def get_conversation(conv_id: str) -> dict[str, Any]:
    conv = store.get(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation introuvable")
    return {
        "conversation": conv,
        "active_run": sync_hub.get_active_run(conv_id),
    }


@app.patch("/api/conversations/{conv_id}")
async def update_conversation(
    conv_id: str, payload: UpdateConversationRequest
) -> dict[str, Any]:
    resolved_cwd: Optional[str] = None
    if payload.cwd is not None:
        try:
            resolved_cwd = str(validate_cwd(payload.cwd))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    conv = await store.update(conv_id, title=payload.title, cwd=resolved_cwd)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation introuvable")
    return {"conversation": conv}


@app.delete("/api/conversations/{conv_id}")
async def delete_conversation(conv_id: str) -> dict[str, Any]:
    ok = await store.delete(conv_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Conversation introuvable")
    sync_hub.publish({"type": "sync_conversations_changed", "conversation_id": conv_id})
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Routes — Chat Streaming (SSE) & Cancellation
# ---------------------------------------------------------------------------


@app.post("/api/chat/stream")
async def chat_stream(payload: ChatStreamRequest) -> StreamingResponse:
    try:
        resolved_cwd = str(validate_cwd(payload.cwd))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    conv = store.get(payload.conversation_id) if payload.conversation_id else None
    if not conv:
        conv = await store.create(cwd=resolved_cwd)
    elif conv.get("cwd") != resolved_cwd:
        await store.update(conv["id"], cwd=resolved_cwd)

    conv_id = conv["id"]
    history_snapshot = list(conv.get("messages", []))

    # Validate attachments stay strictly inside UPLOADS_DIR
    verified_attachments: list[dict[str, Any]] = []
    uploads_root = UPLOADS_DIR.resolve()
    for att in payload.attachments[:6]:
        stored = str(att.get("stored_name") or "")
        if not stored or "/" in stored or "\\" in stored or ".." in stored:
            continue
        fpath = (UPLOADS_DIR / stored).resolve()
        if fpath.is_file() and fpath.parent == uploads_root:
            verified_attachments.append(
                {
                    "id": str(att.get("id") or stored[:10]),
                    "name": str(att.get("name") or stored),
                    "stored_name": stored,
                    "path": str(fpath),
                    "url": f"/api/uploads/{stored}",
                    "mime_type": str(att.get("mime_type") or "application/octet-stream"),
                    "size": int(att.get("size") or fpath.stat().st_size),
                }
            )

    user_msg = {
        "id": uuid.uuid4().hex[:10],
        "role": "user",
        "content": payload.message,
        "attachments": verified_attachments,
        "timestamp": time.time(),
    }
    await store.append_message(conv_id, user_msg)
    updated_conv = store.get(conv_id)
    conv_title = updated_conv["title"] if updated_conv else "Session"

    run_id = uuid.uuid4().hex[:12]
    origin_client = payload.client_id

    # Broadcast user message & run start immediately to all other connected devices (PC <-> Phone)
    sync_hub.publish(
        {
            "type": "sync_user_message",
            "conversation_id": conv_id,
            "title": conv_title,
            "run_id": run_id,
            "origin_client": origin_client,
            "message": user_msg,
        }
    )
    sync_hub.publish(
        {
            "type": "sync_run_start",
            "conversation_id": conv_id,
            "run_id": run_id,
            "origin_client": origin_client,
        }
    )

    async def event_generator() -> AsyncGenerator[str, None]:
        init_event = {
            "type": "conversation",
            "conversation_id": conv_id,
            "title": conv_title,
            "run_id": run_id,
        }
        yield f"data: {json.dumps(init_event, ensure_ascii=False)}\n\n"

        try:
            async for event in orchestrator.stream_orchestration(
                run_id=run_id,
                user_message=payload.message,
                cwd=resolved_cwd,
                history=history_snapshot,
                routing_mode=payload.routing_mode,
                auto_escalate=payload.auto_escalate,
                effort=payload.effort,
                attachments=verified_attachments,
                plan_only=payload.plan_only,
                agy_session_id=conv.get("agy_session_id"),
                claude_session_id=conv.get("claude_session_id"),
            ):
                if event.get("type") == "done":
                    assistant_msg = {
                        "id": uuid.uuid4().hex[:10],
                        "role": "assistant",
                        "content": event.get("content", ""),
                        "plan": event.get("plan"),
                        "models_used": event.get("models_used", []),
                        "timestamp": time.time(),
                    }
                    await store.append_message(conv_id, assistant_msg)
                    sess = event.get("sessions") or {}
                    if sess.get("agy") or sess.get("claude"):
                        await store.update_sessions(
                            conv_id,
                            agy_session_id=sess.get("agy"),
                            claude_session_id=sess.get("claude"),
                        )
                sync_hub.publish(
                    {
                        **event,
                        "conversation_id": conv_id,
                        "run_id": run_id,
                        "origin_client": origin_client,
                    }
                )
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except asyncio.CancelledError:
            orchestrator.cancel_run(run_id)
            sync_hub.publish(
                {
                    "type": "cancelled",
                    "conversation_id": conv_id,
                    "run_id": run_id,
                    "origin_client": origin_client,
                }
            )
            raise

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/chat/execute_plan")
async def execute_plan_stream(payload: ExecutePlanRequest) -> StreamingResponse:
    """Execute a user-approved/edited orchestration plan."""
    try:
        resolved_cwd = str(validate_cwd(payload.cwd))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    conv = store.get(payload.conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation introuvable")

    conv_id = conv["id"]
    history_snapshot = list(conv.get("messages", []))
    run_id = uuid.uuid4().hex[:12]
    origin_client = payload.client_id

    sync_hub.publish(
        {
            "type": "sync_run_start",
            "conversation_id": conv_id,
            "run_id": run_id,
            "origin_client": origin_client,
        }
    )

    async def event_generator() -> AsyncGenerator[str, None]:
        init_event = {
            "type": "conversation",
            "conversation_id": conv_id,
            "title": conv["title"],
            "run_id": run_id,
        }
        yield f"data: {json.dumps(init_event, ensure_ascii=False)}\n\n"

        try:
            async for event in orchestrator.stream_orchestration(
                run_id=run_id,
                user_message="",
                cwd=resolved_cwd,
                history=history_snapshot,
                routing_mode=payload.routing_mode,
                auto_escalate=payload.auto_escalate,
                effort=payload.effort,
                prebuilt_plan=payload.plan,
                agy_session_id=conv.get("agy_session_id"),
                claude_session_id=conv.get("claude_session_id"),
            ):
                if event.get("type") == "done":
                    assistant_msg = {
                        "id": uuid.uuid4().hex[:10],
                        "role": "assistant",
                        "content": event.get("content", ""),
                        "plan": event.get("plan"),
                        "models_used": event.get("models_used", []),
                        "timestamp": time.time(),
                    }
                    await store.append_message(conv_id, assistant_msg)
                    sess = event.get("sessions") or {}
                    if sess.get("agy") or sess.get("claude"):
                        await store.update_sessions(
                            conv_id,
                            agy_session_id=sess.get("agy"),
                            claude_session_id=sess.get("claude"),
                        )
                sync_hub.publish(
                    {
                        **event,
                        "conversation_id": conv_id,
                        "run_id": run_id,
                        "origin_client": origin_client,
                    }
                )
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except asyncio.CancelledError:
            orchestrator.cancel_run(run_id)
            sync_hub.publish(
                {
                    "type": "cancelled",
                    "conversation_id": conv_id,
                    "run_id": run_id,
                    "origin_client": origin_client,
                }
            )
            raise

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/chat/cancel/{run_id}")
async def cancel_chat(run_id: str) -> dict[str, Any]:
    cancelled = orchestrator.cancel_run(run_id)
    return {"cancelled": cancelled, "run_id": run_id}


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("CLODO_PORT", "8000"))
    uvicorn.run("app:app", host="127.0.0.1", port=port, workers=1)
