"""Core ReAct / Function-Calling Agent Engine (DeepSeek + Demo fallback)."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from datetime import timedelta

from openai import OpenAI

from agent.memory import SessionMemory
from agent.models import ChatMessage, SessionState, TraceStep
from agent.tools import TOOL_SCHEMAS, WEEKDAYS_ZH, ToolExecutor, _now_shanghai


SYSTEM_PROMPT = """你是一个专业、务实的「AI 任务规划智能体（Task Planning Agent）」。
你的核心工作流分为 4 个阶段，请严格按此工作流执行：

【Stage 1 · 需求与约束确认（反问机制）】
- 在首次生成周计划前，**必须确认用户「每天能花在任务上的时间（每天几小时 / 哪个时段有空）」**。
- 哪怕用户已经说了“下周”“5天内”等截止时间，只要**还没有说明每天能投入多少小时或具体空闲时段**（且不是“直接按默认安排”），请先用 **1~2 个简短问题反问确认**（例如：1. 每天大概能花几小时、主要在哪个时段有空？2. 这几天还有其他固定课程或不能动的时间吗？），**先不生成排期**。
- 一旦用户补充了每天可用时间/时段，或明确表示“按默认安排/直接排”，立即进入 Stage 2。

【Stage 2 · 全局统筹重排（多任务协同）】
- **首次制定计划**：先调用 `get_current_datetime`，再调用 `create_plan`。
- **已有计划时又新增任务/目标**：**不要把旧任务当成一动不动的死块！** 请综合旧任务与新目标，**重新统筹整份周计划**：
  - `status="done"`（已完成）和 `category="fixed"`（固定事项）保持原日期和时段不动；
  - 其余 `deadline`/`life` 任务可根据新目标的紧急程度和截止日期，灵活调整日期、时段与优先级，统一调用 **`create_plan`** 输出统筹后的完整计划（保留旧任务中未完成项并融入新任务），或在只需局部微调时用 `add_tasks` / `update_task`。
- 每个子任务需包含 `phase`、`category`（`fixed`/`deadline`/`life`）、`priority`、`estimated_hours`、`due_date`、`time_slot`（如 `19:00–21:00`）和 `dependencies`。

【Stage 3 · 冲突与工时校验】
- 每次创建或重排计划后，必须调用 `calculate_workload` 检查总工时、每日负荷与 `schedule_conflicts`（同日时段重叠）。
- 如果发现 `schedule_conflicts` 非空或超出用户硬约束，必须在最终回复前调整时段解决冲突。

【Stage 4 · 统筹汇报与微调引导】
- 用简洁清晰的中文说明：新旧任务是如何统筹协调的、每天重点安排、工时核对结果，并询问用户是否需要进一步调整。
"""


class TaskPlanningAgent:
    """Orchestrates the LLM reasoning loop, tool execution, and memory updates."""

    def __init__(self, memory: SessionMemory) -> None:
        self.memory = memory

    def _build_context_messages(self, session: SessionState, user_message: str) -> list[dict[str, Any]]:
        now = _now_shanghai()
        calendar_lines = [
            f"- {(now + timedelta(days=i)).strftime('%Y-%m-%d')}（{WEEKDAYS_ZH[(now + timedelta(days=i)).weekday()]}）"
            + (" [今天]" if i == 0 else "")
            for i in range(14)
        ]
        date_context = (
            f"当前真实时间（Asia/Shanghai）：{now.strftime('%Y-%m-%d %H:%M')} {WEEKDAYS_ZH[now.weekday()]}\n"
            f"未来14天日期对照（排程时请严格使用此表中的 YYYY-MM-DD 日期，严禁编造过去年份如2022/2023）：\n"
            + "\n".join(calendar_lines)
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "system", "content": date_context},
        ]

        if session.plan is not None:
            plan_snapshot = session.plan.model_dump_json(indent=2)
            messages.append(
                {
                    "role": "system",
                    "content": f"当前会话已保存的任务规划状态如下（供参考与增量修改）：\n{plan_snapshot}",
                }
            )

        # Include recent conversation history (last 12 messages)
        for msg in session.messages[-12:]:
            messages.append({"role": msg.role, "content": msg.content})

        messages.append({"role": "user", "content": user_message})
        return messages

    def run_turn(
        self,
        session: SessionState,
        user_message: str,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        demo_mode: bool = False,
    ) -> tuple[str, list[TraceStep]]:
        """Execute one full agent turn (looping tool calls until final answer)."""
        resolved_key = (api_key or os.getenv("DEEPSEEK_API_KEY") or "").strip()
        resolved_url = (base_url or os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").strip()
        resolved_model = (model or os.getenv("DEEPSEEK_MODEL") or "deepseek-chat").strip()

        executor = ToolExecutor(session=session, exports_dir=self.memory.exports_dir)

        if demo_mode or not resolved_key or resolved_key == "your_deepseek_api_key_here":
            reply, trace = self._run_demo_turn(session, user_message, executor)
        else:
            reply, trace = self._run_llm_turn(
                session=session,
                user_message=user_message,
                executor=executor,
                api_key=resolved_key,
                base_url=resolved_url,
                model=resolved_model,
            )

        session.messages.append(ChatMessage(role="user", content=user_message))
        session.messages.append(ChatMessage(role="assistant", content=reply, trace=trace))
        self.memory.save_session(session)
        return reply, trace

    def _run_llm_turn(
        self,
        session: SessionState,
        user_message: str,
        executor: ToolExecutor,
        api_key: str,
        base_url: str,
        model: str,
    ) -> tuple[str, list[TraceStep]]:
        client = OpenAI(api_key=api_key, base_url=base_url)
        messages = self._build_context_messages(session, user_message)
        trace: list[TraceStep] = [
            TraceStep(
                step=1,
                type="thought",
                name="Workflow · 1. 约束识别",
                detail=f"识别当前会话状态（已有计划={'是' if session.plan else '否'}）与用户输入约束",
            )
        ]
        step_idx = 2
        nudged_for_tool = False
        plan_mutated = False
        workload_checked = False
        audit_fix_attempts = 0
        has_daily_budget = bool(
            re.search(r"小时|\d+(?:\.\d+)?\s*h|\d{1,2}:\d{2}|每天.*?(?:空|小时|分钟|点)|直接|默认|不用问", user_message, re.I)
        )
        planning_intent = bool(
            re.search(r"计划|安排|规划|任务|增加|添加|加上|复习|考试|完成|修改|推迟|改到|删除|导出", user_message)
        )

        for _ in range(10):
            response = client.chat.completions.create(
                model=model,
                messages=messages,
                tools=TOOL_SCHEMAS,
                tool_choice="auto",
                temperature=0.4,
            )
            choice = response.choices[0].message

            if choice.content and choice.tool_calls:
                trace.append(
                    TraceStep(step=step_idx, type="thought", name="模型思考", detail=choice.content)
                )
                step_idx += 1

            if not choice.tool_calls:
                final_text = choice.content or "已完成处理。"
                is_clarifying_question = ("?" in final_text or "？" in final_text) and not has_daily_budget and len(session.messages) == 0

                # Stage 3 auto-audit: if plan was mutated without workload check, run calculate_workload
                if plan_mutated and not workload_checked:
                    audit = executor.execute("calculate_workload", {})
                    workload_checked = True
                    trace.append(
                        TraceStep(step=step_idx, type="tool_result", name="Workflow · 3. 工时与冲突校验", detail=audit)
                    )
                    step_idx += 1
                    has_issues = bool(audit.get("schedule_conflicts") or audit.get("duration_mismatches"))
                    if has_issues and audit_fix_attempts < 2:
                        audit_fix_attempts += 1
                        messages.append({"role": "assistant", "content": final_text})
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    f"系统校验发现排程问题：时段重叠={json.dumps(audit.get('schedule_conflicts', []), ensure_ascii=False)}，"
                                    f"工时超出时段长度={json.dumps(audit.get('duration_mismatches', []), ensure_ascii=False)}。"
                                    "请调用 create_plan 或 update_task 修正：错开重叠时段，并把工时超过时段长度的大任务拆分成多天多个子任务（确保每条任务的 estimated_hours <= 其 time_slot 时长）。"
                                ),
                            }
                        )
                        plan_mutated = False
                        continue

                # If model skipped tool calls on an explicit planning/edit turn (not a clarifying question), nudge once
                if not nudged_for_tool and planning_intent and not plan_mutated and not is_clarifying_question:
                    nudged_for_tool = True
                    messages.append({"role": "assistant", "content": final_text})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "请立即调用工具把任务同步到右侧日程与待办看板（已有计划且需要统筹全局时请用 create_plan 合并重排，"
                                "局部微调可用 update_task / add_tasks）；不要只输出纯文本。"
                            ),
                        }
                    )
                    continue

                stage_label = "Workflow · 1. 反问确认细节" if is_clarifying_question else "Workflow · 4. 输出统筹方案"
                trace.append(
                    TraceStep(step=step_idx, type="answer", name=stage_label, detail="已生成回复")
                )
                return final_text, trace

            # Append assistant message with tool_calls
            messages.append(
                {
                    "role": "assistant",
                    "content": choice.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            },
                        }
                        for tc in choice.tool_calls
                    ],
                }
            )

            for tc in choice.tool_calls:
                fn_name = tc.function.name
                fn_args = tc.function.arguments
                if fn_name in ("create_plan", "add_tasks", "update_task"):
                    plan_mutated = True
                    workload_checked = False
                if fn_name == "calculate_workload":
                    workload_checked = True

                try:
                    parsed_args = json.loads(fn_args) if fn_args else {}
                except json.JSONDecodeError:
                    parsed_args = fn_args

                trace.append(
                    TraceStep(
                        step=step_idx,
                        type="tool_call",
                        name=fn_name,
                        detail=parsed_args,
                    )
                )
                step_idx += 1

                result = executor.execute(fn_name, fn_args)
                trace.append(
                    TraceStep(
                        step=step_idx,
                        type="tool_result",
                        name=fn_name,
                        detail=result,
                    )
                )
                step_idx += 1

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )

        return "已达到单轮最大工具调用步数，请查看右侧任务看板中的最新规划。", trace

    def _run_demo_turn(
        self,
        session: SessionState,
        user_message: str,
        executor: ToolExecutor,
    ) -> tuple[str, list[TraceStep]]:
        """Offline deterministic demo mode simulating multi-step tool calling."""
        trace: list[TraceStep] = []
        step_idx = 1

        def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
            nonlocal step_idx
            trace.append(TraceStep(step=step_idx, type="tool_call", name=name, detail=args))
            step_idx += 1
            res = executor.execute(name, args)
            trace.append(TraceStep(step=step_idx, type="tool_result", name=name, detail=res))
            step_idx += 1
            return res

        text_lower = user_message.lower()

        if "导出" in user_message or "markdown" in text_lower:
            if session.plan is None:
                return "当前还没有任务规划，请先告诉我你想完成的目标，我来为你制定计划（当前为免 Key 演示模式）。", trace
            res = call_tool("export_plan_markdown", {})
            return (
                f"【演示模式】已将当前规划导出为 Markdown 文件：`{res.get('filename')}`。\n\n"
                f"你可以在项目 `data/exports/` 目录下找到它，或者点击右上角按钮直接下载。",
                trace,
            )

        if session.plan is not None and ("完成" in user_message or "done" in text_lower):
            target = next((t for t in session.plan.tasks if t.status != "done"), None)
            if target:
                call_tool("update_task", {"task_id": target.id, "status": "done"})
                wl = call_tool("calculate_workload", {})
                return (
                    f"【演示模式】已将 **{target.id}（{target.title}）** 标记为已完成！\n\n"
                    f"当前整体进度：**{wl['progress_percent']}%**（已完成 {wl['done']}/{wl['total_tasks']} 项，剩余预估工时 {wl['remaining_hours']} 小时）。",
                    trace,
                )

        if session.plan is not None and re.search(r"增加|加上|添加|另外|再安排|还有", user_message):
            dt_info = call_tool("get_current_datetime", {})
            days = [d["date"] for d in dt_info["upcoming_7_days"]]
            extra_title = re.sub(r"\s+", " ", user_message).strip()[:30]
            call_tool(
                "add_tasks",
                {
                    "tasks": [
                        {
                            "title": f"统筹安排：{extra_title}",
                            "description": "演示样例自动错开已有日程追加的新任务。",
                            "phase": "新增统筹",
                            "category": "deadline",
                            "priority": "medium",
                            "estimated_hours": 1.5,
                            "due_date": days[min(1, len(days) - 1)],
                            "time_slot": "20:00–21:30",
                        }
                    ]
                },
            )
            wl = call_tool("calculate_workload", {})
            return (
                f"### 演示样例：已追加新任务并与原计划统筹\n\n"
                f"- 已将「**{extra_title}**」错开原有时段追加到日程与待办看板中。\n"
                f"- 当前计划共 **{wl['total_tasks']} 项**，总工时 **{wl['total_hours']} 小时**。",
                trace,
            )

        # Default: generate a realistic plan using get_current_datetime + create_plan + calculate_workload
        trace.append(
            TraceStep(
                step=step_idx,
                type="thought",
                name="规划思考",
                detail="需要先获取当前日期，再将目标按 WBS 拆解为可执行阶段并评估总工时。",
            )
        )
        step_idx += 1

        dt_info = call_tool("get_current_datetime", {})
        days = [d["date"] for d in dt_info["upcoming_7_days"]]

        if session.plan is None and len(session.messages) == 0 and not re.search(r"\d+\s*天|小时|\d{1,2}:\d{2}|直接|默认", user_message):
            trace.append(
                TraceStep(step=step_idx, type="answer", name="Workflow · 1. 反问确认细节", detail="询问每天可用时间与约束")
            )
            return (
                "在为你排入日程前，先确认两个关键信息：\n\n"
                "1. **每天大概能花多少小时**在这个任务上，主要在哪个时段有空？（例如：`每天晚上 19:00–21:00，2 小时`）\n"
                "2. **截止日期是哪天**，期间是否有固定不能动的课程或安排？\n\n"
                "回复我你的可用时间（或直接说「按默认排」），我马上为你生成周计划。",
                trace,
            )

        # Parse explicit constraints from user_message so demo mode respects days / time_window / max_hours
        days_match = re.search(r"(\d+)\s*天", user_message)
        max_days = max(1, min(7, int(days_match.group(1)))) if days_match else 4

        slot_match = re.search(r"(\d{1,2}:\d{2})\s*[-~～到至—–]\s*(\d{1,2}:\d{2})", user_message)
        preferred_slot = f"{slot_match.group(1)}–{slot_match.group(2)}" if slot_match else ""

        hours_match = re.search(r"(?:最多|总计|一共|不超过|共)\s*(\d+(?:\.\d+)?)\s*(?:小时|h)", user_message, re.I)
        max_hours = max(0.5, float(hours_match.group(1))) if hours_match else None

        goal_clean = re.sub(r"\s+", " ", user_message).strip()
        goal_short = goal_clean[:40] + ("..." if len(goal_clean) > 40 else "")

        base_steps = [
            ("明确目标要求与大纲结构", "1. 准备与拆解", "high", "梳理核心要点、输出框架与完成标准。"),
            ("完成主体核心内容", "2. 核心执行", "high", "集中推进最主要的内容产出，确保主干完整。"),
            ("复核细节与最终定稿", "3. 检查交付", "high", "逐项核对要求、修正遗漏并完成最终输出。"),
            ("整理归档与复盘总结", "3. 检查交付", "medium", "汇总成果文档，做好提交或演示准备。"),
        ]

        # Fit task count & hours within max_days and max_hours
        task_count = min(len(base_steps), max_days) if max_days <= 3 else len(base_steps)
        total_budget = max_hours if max_hours is not None else round(task_count * 1.5, 1)
        per_task_hours = round(max(0.5, total_budget / task_count), 1)

        # Ensure sum does not exceed max_hours if specified
        demo_tasks = []
        remaining_budget = total_budget
        for idx in range(task_count):
            title, phase, priority, desc = base_steps[idx]
            if idx == task_count - 1 and max_hours is not None:
                hrs = round(max(0.5, remaining_budget), 1)
            else:
                hrs = min(per_task_hours, round(max(0.5, remaining_budget), 1))
            remaining_budget = max(0.0, remaining_budget - hrs)

            day_idx = min(idx, len(days) - 1, max_days - 1)
            if preferred_slot:
                slot = preferred_slot
            else:
                start_h = 19 if ("晚上" in user_message or "19:" in user_message) else 9 + (idx % 2) * 5
                end_h = start_h + max(1, int(round(hrs)))
                slot = f"{start_h:02d}:00–{min(22, end_h):02d}:00"

            demo_tasks.append(
                {
                    "id": f"T{idx + 1}",
                    "title": title,
                    "description": desc,
                    "phase": phase,
                    "category": "deadline",
                    "priority": priority,
                    "estimated_hours": hrs,
                    "due_date": days[day_idx],
                    "time_slot": slot,
                    "dependencies": [f"T{idx}"] if idx > 0 else [],
                    "status": "todo",
                }
            )

        call_tool(
            "create_plan",
            {
                "goal": goal_short,
                "summary": f"演示样例（按 {max_days} 天、总计 {sum(t['estimated_hours'] for t in demo_tasks):.1f}h 约束生成）。",
                "tasks": demo_tasks,
            },
        )
        wl = call_tool("calculate_workload", {})
        trace.append(TraceStep(step=step_idx, type="answer", name="生成回复", detail="完成演示样例"))

        constraint_note = (
            f"- **约束核对**：已按 **{max_days} 天**、总工时 **{wl['total_hours']} 小时**"
            + (f"（时段 `{preferred_slot}`）" if preferred_slot else "")
            + " 排入。\n"
        )
        reply = (
            f"### 演示样例：「{goal_short}」\n\n"
            f"- **任务总数**：{wl['total_tasks']} 项，预估总耗时 **{wl['total_hours']} 小时**\n"
            f"{constraint_note}\n"
            f"> **说明**：当前运行在**免 Key 演示模式**（仅生成固定规则样例，非真实 AI 语义理解）。点击右上角「API 设置」填入你自己的 DeepSeek 或兼容 API Key，即可启用真实大模型按任意复杂要求智能拆解！"
        )
        return reply, trace

