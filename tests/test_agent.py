"""Automated tests for the Task Planning Agent."""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agent.core import TaskPlanningAgent
from agent.memory import SessionMemory
from agent.models import ChatMessage
from agent.tools import ToolExecutor
from app import app


@pytest.mark.parametrize("repair", [True, False])
def test_live_replan_checks_open_friday_and_stops_repeated_audits(tmp_path, monkeypatch, repair):
    now = datetime(2026, 12, 9, 18, 0)
    monkeypatch.setattr("agent.core._now_shanghai", lambda: now)
    monkeypatch.setattr("agent.tools._now_shanghai", lambda: now)
    memory = SessionMemory(tmp_path)
    session = memory.create_session()
    executor = ToolExecutor(session, memory.exports_dir)
    tasks = [
        {"id": "T1", "title": "考点梳理", "due_date": "2026-12-09", "time_slot": "19:00–20:00", "estimated_hours": 1},
        {"id": "C1", "title": "周四晚课", "due_date": "2026-12-10", "time_slot": "19:00–22:00", "estimated_hours": 3, "category": "fixed"},
        {"id": "C2", "title": "周五白天的课", "due_date": "2026-12-11", "time_slot": "10:00–11:30", "estimated_hours": 1.5, "category": "fixed"},
        {"id": "T2", "title": "SQL 练习", "due_date": "2026-12-12", "time_slot": "19:00–20:00", "estimated_hours": 1},
        {"id": "E1", "title": "期末考试", "due_date": "2026-12-18", "time_slot": "18:00–20:00", "estimated_hours": 2, "category": "fixed"},
    ]
    executor.execute("create_plan", {"goal": "上一版计划", "tasks": tasks})
    original = session.plan.model_copy(deep=True)
    session.messages.append(ChatMessage(role="user", content="下周五考数据库，帮我从今晚开始复习。"))
    proposed_tasks = [dict(task) for task in tasks]
    if not repair:
        proposed_tasks[-2].update(due_date="2026-12-11", time_slot="10:00–11:00")
    tool_calls = [("create_plan", {"goal": "备考", "tasks": proposed_tasks})]
    if repair:
        tool_calls.append(("update_task", {"task_id": "T2", "due_date": "2026-12-11", "time_slot": "19:30–20:30"}))
    tool_calls += [("calculate_workload", {}), ("calculate_workload", {})]
    requests = []

    def complete(*, messages, **kwargs):
        requests.append(list(messages))
        name, arguments = tool_calls[len(requests) - 1]
        call = SimpleNamespace(id=str(len(requests)), function=SimpleNamespace(name=name, arguments=json.dumps(arguments)))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[call]))])

    monkeypatch.setattr("agent.core.OpenAI", lambda **kwargs: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete))))
    reply, trace = TaskPlanningAgent(memory).run_turn(session, "没课的时候都能排出来，晚上六点考试", api_key="test-only")

    assert len(requests) == len(tool_calls)
    assert "本周五：2026-12-11；下周五：2026-12-18" in requests[0][1]["content"]
    audits = [step.detail for step in trace if step.name == "Workflow · 3. 工时与冲突校验"]
    if repair:
        assert audits[0]["open_evenings"] == [{"date": "2026-12-11", "time_slot": "19:00–20:00"}]
        assert "2026-12-11" in requests[1][-1]["content"]
        assert not audits[-1]["open_evenings"]
        assert not audits[-1]["schedule_conflicts"]
        by_id = {task.id: task for task in session.plan.tasks}
        assert (by_id["T2"].due_date, by_id["T2"].time_slot) == ("2026-12-11", "19:30–20:30")
        assert (by_id["E1"].due_date, by_id["E1"].time_slot) == ("2026-12-18", "18:00–20:00")
        assert "已更新看板" in reply
    else:
        assert audits[-1]["schedule_conflicts"]
        assert "未保存" in reply
        assert session.plan == original


def test_tool_executor_lifecycle() -> None:
    tmp_dir = Path(__file__).resolve().parent / ".tmp_test_data"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        memory = SessionMemory(tmp_dir)
        session = memory.create_session("测试规划")
        executor = ToolExecutor(session=session, exports_dir=memory.exports_dir)

        dt_res = executor.execute("get_current_datetime", {})
        assert dt_res["ok"] is True
        assert len(dt_res["upcoming_7_days"]) == 7

        plan_res = executor.execute(
            "create_plan",
            {
                "goal": "完成课程作业",
                "summary": "分三步推进",
                "tasks": [
                    {"id": "T1", "title": "需求梳理", "priority": "high", "estimated_hours": 1.5},
                    {"id": "T2", "title": "编码实现", "priority": "high", "estimated_hours": 3.0, "dependencies": ["T1"]},
                ],
            },
        )
        assert plan_res["ok"] is True
        assert plan_res["task_count"] == 2

        add_res = executor.execute("add_tasks", {"tasks": [{"title": "测试验收", "estimated_hours": 1.0}]})
        assert add_res["ok"] is True
        assert add_res["total_tasks"] == 3

        upd_res = executor.execute("update_task", {"task_id": "T1", "status": "done"})
        assert upd_res["ok"] is True
        assert upd_res["updated_task"]["status"] == "done"

        wl_res = executor.execute("calculate_workload", {})
        assert wl_res["ok"] is True
        assert wl_res["done"] == 1
        assert wl_res["total_hours"] == 5.5
        assert wl_res["remaining_hours"] == 4.0
        assert wl_res["schedule_conflicts"] == []

        # Verify overlapping time-slot conflict detection
        executor.execute(
            "add_tasks",
            {
                "tasks": [
                    {
                        "title": "冲突任务A",
                        "due_date": "2026-12-10",
                        "time_slot": "19:00–20:00",
                        "estimated_hours": 1.0,
                    },
                    {
                        "title": "冲突任务B",
                        "due_date": "2026-12-10",
                        "time_slot": "19:30–20:30",
                        "estimated_hours": 1.0,
                    },
                ]
            },
        )
        conflict_wl = executor.execute("calculate_workload", {})
        assert len(conflict_wl["schedule_conflicts"]) == 1

        # Verify hallucinated past dates (2022/2023) are auto-remapped to >= today
        from agent.tools import _now_shanghai

        today_str = _now_shanghai().strftime("%Y-%m-%d")
        executor.execute(
            "create_plan",
            {
                "goal": "日期纠偏测试",
                "summary": "测试过去日期自动映射",
                "tasks": [
                    {"id": "T1", "title": "任务1", "priority": "high", "estimated_hours": 1.0, "due_date": "2022-12-01"},
                    {"id": "T2", "title": "任务2", "priority": "high", "estimated_hours": 1.0, "due_date": "2023-04-15"},
                ],
            },
        )
        assert session.plan is not None
        assert session.plan.tasks[0].due_date == today_str
        assert session.plan.tasks[1].due_date > today_str

        # Verify duration mismatch check (6h task in 2h slot)
        executor.execute(
            "create_plan",
            {
                "goal": "时长校验测试",
                "summary": "测试工时超过时段长度",
                "tasks": [
                    {
                        "id": "T1",
                        "title": "大任务",
                        "priority": "high",
                        "estimated_hours": 6.0,
                        "due_date": today_str,
                        "time_slot": "19:00–21:00",
                    }
                ],
            },
        )
        mismatch_wl = executor.execute("calculate_workload", {})
        assert len(mismatch_wl["duration_mismatches"]) == 1

        exp_res = executor.execute("export_plan_markdown", {"filename": "test_plan"})
        assert exp_res["ok"] is True
        assert Path(exp_res["path"]).exists()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_fastapi_demo_flow() -> None:
    client = TestClient(app)

    res = client.get("/")
    assert res.status_code == 200

    cfg = client.get("/api/config/status")
    assert cfg.status_code == 200

    create_res = client.post("/api/sessions")
    assert create_res.status_code == 200
    session_id = create_res.json()["session"]["session_id"]

    try:
        chat_res = client.post(
            "/api/chat",
            json={
                "session_id": session_id,
                "message": "帮我制定一个3天完成Python大作业的计划",
                "demo_mode": True,
            },
        )
        assert chat_res.status_code == 200
        payload = chat_res.json()
        assert len(payload["trace"]) >= 4
        assert len(payload["session"]["plan"]["tasks"]) == 3

        patch_res = client.patch(
            f"/api/sessions/{session_id}/tasks/T1",
            json={"status": "done"},
        )
        assert patch_res.status_code == 200
        tasks = patch_res.json()["session"]["plan"]["tasks"]
        assert tasks[0]["status"] == "done"

        exp_res = client.get(f"/api/sessions/{session_id}/export")
        assert exp_res.status_code == 200
        assert "# 任务规划：" in exp_res.text

        ics_res = client.get(f"/api/sessions/{session_id}/export.ics")
        assert ics_res.status_code == 200
        assert "BEGIN:VCALENDAR" in ics_res.text
        assert "BEGIN:VEVENT" in ics_res.text
    finally:
        client.delete(f"/api/sessions/{session_id}")


def test_bot_and_health_endpoints() -> None:
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    challenge_res = client.post(
        "/api/bot/feishu",
        json={"type": "url_verification", "challenge": "abc123xyz"},
    )
    assert challenge_res.status_code == 200
    assert challenge_res.json()["challenge"] == "abc123xyz"

    try:
        webhook_res = client.post(
            "/api/bot/webhook",
            json={"user_id": "test_user", "message": "制定一个2天复习计划", "demo_mode": True},
        )
        assert webhook_res.status_code == 200
        data = webhook_res.json()
        assert data["ok"] is True
        assert data["plan"] is not None
        assert len(data["plan"]["tasks"]) == 2
    finally:
        client.delete("/api/sessions/bot_test_user")


def test_file_upload_endpoint() -> None:
    client = TestClient(app)

    res = client.post(
        "/api/upload",
        files={"file": ("syllabus.md", "# 课程作业要求\n1. 完成智能体设计\n2. 准备PPT".encode("utf-8"), "text/markdown")},
    )
    assert res.status_code == 200
    payload = res.json()
    assert payload["ok"] is True
    assert payload["filename"] == "syllabus.md"
    assert "完成智能体设计" in payload["content"]

    bad_res = client.post(
        "/api/upload",
        files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
    )
    assert bad_res.status_code == 400

    # Test university course schedule CSV & HTML-table .xls upload
    csv_schedule = (
        "课程号,课程名,课序号,开课单位,学分,上课周次,上课星期,开始节次,结束节次,上课教师,教室名称\n"
        "2141010003,外国文学史,01,人文学院,4,1-17周,星期一,5,8,黄兰花,四十八教205\n"
        "1131020813,信息系统与商业创新,01,经济与管理学院,2,10-17周,星期四,1,4,黄锐,四十八教807\n"
    ).encode("utf-8")
    csv_res = client.post(
        "/api/upload",
        files={"file": ("schedule.csv", csv_schedule, "text/csv")},
    )
    assert csv_res.status_code == 200
    assert "已识别为高校教务课表" in csv_res.json()["content"]
    assert "外国文学史" in csv_res.json()["content"]
    assert "13:30–16:55" in csv_res.json()["content"]

    html_xls = (
        "<html><body><table>"
        "<tr><th>课程名</th><th>上课周次</th><th>上课星期</th><th>开始节次</th><th>结束节次</th><th>教室名称</th></tr>"
        "<tr><td>Python程序设计</td><td>1-17周</td><td>星期三</td><td>1</td><td>2</td><td>22#B108</td></tr>"
        "</table></body></html>"
    ).encode("utf-8")
    xls_res = client.post(
        "/api/upload",
        files={"file": ("schedule.xls", html_xls, "application/vnd.ms-excel")},
    )
    assert xls_res.status_code == 200
    assert "Python程序设计" in xls_res.json()["content"]
    assert "08:00–09:35" in xls_res.json()["content"]

    # Test multi-week schedule filtering (Week 14-15: excludes 1-9周, includes 10-17周 in both, 14周 only in Week 14)
    multi_csv = (
        "课程名,上课周次,上课星期,开始节次,结束节次,教室名称\n"
        "已结课通识,1-9周,星期一,1,2,一教101\n"
        "数据库原理,10-17周,星期二,5,6,四十八教205\n"
        "双周实验课,\"14周,16周\",星期四,3,4,实验楼301\n"
    ).encode("utf-8")
    up = client.post("/api/upload", files={"file": ("multi.csv", multi_csv, "text/csv")}).json()
    headers = {"X-Client-Id": "sched_week_test"}
    sid = client.post("/api/sessions", headers=headers).json()["session"]["session_id"]
    try:
        # First turn without week number -> asks which week
        r_ask = client.post(
            "/api/chat",
            headers=headers,
            json={"session_id": sid, "message": f"导入课表\n{up['content']}", "demo_mode": True},
        )
        assert r_ask.status_code == 200
        assert r_ask.json()["session"]["plan"] is None

        # Second turn specifies 第14周 覆盖2周
        r_ok = client.post(
            "/api/chat",
            headers=headers,
            json={"session_id": sid, "message": "本周是第14周，覆盖2周", "demo_mode": True},
        )
        assert r_ok.status_code == 200
        tasks = r_ok.json()["session"]["plan"]["tasks"]
        titles = [t["title"] for t in tasks]
        assert "已结课通识" not in titles
        assert titles.count("数据库原理") == 2
        assert titles.count("双周实验课") == 1
    finally:
        client.delete(f"/api/sessions/{sid}", headers=headers)


def test_visitor_session_isolation_and_constraints() -> None:
    client = TestClient(app)
    headers_a = {"X-Client-Id": "visitor_a_123"}
    headers_b = {"X-Client-Id": "visitor_b_456"}

    res_a = client.post(
        "/api/chat",
        headers=headers_a,
        json={
            "message": "3天、每天只在 19:00–20:00 有空、总计最多 3 小时，完成课程短文",
            "demo_mode": True,
        },
    )
    assert res_a.status_code == 200
    data_a = res_a.json()
    sid_a = data_a["session"]["session_id"]
    tasks_a = data_a["session"]["plan"]["tasks"]

    try:
        # P1: verify constraints respected
        assert len(tasks_a) <= 3
        assert sum(t["estimated_hours"] for t in tasks_a) <= 3.01
        assert all(t["time_slot"] == "19:00–20:00" for t in tasks_a)

        # ICS regression: exact 19:00-20:00 + Asia/Shanghai timezone
        ics_res = client.get(f"/api/sessions/{sid_a}/export.ics", headers=headers_a)
        assert ics_res.status_code == 200
        assert "TZID=Asia/Shanghai" in ics_res.text
        assert "T190000" in ics_res.text
        assert "T200000" in ics_res.text
        assert "T090000" not in ics_res.text

        # P0: verify visitor B cannot see or access visitor A's session
        list_b = client.get("/api/sessions", headers=headers_b).json()["sessions"]
        assert all(s["session_id"] != sid_a for s in list_b)

        get_b = client.get(f"/api/sessions/{sid_a}", headers=headers_b)
        assert get_b.status_code == 404

        # Multi-turn reproduction: vague goal -> clarify -> 3-night 6h -> add 2h report -> rebalance to 4h + 2h = 6h
        sid_repro = client.post("/api/sessions", headers=headers_a).json()["session"]["session_id"]
        try:
            r1 = client.post(
                "/api/chat",
                headers=headers_a,
                json={"session_id": sid_repro, "message": "帮我准备下周的期末考试", "demo_mode": True},
            )
            assert r1.status_code == 200
            assert r1.json()["session"]["plan"] is None

            r2 = client.post(
                "/api/chat",
                headers=headers_a,
                json={
                    "session_id": sid_repro,
                    "message": "本周二至周四每天 19:00–21:00 有空，总计最多 6 小时，安排期末核心复习",
                    "demo_mode": True,
                },
            )
            assert r2.status_code == 200
            t2 = r2.json()["session"]["plan"]["tasks"]
            assert len(t2) == 3
            assert sum(t["estimated_hours"] for t in t2) == 6.0
            assert all(t["time_slot"] == "19:00–21:00" for t in t2)

            r3 = client.post(
                "/api/chat",
                headers=headers_a,
                json={
                    "session_id": sid_repro,
                    "message": "另外我周五前还要交一份2小时的实验报告，保留三晚和6小时上限，将复习缩到4小时",
                    "demo_mode": True,
                },
            )
            assert r3.status_code == 200
            t3 = r3.json()["session"]["plan"]["tasks"]
            assert len(t3) == 3
            assert sum(t["estimated_hours"] for t in t3) == 6.0
            assert all(t["time_slot"] == "19:00–21:00" for t in t3)
            assert any("实验报告" in t["title"] for t in t3)
        finally:
            client.delete(f"/api/sessions/{sid_repro}", headers=headers_a)
    finally:
        client.delete(f"/api/sessions/{sid_a}", headers=headers_a)
