"""JSON-backed session and plan memory store."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path

from agent.models import SessionState


class SessionMemory:
    """Manages persistent storage of conversation history and task plans."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.sessions_dir = data_dir / "sessions"
        self.exports_dir = data_dir / "exports"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)

    def _session_path(self, session_id: str) -> Path:
        safe_id = "".join(ch for ch in session_id if ch.isalnum() or ch in ("-", "_"))
        if not safe_id:
            safe_id = "default"
        return self.sessions_dir / f"{safe_id}.json"

    def create_session(self, title: str = "新任务规划", owner_id: str = "default") -> SessionState:
        """Create and persist a new planning session."""
        session = SessionState(session_id=uuid.uuid4().hex[:12], owner_id=owner_id, title=title)
        self.save_session(session)
        return session

    def get_session(self, session_id: str, owner_id: str | None = None) -> SessionState | None:
        """Load a session by ID, returning None if not found or owner mismatch."""
        path = self._session_path(session_id)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        session = SessionState.model_validate(data)
        if owner_id is not None and session.owner_id != owner_id:
            return None
        return session

    def get_or_create(self, session_id: str | None, owner_id: str = "default") -> SessionState:
        """Return an existing session or create a new one if missing."""
        if session_id:
            existing = self.get_session(session_id, owner_id=owner_id)
            if existing is not None:
                return existing
        return self.create_session(owner_id=owner_id)

    def save_session(self, session: SessionState) -> None:
        """Persist session state to disk."""
        session.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        path = self._session_path(session.session_id)
        path.write_text(
            session.model_dump_json(indent=2),
            encoding="utf-8",
        )

    def list_sessions(self, owner_id: str | None = None) -> list[dict[str, str | int]]:
        """List saved sessions for a specific owner ordered by most recently updated."""
        items: list[dict[str, str | int]] = []
        for file in self.sessions_dir.glob("*.json"):
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                session_owner = data.get("owner_id", "default")
                if owner_id is not None and session_owner != owner_id:
                    continue
                plan = data.get("plan")
                task_count = len(plan.get("tasks", [])) if isinstance(plan, dict) else 0
                items.append(
                    {
                        "session_id": data.get("session_id", file.stem),
                        "title": data.get("title", "未命名规划"),
                        "updated_at": data.get("updated_at", ""),
                        "task_count": task_count,
                    }
                )
            except (json.JSONDecodeError, OSError):
                continue
        items.sort(key=lambda x: str(x["updated_at"]), reverse=True)
        return items

    def delete_session(self, session_id: str, owner_id: str | None = None) -> bool:
        """Delete a session file if it exists and matches owner_id."""
        path = self._session_path(session_id)
        if not path.exists():
            return False
        if owner_id is not None:
            session = self.get_session(session_id, owner_id=owner_id)
            if session is None:
                return False
        path.unlink()
        return True

