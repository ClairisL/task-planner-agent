"""Core ReAct / Function-Calling Agent Engine (DeepSeek + Demo fallback)."""

from __future__ import annotations

import json
import os
from typing import Any

from openai import OpenAI

from agent.memory import SessionMemory
from agent.models import ChatMessage, SessionState, TraceStep
from agent.tools import TOOL_SCHEMAS, ToolExecutor


SYSTEM_PROMPT = """你是一个专业、务实的「AI 任务规划智能体（Task Planning Agent）」。
你的核心职责是帮助用户把模糊的目标拆解为可执行、有排期、有优先级和依赖关系的行动计划，并在多轮对话中持续追踪和动态调整计划。

工作准则：
1. **先感知时间**：制定新计划或安排日期前，先调用 `get_current_datetime` 获取当前真实日期和未来7天对照表。
2. **结构化拆解（WBS）**：制定计划时调用 `create_plan`，将目标拆解为 5~10 个粒度适中、可直接执行的子任务（包含阶段 `phase`、日程分类 `category`：`fixed` 固定事项/`deadline` 限期任务/`life` 生活安排、优先级 `high/medium/low`、预估工时 `estimated_hours`、建议日期 `due_date` 与具体时段 `time_slot` 如 `09:00–11:00`，以及依赖 `dependencies`）。
3. **工作量校验**：创建或大幅调整计划后，调用 `calculate_workload` 核对总工时和每天的任务量，并在回复中提醒用户是否过载或需要注意关键路径。
4. **动态追踪**：当用户说“完成了某项”“推迟某个任务”“补充一个步骤”或“导出计划”时，精准调用 `update_task`、`add_tasks` 或 `export_plan_markdown`。
5. **清晰回应**：最后用简洁、有条理的中文向用户汇报规划结果、重点注意事项和下一步建议行动。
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

        goal = user_message.strip()[:50]
        demo_tasks = [
            {
                "id": "T1",
                "title": "明确目标边界与验收标准",
                "description": f"围绕「{goal}」梳理核心需求、截止时间与交付物清单。",
                "phase": "1. 启动规划",
                "category": "deadline",
                "priority": "high",
                "estimated_hours": 1.0,
                "due_date": days[0],
                "time_slot": "08:00–09:00",
                "dependencies": [],
                "status": "todo",
            },
            {
                "id": "T2",
                "title": "收集参考资料与环境准备",
                "description": "整理所需文档、工具账号、参考案例或基础模板。",
                "phase": "1. 启动规划",
                "category": "fixed",
                "priority": "high",
                "estimated_hours": 1.5,
                "due_date": days[0],
                "time_slot": "09:30–11:00",
                "dependencies": ["T1"],
                "status": "todo",
            },
            {
                "id": "T3",
                "title": "搭建核心框架与主流程",
                "description": "完成最关键的核心模块/主干内容，确保最小闭环跑通。",
                "phase": "2. 核心执行",
                "category": "deadline",
                "priority": "high",
                "estimated_hours": 3.0,
                "due_date": days[1],
                "time_slot": "14:00–17:00",
                "dependencies": ["T2"],
                "status": "todo",
            },
            {
                "id": "T4",
                "title": "补充细节功能与异常处理",
                "description": "完善边界情况、交互体验或补充论据与数据支撑。",
                "phase": "2. 核心执行",
                "category": "deadline",
                "priority": "medium",
                "estimated_hours": 2.5,
                "due_date": days[2],
                "time_slot": "19:00–21:30",
                "dependencies": ["T3"],
                "status": "todo",
            },
            {
                "id": "T5",
                "title": "运动放松与状态调整",
                "description": "保持节奏，适当跑步或休息，避免连续高压疲劳。",
                "phase": "生活平衡",
                "category": "life",
                "priority": "low",
                "estimated_hours": 0.8,
                "due_date": days[3],
                "time_slot": "08:00–08:45",
                "dependencies": [],
                "status": "todo",
            },
            {
                "id": "T6",
                "title": "全面自测与最终交付",
                "description": "对照验收标准逐项检查，输出最终文档或演示文稿。",
                "phase": "3. 验收交付",
                "category": "deadline",
                "priority": "high",
                "estimated_hours": 2.0,
                "due_date": days[4],
                "time_slot": "14:00–16:00",
                "dependencies": ["T4"],
                "status": "todo",
            },
        ]

        call_tool(
            "create_plan",
            {
                "goal": goal,
                "summary": "采用「启动规划 → 核心执行 → 验收交付」三阶段推进，优先打通最小可用闭环，再逐步完善细节。",
                "tasks": demo_tasks,
            },
        )
        wl = call_tool("calculate_workload", {})
        trace.append(TraceStep(step=step_idx, type="answer", name="生成回复", detail="完成演示规划"))

        reply = (
            f"【演示模式】已为你制定关于「**{goal}**」的结构化任务规划：\n\n"
            f"- **任务总数**：{wl['total_tasks']} 项，预计总耗时 **{wl['total_hours']} 小时**\n"
            f"- **高优先级关键任务**：T1、T2、T3、T5（建议优先按依赖顺序推进）\n"
            f"- **节奏建议**：今天先完成 T1 和 T2（共 2.5h），为明天核心执行打好基础。\n\n"
            f"> 提示：当前运行在**免 Key 演示模式**。点击右上角「API 设置」填入你的 DeepSeek API Key，即可启用真实的 DeepSeek 大模型推理！"
        )
        return reply, trace

