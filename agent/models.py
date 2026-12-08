"""Data models for the Task Planning Agent."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field


TaskPriority = Literal["high", "medium", "low"]
TaskStatus = Literal["todo", "in_progress", "done"]
TaskCategory = Literal["fixed", "deadline", "life"]


class TaskItem(BaseModel):
    """Represents a single actionable task within a plan."""

    id: str = Field(..., description="Unique short task ID, e.g., T1, T2")
    title: str = Field(..., description="Concise task title")
    description: str = Field(default="", description="Actionable execution details")
    phase: str = Field(default="执行阶段", description="Stage or category name")
    category: TaskCategory = Field(default="deadline", description="Schedule category: fixed/deadline/life")
    priority: TaskPriority = Field(default="medium", description="Task priority")
    estimated_hours: float = Field(default=1.0, ge=0.0, description="Estimated effort in hours")
    due_date: str = Field(default="", description="Target date or deadline (YYYY-MM-DD)")
    time_slot: str = Field(default="", description="Scheduled time range, e.g. 09:00-11:00")
    dependencies: list[str] = Field(default_factory=list, description="IDs of prerequisite tasks")
    status: TaskStatus = Field(default="todo", description="Current execution status")


class TaskPlan(BaseModel):
    """Structured task plan generated and maintained by the agent."""

    goal: str = Field(..., description="High-level user objective")
    summary: str = Field(default="", description="Brief strategy overview")
    created_at: str = Field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M"))
    updated_at: str = Field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M"))
    tasks: list[TaskItem] = Field(default_factory=list, description="Ordered list of tasks")


class TraceStep(BaseModel):
    """Records a single reasoning or tool-call step for observability."""

    step: int
    type: Literal["thought", "tool_call", "tool_result", "answer"]
    name: str = ""
    detail: Any = ""


class ChatMessage(BaseModel):
    """A single chat turn stored in session memory."""

    role: Literal["user", "assistant"]
    content: str
    timestamp: str = Field(default_factory=lambda: datetime.now().strftime("%H:%M:%S"))
    trace: list[TraceStep] = Field(default_factory=list)


class SessionState(BaseModel):
    """Complete persisted state for a planning session."""

    session_id: str
    owner_id: str = Field(default="default", description="Client/visitor isolation ID")
    title: str = "新任务规划"
    plan: TaskPlan | None = None
    messages: list[ChatMessage] = Field(default_factory=list)
    updated_at: str = Field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

