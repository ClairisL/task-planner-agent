"""Tool definitions and implementations for the Task Planning Agent."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agent.models import SessionState, TaskItem, TaskPlan


def _now_shanghai() -> datetime:
    """Return current datetime in Asia/Shanghai (UTC+8) regardless of server TZ."""
    try:
        return datetime.now(ZoneInfo("Asia/Shanghai"))
    except Exception:
        return datetime.now(timezone(timedelta(hours=8)))


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_current_datetime",
            "description": "获取当前系统日期、时间、星期以及未来7天的日期对照表，用于在制定计划时计算准确的截止日期（YYYY-MM-DD）。",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_plan",
            "description": "根据用户目标创建或重构完整的结构化任务规划（WBS拆解、优先级、预估工时、依赖关系和截止日期）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "description": "用户的核心目标"},
                    "summary": {"type": "string", "description": "整体规划思路与策略摘要（1-3句话）"},
                    "tasks": {
                        "type": "array",
                        "description": "拆解后的可执行子任务列表，建议按执行顺序排列",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "任务编号，如 T1, T2"},
                                "title": {"type": "string", "description": "简洁明确的任务标题"},
                                "description": {"type": "string", "description": "具体执行步骤或交付标准"},
                                "phase": {"type": "string", "description": "所属阶段，如：需求分析、核心开发、测试验收"},
                                "category": {
                                    "type": "string",
                                    "enum": ["fixed", "deadline", "life"],
                                    "description": "日程类型：fixed(固定课程/会议)、deadline(限期任务/复习/报告)、life(生活/运动/休息)",
                                },
                                "priority": {
                                    "type": "string",
                                    "enum": ["high", "medium", "low"],
                                    "description": "优先级",
                                },
                                "estimated_hours": {"type": "number", "description": "预估耗时（小时）"},
                                "due_date": {"type": "string", "description": "建议完成日期（YYYY-MM-DD）"},
                                "time_slot": {"type": "string", "description": "建议时段，如 09:00–11:00"},
                                "dependencies": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "前置依赖任务编号列表，如 ['T1']",
                                },
                                "status": {
                                    "type": "string",
                                    "enum": ["todo", "in_progress", "done"],
                                    "description": "任务状态，默认 todo",
                                },
                            },
                            "required": ["id", "title", "priority", "estimated_hours"],
                        },
                    },
                },
                "required": ["goal", "summary", "tasks"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_tasks",
            "description": "向当前已有的任务规划中追加新的子任务。",
            "parameters": {
                "type": "object",
                "properties": {
                    "tasks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "可选，不填将自动生成"},
                                "title": {"type": "string"},
                                "description": {"type": "string"},
                                "phase": {"type": "string"},
                                "category": {"type": "string", "enum": ["fixed", "deadline", "life"]},
                                "priority": {"type": "string", "enum": ["high", "medium", "low"]},
                                "estimated_hours": {"type": "number"},
                                "due_date": {"type": "string"},
                                "time_slot": {"type": "string"},
                                "dependencies": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["title"],
                        },
                    }
                },
                "required": ["tasks"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_task",
            "description": "更新某个任务的状态、日期、起止时段、工时或内容。单个任务的排期冲突优先用此工具修正。",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "要修改的任务编号，如 T1"},
                    "status": {"type": "string", "enum": ["todo", "in_progress", "done"]},
                    "priority": {"type": "string", "enum": ["high", "medium", "low"]},
                    "due_date": {"type": "string", "description": "新的日期（YYYY-MM-DD）"},
                    "time_slot": {"type": "string", "description": "新的起止时段，如 19:00–20:30"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "estimated_hours": {"type": "number"},
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate_workload",
            "description": "统计当前任务规划的总工时、剩余工时、完成进度、高优先级任务及按日期分布的工作量。",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_plan_markdown",
            "description": "将当前任务规划导出为结构化的 Markdown 文件并保存到本地 exports 目录。",
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "可选，自定义导出文件名（不含扩展名）"},
                },
                "required": [],
            },
        },
    },
]


WEEKDAYS_ZH = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def _normalize_task_data(raw: dict[str, Any], fallback_id: str) -> TaskItem:
    """Normalize LLM-provided task dict into a valid TaskItem."""
    priority = raw.get("priority", "medium")
    if priority not in ("high", "medium", "low"):
        priority = "medium"
    status = raw.get("status", "todo")
    if status not in ("todo", "in_progress", "done"):
        status = "todo"
    category = raw.get("category", "deadline")
    if category not in ("fixed", "deadline", "life"):
        category = "deadline"
    try:
        hours = max(0.0, float(raw.get("estimated_hours", 1.0)))
    except (TypeError, ValueError):
        hours = 1.0

    deps = raw.get("dependencies") or []
    if not isinstance(deps, list):
        deps = []

    return TaskItem(
        id=str(raw.get("id") or fallback_id),
        title=str(raw.get("title") or "未命名任务"),
        description=str(raw.get("description") or ""),
        phase=str(raw.get("phase") or "执行阶段"),
        category=category,
        priority=priority,
        estimated_hours=round(hours, 1),
        due_date=str(raw.get("due_date") or ""),
        time_slot=str(raw.get("time_slot") or ""),
        dependencies=[str(d) for d in deps],
        status=status,
    )


def render_plan_markdown(plan: TaskPlan) -> str:
    """Render a TaskPlan into a clean Markdown document."""
    total_hours = sum(t.estimated_hours for t in plan.tasks)
    done_count = sum(1 for t in plan.tasks if t.status == "done")
    lines = [
        f"# 任务规划：{plan.goal}",
        "",
        f"> **策略摘要**：{plan.summary or '无'}",
        f"> **创建时间**：{plan.created_at} | **总任务数**：{len(plan.tasks)} | **已完成**：{done_count} | **预估总工时**：{total_hours:.1f} 小时",
        "",
        "## 任务明细",
        "",
        "| 编号 | 阶段 | 任务 | 优先级 | 预估工时 | 截止日期 | 依赖 | 状态 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    status_map = {"todo": "待办", "in_progress": "进行中", "done": "已完成"}
    priority_map = {"high": "高", "medium": "中", "low": "低"}

    for t in plan.tasks:
        deps = ", ".join(t.dependencies) if t.dependencies else "-"
        lines.append(
            f"| {t.id} | {t.phase} | **{t.title}** | {priority_map.get(t.priority, t.priority)} "
            f"| {t.estimated_hours:.1f}h | {t.due_date or '-'} | {deps} | {status_map.get(t.status, t.status)} |"
        )

    lines.extend(["", "## 执行清单", ""])
    for t in plan.tasks:
        mark = "x" if t.status == "done" else " "
        desc = f" — {t.description}" if t.description else ""
        lines.append(f"- [{mark}] **{t.id} {t.title}**（{t.due_date or '待定'}，{t.estimated_hours:.1f}h）{desc}")

    return "\n".join(lines) + "\n"


def _parse_time_slot(time_slot: str) -> tuple[str, str] | None:
    """Parse 'HH:MM-HH:MM' or 'HH:MM–HH:MM' into ('HHMM00', 'HHMM00')."""
    if not time_slot:
        return None
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*[-–—~～到至]\s*(\d{1,2}):(\d{2})\s*$", time_slot)
    if not m:
        return None
    sh, sm, eh, em = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
        return None
    return f"{sh:02d}{sm:02d}00", f"{eh:02d}{em:02d}00"


def render_plan_ics(plan: TaskPlan) -> str:
    """Render scheduled tasks in a TaskPlan into an iCalendar (.ics) file with Asia/Shanghai TZ."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//TaskPilot//AI Task Planning Agent//ZH",
        "CALSCALE:GREGORIAN",
        "X-WR-TIMEZONE:Asia/Shanghai",
        f"X-WR-CALNAME:{plan.goal}",
        "BEGIN:VTIMEZONE",
        "TZID:Asia/Shanghai",
        "BEGIN:STANDARD",
        "DTSTART:19700101T000000",
        "TZOFFSETFROM:+0800",
        "TZOFFSETTO:+0800",
        "TZNAME:CST",
        "END:STANDARD",
        "END:VTIMEZONE",
    ]
    today_compact = datetime.now().strftime("%Y%m%d")

    for idx, t in enumerate(plan.tasks, start=1):
        date_str = (t.due_date or "").replace("-", "")
        parsed_slot = _parse_time_slot(t.time_slot)
        # Skip tasks without an explicit scheduled date and time slot
        if len(date_str) != 8 or not date_str.isdigit() or parsed_slot is None:
            continue

        start_hms, end_hms = parsed_slot
        dt_start = f"{date_str}T{start_hms}"
        dt_end = f"{date_str}T{end_hms}"
        desc = (t.description or "").replace("\n", "\\n")

        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:taskpilot-{idx}-{date_str}-{start_hms}@local",
                f"DTSTAMP:{today_compact}T000000Z",
                f"DTSTART;TZID=Asia/Shanghai:{dt_start}",
                f"DTEND;TZID=Asia/Shanghai:{dt_end}",
                f"SUMMARY:[{t.id}] {t.title}",
                f"DESCRIPTION:阶段: {t.phase}\\n预估工时: {t.estimated_hours}h\\n{desc}",
                "END:VEVENT",
            ]
        )

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


class ToolExecutor:
    """Executes agent tool calls against the current SessionState."""

    def __init__(self, session: SessionState, exports_dir: Path) -> None:
        self.session = session
        self.exports_dir = exports_dir

    def execute(self, name: str, arguments_json: str | dict[str, Any]) -> dict[str, Any]:
        """Dispatch a tool call by name and return structured JSON result."""
        if isinstance(arguments_json, str):
            try:
                args = json.loads(arguments_json) if arguments_json.strip() else {}
            except json.JSONDecodeError as exc:
                return {"ok": False, "error": f"参数 JSON 解析失败: {exc}"}
        else:
            args = arguments_json or {}

        handlers = {
            "get_current_datetime": self._get_current_datetime,
            "create_plan": self._create_plan,
            "add_tasks": self._add_tasks,
            "update_task": self._update_task,
            "calculate_workload": self._calculate_workload,
            "export_plan_markdown": self._export_plan_markdown,
        }
        handler = handlers.get(name)
        if handler is None:
            return {"ok": False, "error": f"未知工具: {name}"}
        return handler(args)

    def _get_current_datetime(self, _: dict[str, Any]) -> dict[str, Any]:
        now = _now_shanghai()
        monday = now - timedelta(days=now.weekday())
        this_week = [
            {
                "date": (monday + timedelta(days=i)).strftime("%Y-%m-%d"),
                "weekday": WEEKDAYS_ZH[i],
                "is_today": (monday + timedelta(days=i)).date() == now.date(),
            }
            for i in range(7)
        ]
        upcoming = []
        for offset in range(14):
            d = now + timedelta(days=offset)
            upcoming.append(
                {
                    "offset_days": offset,
                    "date": d.strftime("%Y-%m-%d"),
                    "weekday": WEEKDAYS_ZH[d.weekday()],
                }
            )
        return {
            "ok": True,
            "timezone": "Asia/Shanghai",
            "now": now.strftime("%Y-%m-%d %H:%M:%S"),
            "date": now.strftime("%Y-%m-%d"),
            "weekday": WEEKDAYS_ZH[now.weekday()],
            "this_week_mon_to_sun": this_week,
            "upcoming_7_days": upcoming[:7],
            "upcoming_14_days": upcoming,
        }

    def _sanitize_future_dates(self, tasks: list[TaskItem]) -> None:
        """If the LLM hallucinated past dates (e.g. 2022/2023), remap them relative to today."""
        today = _now_shanghai().date()
        today_str = today.strftime("%Y-%m-%d")
        past_dates = sorted({t.due_date for t in tasks if t.due_date and t.due_date < today_str})
        if not past_dates:
            return
        remap = {
            old_date: (today + timedelta(days=min(idx, 13))).strftime("%Y-%m-%d")
            for idx, old_date in enumerate(past_dates)
        }
        for t in tasks:
            if t.due_date in remap:
                t.due_date = remap[t.due_date]

    def _create_plan(self, args: dict[str, Any]) -> dict[str, Any]:
        goal = str(args.get("goal") or "未命名目标").strip()
        summary = str(args.get("summary") or "").strip()
        raw_tasks = args.get("tasks") or []
        if not isinstance(raw_tasks, list) or not raw_tasks:
            return {"ok": False, "error": "tasks 必须是非空数组"}

        tasks = [
            _normalize_task_data(item, f"T{idx}")
            for idx, item in enumerate(raw_tasks, start=1)
            if isinstance(item, dict)
        ]
        self._sanitize_future_dates(tasks)
        now_str = _now_shanghai().strftime("%Y-%m-%d %H:%M")
        self.session.plan = TaskPlan(
            goal=goal,
            summary=summary,
            created_at=now_str,
            updated_at=now_str,
            tasks=tasks,
        )
        if self.session.title in ("新任务规划", ""):
            self.session.title = goal[:24] + ("..." if len(goal) > 24 else "")

        return {
            "ok": True,
            "message": f"已生成包含 {len(tasks)} 个子任务的规划",
            "goal": goal,
            "task_count": len(tasks),
            "total_hours": round(sum(t.estimated_hours for t in tasks), 1),
        }

    def _add_tasks(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.session.plan is None:
            return {"ok": False, "error": "当前还没有基础计划，请先调用 create_plan 创建计划。"}

        raw_tasks = args.get("tasks") or []
        if not isinstance(raw_tasks, list) or not raw_tasks:
            return {"ok": False, "error": "tasks 必须是非空数组"}

        existing_ids = {t.id for t in self.session.plan.tasks}
        next_num = len(self.session.plan.tasks) + 1
        added: list[str] = []

        for item in raw_tasks:
            if not isinstance(item, dict):
                continue
            while f"T{next_num}" in existing_ids:
                next_num += 1
            fallback = f"T{next_num}"
            task = _normalize_task_data(item, fallback)
            if task.id in existing_ids:
                task.id = fallback
            existing_ids.add(task.id)
            self.session.plan.tasks.append(task)
            added.append(task.id)
            next_num += 1

        self._sanitize_future_dates(self.session.plan.tasks)
        self.session.plan.updated_at = _now_shanghai().strftime("%Y-%m-%d %H:%M")
        wl = self._calculate_workload({})
        return {
            "ok": True,
            "added_ids": added,
            "total_tasks": len(self.session.plan.tasks),
            "schedule_conflicts": wl.get("schedule_conflicts", []),
        }

    def _update_task(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.session.plan is None:
            return {"ok": False, "error": "当前没有可更新的任务计划。"}

        task_id = str(args.get("task_id") or "").strip()
        target = next((t for t in self.session.plan.tasks if t.id.lower() == task_id.lower()), None)
        if target is None:
            return {"ok": False, "error": f"未找到任务编号 {task_id}"}

        if args.get("status") in ("todo", "in_progress", "done"):
            target.status = args["status"]
        if args.get("priority") in ("high", "medium", "low"):
            target.priority = args["priority"]
        if isinstance(args.get("due_date"), str):
            target.due_date = args["due_date"]
        if isinstance(args.get("time_slot"), str):
            target.time_slot = args["time_slot"].strip()
        if isinstance(args.get("title"), str) and args["title"].strip():
            target.title = args["title"].strip()
        if isinstance(args.get("description"), str):
            target.description = args["description"]
        if args.get("estimated_hours") is not None:
            try:
                target.estimated_hours = round(max(0.0, float(args["estimated_hours"])), 1)
            except (TypeError, ValueError):
                pass

        self.session.plan.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M")
        return {"ok": True, "updated_task": target.model_dump()}

    def _calculate_workload(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.session.plan is None:
            return {"ok": False, "error": "当前尚未创建任务计划。"}

        tasks = self.session.plan.tasks
        total_hours = round(sum(t.estimated_hours for t in tasks), 1)
        remaining_hours = round(sum(t.estimated_hours for t in tasks if t.status != "done"), 1)
        done_count = sum(1 for t in tasks if t.status == "done")
        in_progress_count = sum(1 for t in tasks if t.status == "in_progress")
        todo_count = sum(1 for t in tasks if t.status == "todo")
        progress_pct = round((done_count / len(tasks)) * 100, 1) if tasks else 0.0

        by_date: dict[str, float] = {}
        slots_by_date: dict[str, list[tuple[int, int, str, str]]] = {}
        conflicts: list[dict[str, str]] = []
        duration_mismatches: list[dict[str, Any]] = []

        for t in tasks:
            key = t.due_date or "未排期"
            by_date[key] = round(by_date.get(key, 0.0) + t.estimated_hours, 1)

            parsed = _parse_time_slot(t.time_slot)
            if parsed is not None and t.status != "done":
                sh, sm = int(parsed[0][:2]), int(parsed[0][2:4])
                eh, em = int(parsed[1][:2]), int(parsed[1][2:4])
                start_min = sh * 60 + sm
                end_min = eh * 60 + em
                slot_hours = round((end_min - start_min) / 60.0, 2)
                if slot_hours > 0 and t.estimated_hours > slot_hours + 0.05:
                    duration_mismatches.append(
                        {
                            "task_id": t.id,
                            "title": t.title,
                            "estimated_hours": t.estimated_hours,
                            "slot_hours": slot_hours,
                            "time_slot": t.time_slot,
                            "reason": f"预估工时({t.estimated_hours}h)超过时段长度({slot_hours}h)，请拆分为多天子任务",
                        }
                    )
                if t.due_date:
                    for prev_s, prev_e, prev_id, prev_title in slots_by_date.get(t.due_date, []):
                        if start_min < prev_e and end_min > prev_s:
                            conflicts.append(
                                {
                                    "date": t.due_date,
                                    "task_a": f"{prev_id}({prev_title})",
                                    "task_b": f"{t.id}({t.title})",
                                    "reason": f"时段重叠（{t.time_slot}）",
                                }
                            )
                    slots_by_date.setdefault(t.due_date, []).append((start_min, end_min, t.id, t.title))

        high_priority_pending = [
            {"id": t.id, "title": t.title, "due_date": t.due_date}
            for t in tasks
            if t.priority == "high" and t.status != "done"
        ]

        result = {
            "ok": True,
            "total_tasks": len(tasks),
            "done": done_count,
            "in_progress": in_progress_count,
            "todo": todo_count,
            "progress_percent": progress_pct,
            "total_hours": total_hours,
            "remaining_hours": remaining_hours,
            "hours_by_date": by_date,
            "schedule_conflicts": conflicts,
            "duration_mismatches": duration_mismatches,
            "high_priority_pending": high_priority_pending,
        }
        if args.get("review_evenings"):
            review_days = {t.due_date for t in tasks if t.category == "deadline" and t.due_date}
            result["open_evenings"] = self._find_open_evenings(review_days, slots_by_date)
        return result

    @staticmethod
    def _find_open_evenings(
        review_days: set[str], slots_by_date: dict[str, list[tuple[int, int, str, str]]]
    ) -> list[dict[str, str]]:
        now = _now_shanghai()
        last_day = max(review_days, default="")
        open_evenings = []
        for offset in range(14):
            day = (now.date() + timedelta(days=offset)).isoformat()
            if day >= last_day:
                break
            if day in review_days:
                continue

            cursor = 19 * 60
            if offset == 0:
                cursor = max(cursor, ((now.hour * 60 + now.minute + 30) // 30) * 30)
            evening_end = 22 * 60
            for start, end, _, _ in sorted(slots_by_date.get(day, [])):
                if min(start, evening_end) - cursor >= 60:
                    break
                cursor = max(cursor, end)
            if evening_end - cursor >= 60:
                start_time = f"{cursor // 60:02d}:{cursor % 60:02d}"
                open_evenings.append({"date": day, "time_slot": f"{start_time}–{cursor // 60 + 1:02d}:{cursor % 60:02d}"})
        return open_evenings

    def _export_plan_markdown(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.session.plan is None:
            return {"ok": False, "error": "当前没有可导出的任务计划。"}

        raw_name = str(args.get("filename") or self.session.plan.goal or "plan")
        safe_name = re.sub(r'[\\/:*?"<>|\s]+', "_", raw_name).strip("_")[:40] or "plan"
        filename = f"{safe_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
        out_path = self.exports_dir / filename
        markdown = render_plan_markdown(self.session.plan)
        out_path.write_text(markdown, encoding="utf-8")

        return {
            "ok": True,
            "filename": filename,
            "path": str(out_path),
            "preview": markdown[:500],
        }

