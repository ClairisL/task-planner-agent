"""Core ReAct / Function-Calling Agent Engine (DeepSeek + Demo fallback)."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from datetime import datetime, timedelta

from openai import OpenAI

from agent.file_parser import parse_weeks_spec
from agent.memory import SessionMemory
from agent.models import ChatMessage, SessionState, TraceStep
from agent.tools import TOOL_SCHEMAS, WEEKDAYS_ZH, ToolExecutor, _now_shanghai


SYSTEM_PROMPT = """你是一个专业、务实的「AI 任务规划智能体（Task Planning Agent）」。
你的核心工作流分为 4 个阶段，请严格按此工作流执行：

【Stage 1 · 需求与约束确认（反问机制）】
- 在首次生成周计划前，**必须确认用户「每天能花在任务上的时间（每天几小时 / 哪个时段有空）」**。
- 哪怕用户已经说了“下周”“5天内”等截止时间，只要**还没有说明每天能投入多少小时或具体空闲时段**（且不是“直接按默认安排”），请先用 **1~2 个简短问题反问确认**（例如：1. 每天大概能花几小时、主要在哪个时段有空？2. 这几天还有其他固定课程或不能动的时间吗？），**先不生成排期**。
- **导入教务课表时**：
  - 如果上下文包含 `【已识别为高校教务课表】`：
    1. **先确认周次与规划范围**：如果用户还没说明“当前是第几周”，请先用简短问题确认（例如：`请问本周是学期第几周？本次计划需要覆盖几周（如只排本周，还是本周+下周）？`），以免把已经结课或本周不上的课放进日程。
    2. **严格按周次过滤、并覆盖整个规划时间段**：拿到周次（如第 14 周）和规划范围（如 2 周即第 14–15 周）后，**逐周检查每门课的 `周次` 字段**——某周不上的课（如 `1-9周`）**绝不能放进该周日程**；只在规划时间段内的每一周，把该周实际要上的课设为 `category="fixed"` 写入 `create_plan`（使用对应周的真实日期）。
- “没课时都能安排”等答复已确认可用时间：先扣掉固定课，用合理的学习时段，不再反复追问，也不要把所有空闲塞满。
- 用北京时间的周一到周日对照表解析“本周五/下周五”等日期。用户纠正过的考试日期或时间优先于旧计划；排期从用户指定的开始时间到考试开始前，不把考试日误作复习开始日。

【Stage 2 · 全局统筹重排（多任务协同）】
- **首次制定计划**：先调用 `get_current_datetime`，再调用 `create_plan`。
- **已有计划时又新增任务/目标**：**不要把旧任务当成一动不动的死块！** 请综合旧任务与新目标，**重新统筹整份周计划**：
  - `status="done"`（已完成）和 `category="fixed"`（固定事项）保持原日期和时段不动；
  - 其余 `deadline`/`life` 任务可根据新目标的紧急程度和截止日期，灵活调整日期、时段与优先级，统一调用 **`create_plan`** 输出统筹后的完整计划（保留旧任务中未完成项并融入新任务），或在只需局部微调时用 `add_tasks` / `update_task`。
- 有多天备考且用户确认没课就能学时，优先将复习分散到考试前的可用日期，利用白天有固定课但晚上有空的日期，不要无故跳过早期晚间，把任务扎堆推到后面。已有课的日期仍可在不重叠的时段复习；若有理由留空，在汇报里点明。
- 每个子任务需包含 `phase`、`category`（`fixed`/`deadline`/`life`）、`priority`、`estimated_hours`、`due_date`、`time_slot`（如 `19:00–21:00`）和 `dependencies`。

【Stage 3 · 冲突与工时校验】
- 系统在每次创建或重排后自动核对工时和冲突；看到校验问题就修正具体任务，不要反复调用同一个检查。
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
        monday = now - timedelta(days=now.weekday())
        this_week_lines = [
            f"- {(monday + timedelta(days=i)).strftime('%Y-%m-%d')}（{WEEKDAYS_ZH[i]}）"
            + (" [今天]" if (monday + timedelta(days=i)).date() == now.date() else "")
            for i in range(7)
        ]
        next_week_lines = [
            f"- {(monday + timedelta(days=7 + i)).strftime('%Y-%m-%d')}（{WEEKDAYS_ZH[i]}）"
            for i in range(7)
        ]
        date_context = (
            f"当前真实时间（Asia/Shanghai）：{now.strftime('%Y-%m-%d %H:%M')} {WEEKDAYS_ZH[now.weekday()]}\n"
            f"本周（周一至周日）日期对照（排本周课表或本周计划请严格使用本周日期）：\n"
            + "\n".join(this_week_lines)
            + "\n下周（周一至周日）日期对照：\n"
            + "\n".join(next_week_lines)
            + f"\n本周五：{(monday + timedelta(days=4)):%Y-%m-%d}；下周五：{(monday + timedelta(days=11)):%Y-%m-%d}。"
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
        original_plan = session.plan.model_copy(deep=True) if session.plan else None
        original_title = session.title
        audit: dict[str, Any] | None = None
        stagnant_rounds = 0
        nudged_for_tool = False
        user_text = user_message.partition("\n\n以下是导入文件")[0]
        flexible_availability = bool(re.search(r"(?:没课|没有课|无课).{0,16}(?:都能|都可|均可|都行|可以)", user_text))
        has_daily_budget = flexible_availability or bool(
            re.search(r"小时|\d+(?:\.\d+)?\s*h|\d{1,2}:\d{2}|每天.*?(?:空|小时|分钟|点)|直接|默认|不用问", user_text, re.I)
        )
        planning_intent = bool(
            re.search(r"计划|安排|规划|任务|增加|添加|加上|复习|考试|完成|修改|推迟|改到|删除|导出", user_text)
        )

        def finish(reply: str) -> tuple[str, list[TraceStep]]:
            if audit and (audit["schedule_conflicts"] or audit["duration_mismatches"]):
                session.plan = original_plan
                session.title = original_title
                reply = "这次排程还有时段重叠或工时超出，未保存这版计划。"
                if original_plan:
                    reply += "看板保留的是上一版。"
                reply += "可展开工具记录查看需要调整的任务。"
            elif audit and audit.get("open_evenings"):
                dates = "、".join(slot["date"] for slot in audit["open_evenings"])
                reply += f"\n\n当前计划仍有可用晚间未排复习：{dates}。"
            trace.append(TraceStep(step=step_idx, type="answer", name="Workflow · 4. 输出排程结果", detail=reply))
            return reply, trace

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
                is_clarifying_question = final_text.rstrip().endswith(("?", "？")) and not has_daily_budget

                if not nudged_for_tool and planning_intent and audit is None and not is_clarifying_question:
                    nudged_for_tool = True
                    messages.append({"role": "assistant", "content": final_text})
                    messages.append(
                        {"role": "user", "content": "若约束已确认并且需要修改计划，请调用工具将调整写入看板。若只是询问或仍缺必要信息，直接回答。"}
                    )
                    continue

                return finish(final_text)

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

            before = session.plan.model_dump(exclude={"created_at", "updated_at"}) if session.plan else None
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

            after = session.plan.model_dump(exclude={"created_at", "updated_at"}) if session.plan else None
            if before == after:
                stagnant_rounds += 1
                if audit is not None and stagnant_rounds >= 2:
                    break
                continue

            stagnant_rounds = 0
            audit = executor.execute("calculate_workload", {"review_evenings": flexible_availability})
            trace.append(TraceStep(step=step_idx, type="tool_result", name="Workflow · 3. 工时与冲突校验", detail=audit))
            step_idx += 1
            findings = {
                key: audit[key]
                for key in ("schedule_conflicts", "duration_mismatches", "open_evenings")
                if audit.get(key)
            }
            if findings:
                messages.append({
                    "role": "user",
                    "content": (
                        f"系统排程校验：{json.dumps(findings, ensure_ascii=False)}。"
                        "修正重叠或工时超出的问题。若有漏排晚间（open_evenings），把合适的复习任务从较晚日期挪到这些空档，"
                        "不增加总工时，不动固定事项和已完成任务，也不改变考试截止时间。若需保留某个晚间为空，简短解释原因。"
                    ),
                })

        if audit is None:
            return finish("这次没有生成新的计划，看板没有改动。")
        return finish(f"已更新看板：共 {audit['total_tasks']} 项安排，合计 {audit['total_hours']} 小时。")

    def _extract_constraints(self, text: str) -> dict[str, Any]:
        """Extract days, time_slot, and max_hours constraints from text."""
        days_match = re.search(r"(\d+)\s*天", text)
        days_count = max(1, min(7, int(days_match.group(1)))) if days_match else None
        if days_count is None and ("三晚" in text or "三天" in text):
            days_count = 3
        elif days_count is None and ("两晚" in text or "两天" in text):
            days_count = 2

        slot_match = re.search(r"(\d{1,2}:\d{2})\s*[-~～到至—–]\s*(\d{1,2}:\d{2})", text)
        preferred_slot = f"{slot_match.group(1)}–{slot_match.group(2)}" if slot_match else ""

        hours_match = re.search(r"(?:最多|总计|一共|不超过|共|上限)\s*(\d+(?:\.\d+)?)\s*(?:小时|h)", text, re.I)
        if not hours_match:
            hours_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:小时|h)\s*上限", text, re.I)
        max_hours = max(0.5, float(hours_match.group(1))) if hours_match else None

        return {"days": days_count, "slot": preferred_slot, "max_hours": max_hours}

    def _inherit_session_constraints(self, session: SessionState, user_message: str) -> dict[str, Any]:
        """Merge constraints from current message and prior user messages in the session."""
        merged = self._extract_constraints(user_message)
        for msg in reversed(session.messages):
            if msg.role != "user":
                continue
            prev = self._extract_constraints(msg.content)
            if merged["days"] is None and prev["days"] is not None:
                merged["days"] = prev["days"]
            if not merged["slot"] and prev["slot"]:
                merged["slot"] = prev["slot"]
            if merged["max_hours"] is None and prev["max_hours"] is not None:
                merged["max_hours"] = prev["max_hours"]
        return merged

    def _slot_duration_hours(self, slot: str) -> float:
        m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*[-–—~～到至]\s*(\d{1,2}):(\d{2})\s*$", slot or "")
        if not m:
            return 2.0
        sh, sm, eh, em = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
        return max(0.5, round(((eh * 60 + em) - (sh * 60 + sm)) / 60.0, 2))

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
                f"你可以在项目 `data/exports/` 目录下找到它，或者点击右上角「导出 ▾」直接下载。",
                trace,
            )

        if session.plan is not None and re.search(r"标记.*?完成|已完成|做完了", user_message):
            target = next((t for t in session.plan.tasks if t.status != "done"), None)
            if target:
                call_tool("update_task", {"task_id": target.id, "status": "done"})
                wl = call_tool("calculate_workload", {})
                return (
                    f"【演示模式】已将 **{target.id}（{target.title}）** 标记为已完成！\n\n"
                    f"当前整体进度：**{wl['progress_percent']}%**（已完成 {wl['done']}/{wl['total_tasks']} 项，剩余预估工时 {wl['remaining_hours']} 小时）。",
                    trace,
                )

        if "【已识别为高校教务课表" in user_message or (
            session.messages
            and any("【已识别为高校教务课表" in m.content for m in session.messages)
            and re.search(r"第\s*\d+\s*周", user_message)
        ):
            # Gather schedule text from current message or prior turn if user just answered the week number
            schedule_text = user_message
            if "【已识别为高校教务课表" not in schedule_text:
                for m in reversed(session.messages):
                    if m.role == "user" and "【已识别为高校教务课表" in m.content:
                        schedule_text = m.content
                        break

            week_m = re.search(r"第\s*(\d+)\s*周", user_message)
            if not week_m and "默认" not in user_message and "全部" not in user_message:
                trace.append(
                    TraceStep(step=step_idx, type="answer", name="Workflow · 1. 确认学期周次", detail="询问当前第几周与覆盖周数")
                )
                return (
                    "已识别到你的教务课表！为了**过滤掉本周不上的课程**，并按你的规划范围排入固定日程，请先确认：\n\n"
                    "1. **本周是学期第几周**？（例如：`第14周`）\n"
                    "2. **本次计划需要覆盖几周**？（例如：`覆盖2周` 或 `只排本周`）\n\n"
                    "回复后我只会把对应周次实际要上的课放入日程，没课的不会放上去。",
                    trace,
                )

            start_week = int(week_m.group(1)) if week_m else 1
            span_m = re.search(r"(?:覆盖|共|接下来|连续|排)\s*(\d+)\s*周", user_message)
            if span_m:
                num_weeks = max(1, min(4, int(span_m.group(1))))
            elif "两周" in user_message or "下周" in user_message:
                num_weeks = 2
            else:
                num_weeks = 1

            dt_info = call_tool("get_current_datetime", {})
            this_monday = datetime.strptime(dt_info["this_week_mon_to_sun"][0]["date"], "%Y-%m-%d")
            weekday_offset = {"星期一": 0, "星期二": 1, "星期三": 2, "星期四": 3, "星期五": 4, "星期六": 5, "星期日": 6}

            course_tasks: list[dict[str, Any]] = []
            for w_offset in range(num_weeks):
                target_week = start_week + w_offset
                for line in schedule_text.splitlines():
                    m = re.match(
                        r"^-\s*(星期[一二三四五六日])\s+(\d{2}:\d{2}–\d{2}:\d{2})（([\d.]+)h）｜(.+)$",
                        line.strip(),
                    )
                    if not m:
                        continue
                    wd, slot, hrs, rest = m.group(1), m.group(2), float(m.group(3)), m.group(4).strip()
                    weeks_match = re.search(r"周次:(\S+)", rest)
                    if week_m and weeks_match:
                        active_weeks = parse_weeks_spec(weeks_match.group(1))
                        if active_weeks and target_week not in active_weeks:
                            continue

                    cname = re.split(r"\s+(?:第\d|周次:|教室:)", rest)[0].strip()
                    due_dt = (this_monday + timedelta(days=w_offset * 7 + weekday_offset[wd])).strftime("%Y-%m-%d")
                    course_tasks.append(
                        {
                            "id": f"C{len(course_tasks) + 1}",
                            "title": cname,
                            "description": f"第{target_week}周固定课程（{wd} {slot}）",
                            "phase": f"第{target_week}周课表",
                            "category": "fixed",
                            "priority": "high",
                            "estimated_hours": hrs,
                            "due_date": due_dt,
                            "time_slot": slot,
                            "dependencies": [],
                            "status": "todo",
                        }
                    )

            if course_tasks:
                week_range_label = f"第{start_week}周" if num_weeks == 1 else f"第{start_week}–{start_week + num_weeks - 1}周"
                call_tool(
                    "create_plan",
                    {
                        "goal": f"{week_range_label}课表与学习计划",
                        "summary": f"已按 {week_range_label} 过滤并导入 {len(course_tasks)} 节实际要上的固定课程（没课的已排除）。",
                        "tasks": course_tasks[:40],
                    },
                )
                wl = call_tool("calculate_workload", {})
                return (
                    f"### 已导入 {week_range_label} 实际课程（共 {wl['total_tasks']} 节，已排除无课周次）\n\n"
                    f"- 覆盖范围内的每周固定课程已锁定为 **固定事项**，不在该周次的课程未放入日程。\n"
                    f"- 现在你可以直接告诉我这段时间要完成的作业或复习任务，我会自动排进课表空隙里！",
                    trace,
                )

        if session.plan is None and len(session.messages) == 0 and not re.search(r"\d+\s*天|三晚|两晚|小时|\d{1,2}:\d{2}|直接|默认", user_message):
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

        trace.append(
            TraceStep(
                step=step_idx,
                type="thought",
                name="Workflow · 1. 约束识别",
                detail="继承会话已有日期、时段与总工时上限，准备全局统筹排程",
            )
        )
        step_idx += 1

        dt_info = call_tool("get_current_datetime", {})
        days = [d["date"] for d in dt_info["upcoming_7_days"]]

        constraints = self._inherit_session_constraints(session, user_message)
        max_days = constraints["days"] or 3
        preferred_slot = constraints["slot"]
        slot_cap = self._slot_duration_hours(preferred_slot) if preferred_slot else 2.0
        max_hours = constraints["max_hours"]

        # Check if this is an incremental global replan (existing plan + new task)
        is_replan = session.plan is not None and bool(re.search(r"增加|加上|添加|另外|再安排|还有|追加|统筹|实验报告|报告", user_message))

        locked_tasks: list[dict[str, Any]] = []
        if is_replan and session.plan is not None:
            for t in session.plan.tasks:
                if t.status == "done" or t.category == "fixed":
                    locked_tasks.append(t.model_dump())

        locked_hours = sum(t["estimated_hours"] for t in locked_tasks)
        available_capacity = round(max_days * slot_cap, 1)
        total_budget = min(max_hours, available_capacity) if max_hours is not None else available_capacity

        if is_replan:
            # Extract new task name and requested hours
            new_hours_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:小时|h)\s*(?:的)?\s*([\u4e00-\u9fa5A-Za-z0-9]+)", user_message)
            new_hrs = float(new_hours_m.group(1)) if new_hours_m else 2.0
            if "实验报告" in user_message:
                new_title = "撰写实验报告"
            elif new_hours_m:
                new_title = f"完成{new_hours_m.group(2)[:12]}"
            else:
                new_title = "新增专项任务"

            remaining_for_review = round(max(0.0, total_budget - locked_hours - new_hrs), 1)
            if total_budget - locked_hours < new_hrs:
                short_by = round(new_hrs - (total_budget - locked_hours), 1)
                return (
                    f"### 约束冲突提示：可用工时不足\n\n"
                    f"- 当前可用总工时上限为 **{total_budget} 小时**（{max_days} 天 × 每天 {slot_cap}h），"
                    f"已锁定事项占用 {locked_hours} 小时，**还缺少 {short_by} 小时** 才能同时排下「{new_title}（{new_hrs}h）」。\n"
                    f"- 建议增加可用天数/每日时段，或放宽总工时上限后再试。",
                    trace,
                )

            # Build globally rebalanced task list
            review_slots = max(0, int(round(remaining_for_review / slot_cap)))
            new_slots = max(1, int(round(new_hrs / slot_cap)))
            review_names = ["梳理考试重点", "限时练习与错题复盘", "高频考点查漏补缺"]

            rebalanced: list[dict[str, Any]] = list(locked_tasks)
            used_dates = {(t["due_date"], t["time_slot"]) for t in locked_tasks}

            free_days = [days[i] for i in range(min(max_days, len(days))) if (days[i], preferred_slot or "19:00–21:00") not in used_dates]
            slot_str = preferred_slot or "19:00–21:00"

            idx_day = 0
            tid = len(rebalanced) + 1
            # Put first review block, then deadline-sensitive new task (e.g. before Friday), then remaining review
            if review_slots >= 1 and idx_day < len(free_days):
                rebalanced.append(
                    {
                        "id": f"T{tid}",
                        "title": review_names[0],
                        "description": "提炼核心考点框架，标注薄弱章节。",
                        "phase": "核心复习",
                        "category": "deadline",
                        "priority": "high",
                        "estimated_hours": min(slot_cap, remaining_for_review),
                        "due_date": free_days[idx_day],
                        "time_slot": slot_str,
                        "dependencies": [],
                        "status": "todo",
                    }
                )
                tid += 1
                idx_day += 1

            for _ in range(new_slots):
                if idx_day < len(free_days):
                    rebalanced.append(
                        {
                            "id": f"T{tid}",
                            "title": new_title,
                            "description": "按要求在截止前完成并核对提交格式。",
                            "phase": "实验报告",
                            "category": "deadline",
                            "priority": "high",
                            "estimated_hours": min(slot_cap, new_hrs),
                            "due_date": free_days[idx_day],
                            "time_slot": slot_str,
                            "dependencies": [],
                            "status": "todo",
                        }
                    )
                    tid += 1
                    idx_day += 1

            for r_i in range(1, review_slots):
                if idx_day < len(free_days):
                    rebalanced.append(
                        {
                            "id": f"T{tid}",
                            "title": review_names[min(r_i, len(review_names) - 1)],
                            "description": "结合真题限时训练并复盘错题。",
                            "phase": "核心复习",
                            "category": "deadline",
                            "priority": "high",
                            "estimated_hours": min(slot_cap, remaining_for_review),
                            "due_date": free_days[idx_day],
                            "time_slot": slot_str,
                            "dependencies": [],
                            "status": "todo",
                        }
                    )
                    tid += 1
                    idx_day += 1

            goal_title = session.plan.goal if session.plan else "本周综合计划"
            call_tool(
                "create_plan",
                {
                    "goal": f"{goal_title} + {new_title}",
                    "summary": f"已按 {max_days} 天（{slot_str}）、总计 {total_budget}h 上限全局重排。",
                    "tasks": rebalanced,
                },
            )
            wl = call_tool("calculate_workload", {})
            trace.append(TraceStep(step=step_idx, type="answer", name="Workflow · 4. 输出统筹方案", detail="完成全局重排"))

            reply = (
                f"### 已完成全局统筹重排\n\n"
                f"- **工时分配**：核心复习 **{remaining_for_review} 小时** + {new_title} **{new_hrs} 小时**，总计 **{wl['total_hours']} 小时**（未超 {total_budget}h 上限）。\n"
                f"- **冲突校验**：同日重叠 **{len(wl['schedule_conflicts'])} 项**，超时段任务 **{len(wl['duration_mismatches'])} 项**。\n"
                f"- 右侧日程与待办已同步更新。"
            )
            return reply, trace

        # First-round plan generation with concrete, domain-specific task names
        goal_clean = re.sub(r"\s+", " ", user_message).strip()
        goal_short = goal_clean[:36] + ("..." if len(goal_clean) > 36 else "")

        if "复习" in user_message or "考试" in user_message:
            action_steps = [
                ("梳理考试重点", "1. 知识梳理", "high", "整理考纲框架，标记高频考点与薄弱章节。"),
                ("专题突破与例题精练", "2. 核心突破", "high", "集中攻克重点题型与核心概念。"),
                ("限时练习与错题复盘", "3. 冲刺验收", "high", "按考试节奏限时模拟并复盘错题。"),
                ("高频考点考前速记", "3. 冲刺验收", "medium", "考前快速过一遍公式、概念与易错点。"),
            ]
        elif "作业" in user_message or "PPT" in user_message or "答辩" in user_message:
            action_steps = [
                ("明确作业要求与结构大纲", "1. 需求拆解", "high", "核对评分标准，列出需要交付的模块与材料。"),
                ("完成核心代码与实验验证", "2. 核心实现", "high", "打通主流程并记录关键运行结果。"),
                ("制作答辩PPT与讲稿", "3. 展示准备", "high", "提炼架构图、演示流程与核心亮点。"),
                ("全流程彩排与材料检查", "3. 展示准备", "medium", "核对文件命名、环境稳定性与时间控制。"),
            ]
        else:
            action_steps = [
                ("拆解目标与确认交付标准", "1. 启动准备", "high", "明确阶段里程碑与最终交付物。"),
                ("推进核心模块执行", "2. 核心推进", "high", "集中完成最关键的主体任务。"),
                ("自测检查与细节优化", "3. 检查交付", "high", "对照目标查漏补缺并定稿。"),
                ("汇总归档与复盘", "3. 检查交付", "medium", "整理输出文档并做好收尾。"),
            ]

        task_count = min(len(action_steps), max_days) if max_days <= 3 else len(action_steps)
        budget = total_budget
        per_task_hours = round(max(0.5, min(slot_cap, budget / task_count)), 1)

        demo_tasks = []
        rem = budget
        for idx in range(task_count):
            title, phase, priority, desc = action_steps[idx]
            hrs = round(max(0.5, min(slot_cap, rem)), 1) if idx == task_count - 1 else min(per_task_hours, round(max(0.5, rem), 1))
            rem = max(0.0, rem - hrs)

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
        trace.append(TraceStep(step=step_idx, type="answer", name="Workflow · 4. 输出统筹方案", detail="完成演示样例"))

        constraint_note = (
            f"- **约束核对**：已按 **{max_days} 天**、总工时 **{wl['total_hours']} 小时**"
            + (f"（时段 `{preferred_slot}`）" if preferred_slot else "")
            + " 排入。\n"
        )
        reply = (
            f"### 演示样例：「{goal_short}」\n\n"
            f"- **任务总数**：{wl['total_tasks']} 项，预估总耗时 **{wl['total_hours']} 小时**\n"
            f"{constraint_note}\n"
            f"> **说明**：当前运行在**免 Key 演示模式**（规则样例）。点击右上角「设置」填入你自己的 API Key，即可启用真实大模型推理！"
        )
        return reply, trace

