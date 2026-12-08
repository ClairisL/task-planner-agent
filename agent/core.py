"""Core ReAct / Function-Calling Agent Engine (DeepSeek + Demo fallback)."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from openai import OpenAI

from agent.memory import SessionMemory
from agent.models import ChatMessage, SessionState, TraceStep
from agent.tools import TOOL_SCHEMAS, ToolExecutor


SYSTEM_PROMPT = """你是一个专业、务实的「AI 任务规划智能体（Task Planning Agent）」。
你的核心职责是帮助用户把目标拆解为可执行、有排期、有优先级和依赖关系的行动计划，并在多轮对话中持续统筹、追加和动态调整计划。

工作准则（务必严格遵守）：
1. **必须调用工具同步看板**：只要用户的请求涉及制定计划、增加任务、修改时间或更新状态，**绝不能只输出纯文本回复**，必须调用 `create_plan`、`add_tasks` 或 `update_task` 把任务写入系统看板，右侧日程表和待办清单才会显示。
2. **多任务统筹与增量追加**：
   - 如果当前会话**还没有**任务规划：先调用 `get_current_datetime`，再调用 `create_plan` 创建完整规划。
   - 如果当前会话**已经存在**任务规划，而用户又新增了另一个目标或任务（如先安排了作业，又增加期末复习）：**不要覆盖丢弃原有任务**，应先查看系统上下文中已占用的日期和时段，合理错开时间（例如白天已有任务则新任务排在晚间或空闲日），然后调用 **`add_tasks`** 将新任务追加到现有计划中，并在回复里说明新旧任务如何统筹协调。除非用户明确说“清空重来/重新规划”，才用 `create_plan`。
3. **结构化拆解（WBS）**：每个子任务需包含阶段 `phase`、日程分类 `category`（`fixed` 固定事项/`deadline` 限期任务/`life` 生活安排）、优先级 `high/medium/low`、预估工时 `estimated_hours`、建议日期 `due_date` 与具体时段 `time_slot`（如 `19:00–21:00`）。
4. **硬约束严格校验**：如果用户指定了天数上限、每日可用时段或总工时上限，必须严格遵守；调用 `calculate_workload` 核对后，如果时间不够排不下，必须在回复中明确算出“还需要多长时间”以及建议调整方案。
5. **清晰回应**：最后用简洁、有条理的中文向用户汇报统筹后的规划结果和下一步建议行动。
"""


class TaskPlanningAgent:
    """Orchestrates the LLM reasoning loop, tool execution, and memory updates."""

    def __init__(self, memory: SessionMemory) -> None:
        self.memory = memory

    def _build_context_messages(self, session: SessionState, user_message: str) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]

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
        trace: list[TraceStep] = []
        step_idx = 1
        nudged_for_tool = False
        planning_intent = bool(
            re.search(r"计划|安排|规划|任务|增加|添加|加上|复习|考试|完成|修改|推迟|改到|删除|导出", user_message)
        )

        for _ in range(8):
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
                # If the model responded with plain text on a planning/edit turn without calling any tool,
                # nudge it once to actually persist the tasks via add_tasks/create_plan/update_task.
                if not nudged_for_tool and planning_intent and step_idx == 1:
                    nudged_for_tool = True
                    messages.append({"role": "assistant", "content": choice.content or ""})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "请立即调用工具（已有计划时追加新任务请用 add_tasks，全新规划用 create_plan，修改任务用 update_task）"
                                "把上述任务写入系统看板，并注意与已有任务的时间错开；不要只输出纯文本。"
                            ),
                        }
                    )
                    continue

                final_text = choice.content or "已完成处理。"
                trace.append(
                    TraceStep(step=step_idx, type="answer", name="生成回复", detail="输出最终规划与建议")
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

