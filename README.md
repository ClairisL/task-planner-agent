# TaskPilot · AI 任务规划智能体

一个基于 **DeepSeek 大模型 + ReAct 工具调用（Function Calling）+ 本地状态记忆** 构建的任务规划智能体（Task Planning Agent），适用于 AI 智能体课程作业展示与日常个人目标拆解。

---

## 1. 核心架构设计

智能体采用经典的 **Perception → Planning → Tool Use → Memory** 闭环架构：

```mermaid
flowchart LR
    U[用户输入目标/调整指令] --> A[TaskPlanningAgent 推理循环]
    M[(SessionMemory JSON 持久化)] <--> A
    A -->|Function Calling| T1[get_current_datetime 获取真实时间]
    A -->|Function Calling| T2[create_plan WBS 结构化拆解]
    A -->|Function Calling| T3[add_tasks / update_task 动态调整]
    A -->|Function Calling| T4[calculate_workload 工时与进度校验]
    A -->|Function Calling| T5[export_plan_markdown 导出文档]
    A --> UI[Web 界面：对话 + 推理轨迹 + 交互式任务看板]
```

### 智能体关键能力
1. **真实时间感知**：调用 `get_current_datetime` 获取当前日期及未来 7 天对照表，自动推算合理截止日期。
2. **结构化任务拆解（WBS）**：通过 `create_plan` 将自然语言目标拆解为带阶段（`phase`）、优先级（`high/medium/low`）、预估工时（`estimated_hours`）、前置依赖（`dependencies`）的子任务列表。
3. **工作量与进度校验**：通过 `calculate_workload` 实时核算总工时、剩余工时和完成百分比。
4. **多轮增量调整与记忆持久化**：会话历史与任务看板状态自动保存在 `data/sessions/`，支持在对话中说“把 T1 标为完成”或直接在右侧看板下拉修改状态。
5. **可观测性（Agent Trace）**：前端每条回复下方可展开查看完整的 `thought → tool_call → tool_result → answer` 推理轨迹，方便课程答辩演示原理。
6. **双模式运行**：支持填入 **DeepSeek API Key** 真实推理，也内置**免 Key 演示模式**用于离线调试或课堂保底演示。

---

## 2. 目录结构

```text
智能体/
├── app.py                  # FastAPI 后端服务与 REST API
├── agent/
│   ├── models.py           # 任务、计划、推理轨迹、会话数据模型
│   ├── memory.py           # JSON 会话与计划持久化存储
│   ├── tools.py            # 工具 Schema 定义与 Python 执行器
│   └── core.py             # ReAct / Function Calling 智能体核心循环
├── static/
│   ├── index.html          # 三栏式 Web 界面
│   ├── style.css           # 界面样式
│   └── app.js              # 前端交互、看板渲染与设置管理
├── tests/
│   └── test_agent.py       # 单元测试与端到端 API 测试
├── data/                   # 运行时生成的会话与导出文件
├── .env.example            # 环境变量示例
├── requirements.txt        # Python 依赖列表
└── start.bat               # Windows 一键启动脚本
```

---

## 3. 快速启动

### 方式一：双击一键启动（推荐）
直接双击文件夹中的 **`start.bat`**，会自动启动服务并打开浏览器访问 `http://127.0.0.1:8000`。

### 方式二：命令行启动
```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

### 配置 DeepSeek API Key
* **方法 A（界面配置）**：打开网页左下角 **「API 设置」**，填入你的 DeepSeek API Key（`sk-...`）并保存即可。
* **方法 B（配置文件）**：复制 `.env.example` 为 `.env`，填入 `DEEPSEEK_API_KEY=你的密钥`。

---

## 4. 运行测试

```bash
python -m pytest -v
```

---

## 5. 云端部署（彻底脱离电脑，手机随时访问）

项目已内置 `Dockerfile`（自动适配云平台注入的 `PORT` 环境变量）和 `.gitignore`：

1. 将本文件夹推送到你的 **GitHub 仓库**（`.env` 和 `data/` 已被 `.gitignore` 排除，不会泄露密钥）。
2. 在 **Zeabur / Render / Railway** 新建服务，选择该 GitHub 仓库（自动识别 `Dockerfile`）。
3. 在云平台环境变量中填入：
   * `DEEPSEEK_API_KEY`：你的 DeepSeek 密钥
4. 部署完成后即可获得一个公网 `https://xxx` 网址，手机浏览器直接打开即可使用，并可随时导出 `.ics` 日程到手机日历。

---

## 6. 接入飞书机器人（在飞书里发消息直接规划）

后端已内置飞书事件订阅接口 `POST /api/bot/feishu` 与通用 Webhook 接口 `POST /api/bot/webhook`：

1. 登录 [飞书开放平台](https://open.feishu.cn/) → 创建「企业自建应用」→ 开启 **机器人** 能力。
2. 在「权限管理」中开通 `im:message`（获取与发送单聊、群组消息）权限。
3. 将应用的 `App ID` 和 `App Secret` 填入云端环境变量 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`（可选填 `FEISHU_VERIFICATION_TOKEN`）。
4. 在「事件与回调」中将请求地址设为：`https://你的公网域名/api/bot/feishu`，并订阅事件 **`接收消息 (im.message.receive_v1)`**。
5. 发布应用版本后，在手机飞书里直接给机器人发消息，智能体就会自动回复规划，同时把最新任务同步保存到会话看板中！


