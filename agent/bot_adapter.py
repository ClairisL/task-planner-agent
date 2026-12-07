"""Feishu (Lark) and generic webhook adapters for the Task Planning Agent."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

from agent.core import TaskPlanningAgent
from agent.memory import SessionMemory


async def send_feishu_text_message(
    receive_id: str,
    receive_id_type: str,
    text: str,
    app_id: str,
    app_secret: str,
) -> dict[str, Any]:
    """Fetch tenant_access_token and send a text message back to Feishu."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        token_resp = await client.post(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
        )
        token_data = token_resp.json()
        tenant_token = token_data.get("tenant_access_token", "")
        if not tenant_token:
            return {"ok": False, "error": f"获取飞书 token 失败: {token_data}"}

        msg_resp = await client.post(
            f"https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type={receive_id_type}",
            headers={"Authorization": f"Bearer {tenant_token}"},
            json={
                "receive_id": receive_id,
                "msg_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
            },
        )
        return {"ok": msg_resp.status_code == 200, "response": msg_resp.json()}


async def process_feishu_message_event(
    event: dict[str, Any],
    memory: SessionMemory,
    agent: TaskPlanningAgent,
) -> None:
    """Run agent turn for an incoming Feishu message and reply asynchronously."""
    message = event.get("message", {})
    if message.get("message_type") != "text":
        return

    try:
        content_obj = json.loads(message.get("content", "{}"))
        user_text = str(content_obj.get("text", "")).strip()
    except json.JSONDecodeError:
        return

    # Strip @bot mention placeholders if present
    for mention in message.get("mentions", []) or []:
        key = mention.get("key")
        if key:
            user_text = user_text.replace(key, "").strip()

    if not user_text:
        return

    chat_id = str(message.get("chat_id") or "")
    sender_id = str((event.get("sender") or {}).get("sender_id", {}).get("open_id") or "user")
    session_id = f"feishu_{chat_id or sender_id}"

    session = memory.get_session(session_id)
    if session is None:
        session = memory.create_session(title=f"飞书 · {user_text[:16]}")
        # Persist under deterministic Feishu session ID
        memory.delete_session(session.session_id)
        session.session_id = session_id
        memory.save_session(session)

    reply, _ = agent.run_turn(session=session, user_message=user_text)

    app_id = (os.getenv("FEISHU_APP_ID") or "").strip()
    app_secret = (os.getenv("FEISHU_APP_SECRET") or "").strip()
    if app_id and app_secret and chat_id:
        await send_feishu_text_message(
            receive_id=chat_id,
            receive_id_type="chat_id",
            text=reply,
            app_id=app_id,
            app_secret=app_secret,
        )

