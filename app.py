"""FastAPI web server for the Task Planning Agent."""

from __future__ import annotations

import os
from pathlib import Path

from typing import Any

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agent.bot_adapter import process_feishu_message_event
from agent.core import TaskPlanningAgent
from agent.file_parser import extract_text_from_bytes
from agent.memory import SessionMemory
from agent.models import TaskStatus
from agent.tools import ToolExecutor, render_plan_ics, render_plan_markdown

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

memory = SessionMemory(BASE_DIR / "data")
agent = TaskPlanningAgent(memory=memory)

app = FastAPI(title="AI 任务规划智能体", version="1.0.0")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


class ChatRequest(BaseModel):
    session_id: str | None = None
    message: str = Field(..., min_length=1)
    api_key: str | None = None
    base_url: str | None = None
    model: str | None = None
    demo_mode: bool = False


class TaskStatusUpdate(BaseModel):
    status: TaskStatus


class BotWebhookRequest(BaseModel):
    user_id: str = Field(default="default_bot_user")
    message: str = Field(..., min_length=1)
    demo_mode: bool = False


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/config/status")
def config_status() -> dict[str, object]:
    env_key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
    has_env_key = bool(env_key and env_key != "your_deepseek_api_key_here")
    return {
        "has_env_key": has_env_key,
        "default_base_url": os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        "default_model": os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
    }


def _resolve_owner_id(x_client_id: str | None) -> str:
    """Sanitize per-browser client ID for session isolation."""
    if not x_client_id:
        return "default"
    cleaned = "".join(ch for ch in x_client_id if ch.isalnum() or ch in ("-", "_"))[:40]
    return cleaned or "default"


@app.get("/api/sessions")
def list_sessions(x_client_id: str | None = Header(default=None)) -> dict[str, object]:
    owner_id = _resolve_owner_id(x_client_id)
    return {"sessions": memory.list_sessions(owner_id=owner_id)}


@app.post("/api/sessions")
def create_session(x_client_id: str | None = Header(default=None)) -> dict[str, object]:
    owner_id = _resolve_owner_id(x_client_id)
    session = memory.create_session(owner_id=owner_id)
    return {"session": session.model_dump()}


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str, x_client_id: str | None = Header(default=None)) -> dict[str, object]:
    owner_id = _resolve_owner_id(x_client_id) if x_client_id else None
    session = memory.get_session(session_id, owner_id=owner_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"session": session.model_dump()}


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str, x_client_id: str | None = Header(default=None)) -> dict[str, bool]:
    owner_id = _resolve_owner_id(x_client_id) if x_client_id else None
    deleted = memory.delete_session(session_id, owner_id=owner_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"ok": True}


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)) -> dict[str, Any]:
    """Extract text from uploaded TXT/MD/CSV/JSON/PDF/DOCX for agent planning."""
    raw = await file.read()
    if len(raw) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="文件大小不能超过 10MB")

    filename = file.filename or "uploaded.txt"
    try:
        content = extract_text_from_bytes(filename, raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "ok": True,
        "filename": filename,
        "char_count": len(content),
        "content": content,
    }


@app.post("/api/chat")
def chat(req: ChatRequest, x_client_id: str | None = Header(default=None)) -> dict[str, object]:
    owner_id = _resolve_owner_id(x_client_id)
    session = memory.get_or_create(req.session_id, owner_id=owner_id)
    try:
        reply, trace = agent.run_turn(
            session=session,
            user_message=req.message.strip(),
            api_key=req.api_key,
            base_url=req.base_url,
            model=req.model,
            demo_mode=req.demo_mode,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"智能体调用失败: {exc}") from exc

    return {
        "session": session.model_dump(),
        "reply": reply,
        "trace": [t.model_dump() for t in trace],
    }


@app.patch("/api/sessions/{session_id}/tasks/{task_id}")
def update_task_status(
    session_id: str,
    task_id: str,
    body: TaskStatusUpdate,
    x_client_id: str | None = Header(default=None),
) -> dict[str, object]:
    owner_id = _resolve_owner_id(x_client_id) if x_client_id else None
    session = memory.get_session(session_id, owner_id=owner_id)
    if session is None or session.plan is None:
        raise HTTPException(status_code=404, detail="会话或计划不存在")

    executor = ToolExecutor(session=session, exports_dir=memory.exports_dir)
    res = executor.execute("update_task", {"task_id": task_id, "status": body.status})
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error", "更新失败"))

    memory.save_session(session)
    return {"session": session.model_dump()}


@app.get("/api/sessions/{session_id}/export")
def export_markdown(session_id: str) -> PlainTextResponse:
    session = memory.get_session(session_id)
    if session is None or session.plan is None:
        raise HTTPException(status_code=404, detail="当前没有可导出的任务计划")

    md = render_plan_markdown(session.plan)
    return PlainTextResponse(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="plan_{session.session_id}.md"'},
    )


@app.get("/api/sessions/{session_id}/export.ics")
def export_ics(session_id: str) -> PlainTextResponse:
    session = memory.get_session(session_id)
    if session is None or session.plan is None:
        raise HTTPException(status_code=404, detail="当前没有可导出的任务计划")

    ics = render_plan_ics(session.plan)
    return PlainTextResponse(
        content=ics,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="plan_{session.session_id}.ics"'},
    )


@app.post("/api/bot/webhook")
def bot_webhook(req: BotWebhookRequest) -> dict[str, Any]:
    """Generic synchronous bot webhook for custom integrations or WeCom/testing."""
    safe_uid = "".join(ch for ch in req.user_id if ch.isalnum() or ch in ("-", "_")) or "bot"
    session_id = f"bot_{safe_uid}"
    session = memory.get_session(session_id)
    if session is None:
        session = memory.create_session(title=f"Bot · {req.message[:16]}")
        memory.delete_session(session.session_id)
        session.session_id = session_id
        memory.save_session(session)

    reply, _ = agent.run_turn(session=session, user_message=req.message.strip(), demo_mode=req.demo_mode)
    return {
        "ok": True,
        "session_id": session.session_id,
        "reply": reply,
        "plan": session.plan.model_dump() if session.plan else None,
    }


@app.post("/api/bot/feishu")
async def feishu_webhook(request: Request, background_tasks: BackgroundTasks) -> dict[str, Any]:
    """Feishu (Lark) Event Subscription callback endpoint."""
    payload: dict[str, Any] = await request.json()

    # 1. Feishu URL verification challenge
    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge", "")}

    # Optional verification token check
    expected_token = (os.getenv("FEISHU_VERIFICATION_TOKEN") or "").strip()
    header = payload.get("header") or {}
    if expected_token and header.get("token") != expected_token:
        raise HTTPException(status_code=403, detail="Invalid Feishu verification token")

    # 2. Handle incoming message event asynchronously (Feishu requires < 3s response)
    if header.get("event_type") == "im.message.receive_v1":
        event = payload.get("event") or {}
        background_tasks.add_task(process_feishu_message_event, event, memory, agent)

    return {"ok": True}

