function getOrCreateClientId() {
  let cid = localStorage.getItem("tp_client_id");
  if (!cid) {
    cid = "u_" + Math.random().toString(36).slice(2, 12);
    localStorage.setItem("tp_client_id", cid);
  }
  return cid;
}

const state = {
  clientId: getOrCreateClientId(),
  currentSessionId: null,
  currentSession: null,
  hasEnvKey: false,
  pendingAttachment: null,
  drafts: {},
  generatingSessions: new Set(),
  boardView: "schedule",
  mobileTab: "chat",
  weekOffset: 0,
  selectedDate: null,
  showAllWeekDays: false,
  settings: {
    apiKey: localStorage.getItem("tp_api_key") || "",
    baseUrl: localStorage.getItem("tp_base_url") || "https://api.deepseek.com",
    model: localStorage.getItem("tp_model") || "deepseek-chat",
    demoMode: localStorage.getItem("tp_demo_mode") === "true",
  },
};

function apiFetch(url, options = {}) {
  const headers = { ...(options.headers || {}), "X-Client-Id": state.clientId };
  return fetch(url, { ...options, headers });
}

const els = {
  currentSessionTitle: document.getElementById("currentSessionTitle"),
  modeBadge: document.getElementById("modeBadge"),
  mobileModeStatus: document.getElementById("mobileModeStatus"),
  openHistoryBtn: document.getElementById("openHistoryBtn"),
  openSettingsBtn: document.getElementById("openSettingsBtn"),
  mobileMenuBtn: document.getElementById("mobileMenuBtn"),
  mobileMenuDropdown: document.getElementById("mobileMenuDropdown"),
  mobileHistoryBtn: document.getElementById("mobileHistoryBtn"),
  mobileSettingsBtn: document.getElementById("mobileSettingsBtn"),
  mobileTabs: document.querySelectorAll(".mobile-tab-btn"),
  workspace: document.getElementById("workspace"),

  chatMessages: document.getElementById("chatMessages"),
  composerContainer: document.getElementById("composerContainer"),
  emptyHeading: document.getElementById("emptyHeading"),
  mobilePlanReadyBar: document.getElementById("mobilePlanReadyBar"),
  viewPlanMobileBtn: document.getElementById("viewPlanMobileBtn"),
  sendErrorBar: document.getElementById("sendErrorBar"),
  sendErrorText: document.getElementById("sendErrorText"),
  retrySendBtn: document.getElementById("retrySendBtn"),
  attachmentBar: document.getElementById("attachmentBar"),
  attachmentLabel: document.getElementById("attachmentLabel"),
  removeAttachmentBtn: document.getElementById("removeAttachmentBtn"),
  chatForm: document.getElementById("chatForm"),
  chatInput: document.getElementById("chatInput"),
  fileInput: document.getElementById("fileInput"),
  uploadBtn: document.getElementById("uploadBtn"),
  sendBtn: document.getElementById("sendBtn"),
  quickPrompts: document.getElementById("quickPrompts"),

  planHeading: document.getElementById("planHeading"),
  planDateRange: document.getElementById("planDateRange"),
  prevWeekBtn: document.getElementById("prevWeekBtn"),
  todayWeekBtn: document.getElementById("todayWeekBtn"),
  nextWeekBtn: document.getElementById("nextWeekBtn"),
  allWeekDaysBtn: document.getElementById("allWeekDaysBtn"),
  viewSwitch: document.getElementById("viewSwitch"),
  exportMenuBtn: document.getElementById("exportMenuBtn"),
  exportDropdown: document.getElementById("exportDropdown"),
  exportIcsBtn: document.getElementById("exportIcsBtn"),
  exportMdBtn: document.getElementById("exportMdBtn"),
  weekStrip: document.getElementById("weekStrip"),
  exportErrorBar: document.getElementById("exportErrorBar"),
  exportErrorText: document.getElementById("exportErrorText"),
  retryExportBtn: document.getElementById("retryExportBtn"),
  emptyPlanNote: document.getElementById("emptyPlanNote"),
  planContent: document.getElementById("planContent"),
  scheduleSection: document.getElementById("scheduleSection"),
  scheduleBody: document.getElementById("scheduleBody"),
  todoSection: document.getElementById("todoSection"),
  todoMetaSummary: document.getElementById("todoMetaSummary"),
  statusFilter: document.getElementById("statusFilter"),
  todoList: document.getElementById("todoList"),

  drawerBackdrop: document.getElementById("drawerBackdrop"),
  historyDrawer: document.getElementById("historyDrawer"),
  closeDrawerBtn: document.getElementById("closeDrawerBtn"),
  newSessionBtn: document.getElementById("newSessionBtn"),
  sessionList: document.getElementById("sessionList"),

  settingsModal: document.getElementById("settingsModal"),
  closeSettingsBtn: document.getElementById("closeSettingsBtn"),
  saveSettingsBtn: document.getElementById("saveSettingsBtn"),
  clearKeyBtn: document.getElementById("clearKeyBtn"),
  demoModeToggle: document.getElementById("demoModeToggle"),
  apiKeyInput: document.getElementById("apiKeyInput"),
  baseUrlInput: document.getElementById("baseUrlInput"),
  modelInput: document.getElementById("modelInput"),
  envKeyHint: document.getElementById("envKeyHint"),
};

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function renderInlineMarkdown(text) {
  let out = text;
  out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/\*([^*]+)\*/g, "<em>$1</em>");
  out = out.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
  );
  return out;
}

function renderMarkdown(raw) {
  const escaped = escapeHtml(raw || "");
  const codeBlocks = [];
  const withPlaceholders = escaped.replace(/```([\w-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push(`<pre><code>${code.trimEnd()}</code></pre>`);
    return `@@CODEBLOCK_${idx}@@`;
  });

  const lines = withPlaceholders.split(/\r?\n/);
  const html = [];
  let i = 0;

  while (i < lines.length) {
    const trimmed = lines[i].trim();
    if (!trimmed) { i++; continue; }

    if (trimmed.startsWith("@@CODEBLOCK_") && trimmed.endsWith("@@")) {
      html.push(codeBlocks[Number(trimmed.slice(12, -2))] || "");
      i++;
      continue;
    }

    if (/^(-{3,}|\*{3,})$/.test(trimmed)) { html.push("<hr />"); i++; continue; }

    const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      html.push(`<h${hMatch[1].length}>${renderInlineMarkdown(hMatch[2])}</h${hMatch[1].length}>`);
      i++;
      continue;
    }

    if (trimmed.startsWith("|") && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const parseCells = (r) => r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
      const headers = parseCells(trimmed);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) { rows.push(parseCells(lines[i])); i++; }
      const ths = headers.map((h) => `<th>${renderInlineMarkdown(h)}</th>`).join("");
      const trs = rows.map((r) => `<tr>${r.map((c) => `<td>${renderInlineMarkdown(c)}</td>`).join("")}</tr>`).join("");
      html.push(`<div class="md-table-wrap"><table><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`);
      continue;
    }

    if (trimmed.startsWith("&gt;")) {
      const q = [];
      while (i < lines.length && lines[i].trim().startsWith("&gt;")) {
        q.push(renderInlineMarkdown(lines[i].trim().replace(/^&gt;\s?/, "")));
        i++;
      }
      html.push(`<blockquote>${q.join("<br />")}</blockquote>`);
      continue;
    }

    if (/^[-*+]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(`<li>${renderInlineMarkdown(lines[i].trim().replace(/^[-*+]\s+/, ""))}</li>`);
        i++;
      }
      html.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(`<li>${renderInlineMarkdown(lines[i].trim().replace(/^\d+\.\s+/, ""))}</li>`);
        i++;
      }
      html.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    const para = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith("#") &&
      !lines[i].trim().startsWith("|") &&
      !lines[i].trim().startsWith("&gt;") &&
      !/^[-*+]\s+/.test(lines[i].trim()) &&
      !/^\d+\.\s+/.test(lines[i].trim()) &&
      !lines[i].trim().startsWith("@@CODEBLOCK_")
    ) {
      para.push(renderInlineMarkdown(lines[i].trim()));
      i++;
    }
    html.push(`<p>${para.join("<br />")}</p>`);
  }

  return `<div class="md-body">${html.join("")}</div>`;
}

function detectProviderName(baseUrl) {
  const url = (baseUrl || "").toLowerCase();
  if (url.includes("bigmodel.cn")) return "智谱";
  if (url.includes("deepseek.com")) return "DeepSeek";
  if (url.includes("siliconflow")) return "硅基流动";
  if (url.includes("dashscope.aliyuncs.com")) return "通义千问";
  if (url.includes("generativelanguage.googleapis.com")) return "Gemini";
  if (url.includes("moonshot.cn")) return "Kimi";
  return "AI";
}

function updateModeBadge() {
  const isLive = !state.settings.demoMode && (Boolean(state.settings.apiKey.trim()) || state.hasEnvKey);
  const provider = detectProviderName(state.settings.baseUrl);
  const label = isLive ? `${provider} · ${state.settings.model}` : "演示模式";
  els.modeBadge.textContent = label;
  els.modeBadge.classList.toggle("is-live", isLive);
  els.mobileModeStatus.textContent = `当前：${label}`;
}

function toIsoDate(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function getWeekMonday(offsetWeeks = 0) {
  const today = new Date();
  const dayOfWeek = today.getDay();
  const mondayOffset = dayOfWeek === 0 ? -6 : 1 - dayOfWeek;
  const monday = new Date(today);
  monday.setDate(today.getDate() + mondayOffset + offsetWeeks * 7);
  monday.setHours(0, 0, 0, 0);
  return monday;
}

function renderWeekStrip(taskDatesSet = new Set()) {
  const todayIso = toIsoDate(new Date());
  const monday = getWeekMonday(state.weekOffset);

  const names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
  const sunday = new Date(monday);
  sunday.setDate(monday.getDate() + 6);

  els.planDateRange.textContent = `${String(monday.getMonth() + 1).padStart(2, "0")}/${String(monday.getDate()).padStart(2, "0")} – ${String(sunday.getMonth() + 1).padStart(2, "0")}/${String(sunday.getDate()).padStart(2, "0")}`;
  els.allWeekDaysBtn.classList.toggle("active", state.showAllWeekDays);
  els.allWeekDaysBtn.setAttribute("aria-pressed", String(state.showAllWeekDays));

  els.weekStrip.innerHTML = "";
  for (let i = 0; i < 7; i++) {
    const d = new Date(monday);
    d.setDate(monday.getDate() + i);
    const iso = toIsoDate(d);
    const isToday = iso === todayIso;
    const isSelected = !state.showAllWeekDays && state.selectedDate === iso;
    const hasTasks = taskDatesSet.has(iso);

    const cell = document.createElement("button");
    cell.type = "button";
    cell.className = `week-day-cell ${isToday ? "is-today" : ""} ${isSelected ? "is-selected" : ""} ${hasTasks ? "has-tasks" : ""}`;
    cell.setAttribute("aria-pressed", String(isSelected));
    cell.setAttribute("aria-label", `${iso} ${names[i]}${isToday ? "，今天" : ""}${hasTasks ? "，有日程" : ""}`);
    if (isToday) cell.setAttribute("aria-current", "date");
    cell.innerHTML = `
      <span class="week-day-name">${names[i]}</span>
      <span class="week-day-num">${String(d.getDate()).padStart(2, "0")}</span>
      <span class="week-day-marker" aria-hidden="true">${isToday ? "今天" : hasTasks ? "有日程" : ""}</span>
    `;
    cell.addEventListener("click", () => {
      const keepFocus = document.activeElement === cell;
      state.showAllWeekDays = false;
      state.selectedDate = iso;
      renderBoard(state.currentSession?.plan);
      if (keepFocus) els.weekStrip.children[i].focus({ preventScroll: true });
    });
    els.weekStrip.appendChild(cell);
  }
}

async function fetchConfigStatus() {
  const res = await fetch("/api/config/status");
  const data = await res.json();
  state.hasEnvKey = Boolean(data.has_env_key);
  if (!localStorage.getItem("tp_base_url") && data.default_base_url) state.settings.baseUrl = data.default_base_url;
  if (!localStorage.getItem("tp_model") && data.default_model) state.settings.model = data.default_model;
  updateModeBadge();
}

async function loadSessions() {
  const res = await apiFetch("/api/sessions");
  const data = await res.json();
  renderSessionList(data.sessions || []);

  if (!state.currentSessionId) {
    if (data.sessions && data.sessions.length > 0) {
      await selectSession(data.sessions[0].session_id);
    } else {
      await createNewSession();
    }
  }
}

function renderSessionList(sessions) {
  els.sessionList.innerHTML = "";
  sessions.forEach((s) => {
    const item = document.createElement("div");
    item.className = `session-item ${s.session_id === state.currentSessionId ? "active" : ""}`;
    item.innerHTML = `
      <span class="session-item-title">${escapeHtml(s.title)}</span>
      <button type="button" class="session-del-btn" title="删除">&times;</button>
    `;
    item.addEventListener("click", (e) => {
      if (e.target.classList.contains("session-del-btn")) {
        deleteSession(s.session_id);
      } else {
        selectSession(s.session_id);
        closeHistoryDrawer();
      }
    });
    els.sessionList.appendChild(item);
  });
}

function saveCurrentDraft() {
  if (!state.currentSessionId) return;
  state.drafts[state.currentSessionId] = {
    text: els.chatInput.value,
    attachment: state.pendingAttachment,
  };
}

function restoreDraftForSession(sessionId) {
  const saved = state.drafts[sessionId] || { text: "", attachment: null };
  els.chatInput.value = saved.text || "";
  state.pendingAttachment = saved.attachment || null;
  if (state.pendingAttachment) {
    els.attachmentLabel.textContent = `已导入：${state.pendingAttachment.filename}（${state.pendingAttachment.charCount} 字）`;
    els.attachmentBar.classList.remove("hidden");
  } else {
    els.fileInput.value = "";
    els.attachmentBar.classList.add("hidden");
    els.attachmentLabel.textContent = "";
  }
  els.sendErrorBar.classList.add("hidden");
  syncComposerBusyState();
}

function syncComposerBusyState() {
  const isBusy = Boolean(state.currentSessionId && state.generatingSessions.has(state.currentSessionId));
  els.sendBtn.disabled = isBusy;
  els.sendBtn.textContent = isBusy ? "生成中..." : "生成计划";
}

async function createNewSession() {
  saveCurrentDraft();
  const res = await apiFetch("/api/sessions", { method: "POST" });
  const data = await res.json();
  state.currentSession = data.session;
  state.currentSessionId = data.session.session_id;
  restoreDraftForSession(state.currentSessionId);
  renderAll();
  await refreshSessionListOnly();
}

async function refreshSessionListOnly() {
  const res = await apiFetch("/api/sessions");
  const data = await res.json();
  renderSessionList(data.sessions || []);
}

async function selectSession(sessionId) {
  saveCurrentDraft();
  const res = await apiFetch(`/api/sessions/${sessionId}`);
  if (!res.ok) return;
  const data = await res.json();
  state.currentSession = data.session;
  state.currentSessionId = data.session.session_id;
  restoreDraftForSession(state.currentSessionId);
  renderAll();
  await refreshSessionListOnly();
}

async function deleteSession(sessionId) {
  await apiFetch(`/api/sessions/${sessionId}`, { method: "DELETE" });
  if (state.currentSessionId === sessionId) {
    state.currentSessionId = null;
    state.currentSession = null;
  }
  await loadSessions();
}

function renderAll() {
  const session = state.currentSession;
  if (!session) return;
  els.currentSessionTitle.textContent = session.title || "本周计划";
  renderMessages(session.messages || []);
  renderBoard(session.plan);
}

function renderMessages(messages) {
  const isEmpty = messages.length === 0;
  els.chatMessages.classList.toggle("hidden", isEmpty);
  els.composerContainer.classList.toggle("is-empty", isEmpty);
  els.emptyHeading.classList.toggle("hidden", !isEmpty);

  if (isEmpty) {
    els.chatMessages.innerHTML = "";
    return;
  }

  els.chatMessages.innerHTML = "";
  messages.forEach((m) => {
    const div = document.createElement("div");
    div.className = `msg ${m.role}`;
    if (m.role === "assistant") {
      div.innerHTML = renderMarkdown(m.content);
    } else {
      div.textContent = m.content;
    }

    if (m.role === "assistant" && Array.isArray(m.trace) && m.trace.length > 0) {
      const details = document.createElement("details");
      details.className = "trace-box";
      details.innerHTML = `<summary>推理与工具调用（${m.trace.length} 步）</summary>`;
      const list = document.createElement("div");
      list.className = "trace-list";

      m.trace.forEach((t) => {
        const item = document.createElement("div");
        item.className = "trace-item";
        const detailStr = typeof t.detail === "string" ? t.detail : JSON.stringify(t.detail, null, 2);
        item.innerHTML = `
          <div><span class="trace-tag">${escapeHtml(t.type)}</span><strong>${escapeHtml(t.name)}</strong></div>
          <pre class="trace-detail">${escapeHtml(detailStr)}</pre>
        `;
        list.appendChild(item);
      });

      details.appendChild(list);
      div.appendChild(details);
    }

    els.chatMessages.appendChild(div);
  });
  els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
}

const WEEKDAYS_ZH = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

function formatDayHeading(dateStr) {
  if (!dateStr || !/^\d{4}-\d{2}-\d{2}$/.test(dateStr)) return { weekday: "待排期", mmdd: dateStr || "-" };
  const d = new Date(`${dateStr}T00:00:00`);
  if (Number.isNaN(d.getTime())) return { weekday: "待排期", mmdd: dateStr };
  return {
    weekday: WEEKDAYS_ZH[d.getDay()],
    mmdd: `${dateStr.slice(5, 7)}/${dateStr.slice(8, 10)}`,
  };
}

function formatHourClock(h) {
  const hrs = Math.floor(h);
  const mins = Math.round((h - hrs) * 60);
  return `${String(hrs).padStart(2, "0")}:${String(mins).padStart(2, "0")}`;
}

function assignFallbackSlot(cursorHour, durationHours) {
  let start = cursorHour;
  if (start >= 12 && start < 13) start = 13;
  if (start >= 18 && start < 19) start = 19;
  if (start >= 22) start = 19;
  const dur = Math.max(0.5, Math.min(4, Number(durationHours) || 1));
  const end = Math.min(22.5, start + dur);
  return { label: `${formatHourClock(start)}–${formatHourClock(end)}`, nextCursor: end + 0.5 };
}

function applyBoardVisibility() {
  const hasPlan = Boolean(state.currentSession?.plan?.tasks?.length);
  els.mobilePlanReadyBar.classList.toggle("hidden", !hasPlan);
  els.emptyPlanNote.classList.toggle("hidden", hasPlan);
  els.planContent.classList.toggle("hidden", !hasPlan);
  els.exportMenuBtn.disabled = !hasPlan;

  if (!hasPlan) return;
  els.scheduleSection.classList.toggle("hidden", state.boardView === "todo");
  els.todoSection.classList.toggle("hidden", state.boardView === "schedule");
  els.planContent.classList.toggle("is-split", state.boardView === "both");
}

function renderBoard(plan) {
  if (!plan || !Array.isArray(plan.tasks) || plan.tasks.length === 0) {
    els.planHeading.textContent = "";
    els.planHeading.classList.add("hidden");
    renderWeekStrip(new Set());
    applyBoardVisibility();
    return;
  }

  els.planHeading.textContent = plan.goal;
  els.planHeading.classList.toggle("hidden", !plan.goal);
  applyBoardVisibility();

  const todayIso = toIsoDate(new Date());
  const grouped = new Map();
  const taskDatesSet = new Set();
  plan.tasks.forEach((t) => {
    const k = t.due_date || "待排期";
    if (k !== "待排期") taskDatesSet.add(k);
    if (!grouped.has(k)) grouped.set(k, []);
    grouped.get(k).push(t);
  });

  // Auto-select a sensible day on initial plan load
  const weekStart = getWeekMonday(state.weekOffset);
  const weekDays = Array.from({ length: 7 }, (_, i) => {
    const d = new Date(weekStart);
    d.setDate(weekStart.getDate() + i);
    return toIsoDate(d);
  });

  if (!state.selectedDate || !weekDays.includes(state.selectedDate)) {
    if (weekDays.includes(todayIso) && grouped.has(todayIso)) {
      state.selectedDate = todayIso;
    } else {
      const firstInWeek = weekDays.find((d) => grouped.has(d));
      if (firstInWeek) {
        state.selectedDate = firstInWeek;
      } else {
        // If current week has no tasks at all, jump to the week of the earliest scheduled task
        const firstScheduled = Array.from(taskDatesSet).sort()[0];
        if (firstScheduled && state.weekOffset === 0) {
          const targetDate = new Date(`${firstScheduled}T00:00:00`);
          const curMon = getWeekMonday(0);
          const diffDays = Math.floor((targetDate - curMon) / 86400000);
          state.weekOffset = Math.floor(diffDays / 7);
          state.selectedDate = firstScheduled;
        } else {
          state.selectedDate = weekDays.includes(todayIso) ? todayIso : weekDays[0];
        }
      }
    }
  }

  renderWeekStrip(taskDatesSet);

  const visibleWeekDays = Array.from({ length: 7 }, (_, i) => {
    const mon = getWeekMonday(state.weekOffset);
    const d = new Date(mon);
    d.setDate(mon.getDate() + i);
    return toIsoDate(d);
  });

  const datesToRender = state.showAllWeekDays
    ? visibleWeekDays.filter((d) => grouped.has(d))
    : [state.selectedDate];

  const catLabels = { fixed: "固定", deadline: "限期", life: "生活" };
  els.scheduleBody.innerHTML = "";

  const nonEmptyDates = datesToRender.filter((d) => grouped.has(d));
  if (nonEmptyDates.length === 0) {
    const { weekday, mmdd } = formatDayHeading(state.selectedDate || "");
    const emptyDay = document.createElement("div");
    emptyDay.className = "todo-empty-state";
    emptyDay.innerHTML = `
      <span>${state.showAllWeekDays ? "本周暂无日程安排" : `${weekday}（${mmdd}）暂无日程安排`}</span>
      <button type="button" class="btn-secondary-sm show-week-all-btn">查看本周全部</button>
    `;
    emptyDay.querySelector(".show-week-all-btn").addEventListener("click", () => {
      state.showAllWeekDays = true;
      renderBoard(state.currentSession?.plan);
    });
    els.scheduleBody.appendChild(emptyDay);
  } else {
    nonEmptyDates.forEach((dateKey) => {
      const { weekday, mmdd } = formatDayHeading(dateKey);
      const isToday = dateKey === todayIso;
      const groupEl = document.createElement("div");
      groupEl.className = "schedule-day-group";
      groupEl.innerHTML = `
        <div class="schedule-day-header">
          <span class="schedule-day-title">${escapeHtml(weekday)}</span>
          <span class="schedule-day-date">${escapeHtml(mmdd)}</span>
          ${isToday ? '<span class="today-tag">今天</span>' : ""}
        </div>
      `;

      let cursorHour = 8;
      grouped.get(dateKey).forEach((task) => {
        let slotText = task.time_slot;
        if (!slotText) {
          const auto = assignFallbackSlot(cursorHour, task.estimated_hours);
          slotText = auto.label;
          cursorHour = auto.nextCursor;
        }

        const row = document.createElement("button");
        row.type = "button";
        row.className = `schedule-row ${task.status === "done" ? "done" : ""}`;
        row.title = "点击切换完成状态";
        row.setAttribute("aria-pressed", String(task.status === "done"));
        row.dataset.taskId = task.id;
        row.innerHTML = `
          <span class="schedule-time">${escapeHtml(slotText)}</span>
          <span class="schedule-task-name">${escapeHtml(task.title)}</span>
          <span class="schedule-cat-label" data-category="${escapeHtml(task.category)}">${catLabels[task.category] || "限期"}</span>
        `;
        row.addEventListener("click", () => updateTaskStatus(task.id, task.status === "done" ? "todo" : "done"));
        groupEl.appendChild(row);
      });

      els.scheduleBody.appendChild(groupEl);
    });
  }

  // Render To-Do Checklist
  const total = plan.tasks.length;
  const done = plan.tasks.filter((t) => t.status === "done").length;
  const totalHours = plan.tasks.reduce((acc, t) => acc + (Number(t.estimated_hours) || 0), 0);
  els.todoMetaSummary.textContent = `已完成 ${done}/${total} · 共 ${totalHours.toFixed(1)}h`;

  const filter = els.statusFilter.value;
  const visible = filter === "all" ? plan.tasks : plan.tasks.filter((t) => t.status === filter);
  els.todoList.innerHTML = "";

  if (visible.length === 0) {
    const emptyEl = document.createElement("div");
    emptyEl.className = "todo-empty-state";
    const msg = filter === "done" ? "还没有已完成的任务" : "当前筛选下没有任务";
    emptyEl.innerHTML = `
      <span>${msg}</span>
      <button type="button" class="btn-secondary-sm show-all-todos-btn">查看全部</button>
    `;
    emptyEl.querySelector(".show-all-todos-btn").addEventListener("click", () => {
      els.statusFilter.value = "all";
      renderBoard(state.currentSession?.plan);
    });
    els.todoList.appendChild(emptyEl);
    return;
  }

  visible.forEach((task) => {
    const cbId = `todo-cb-${task.id}`;
    const row = document.createElement("div");
    row.className = `todo-row ${task.status === "done" ? "done" : ""}`;
    row.innerHTML = `
      <input type="checkbox" id="${escapeHtml(cbId)}" class="todo-checkbox" ${task.status === "done" ? "checked" : ""} />
      <div class="todo-row-body">
        <div class="todo-row-top">
          <label for="${escapeHtml(cbId)}" class="todo-row-title todo-row-label">${escapeHtml(task.title)}</label>
          <span class="todo-row-meta">${escapeHtml(task.due_date || "")} · ${task.estimated_hours}h</span>
        </div>
        ${task.description ? `<div class="todo-row-desc">${escapeHtml(task.description)}</div>` : ""}
      </div>
    `;
    row.querySelector(".todo-checkbox").addEventListener("change", (e) => {
      updateTaskStatus(task.id, e.target.checked ? "done" : "todo");
    });
    els.todoList.appendChild(row);
  });
}

async function updateTaskStatus(taskId, status) {
  if (!state.currentSessionId) return;
  const focusedRow = document.activeElement;
  const res = await apiFetch(`/api/sessions/${state.currentSessionId}/tasks/${taskId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status }),
  });
  if (res.ok) {
    const data = await res.json();
    const keepFocus = document.activeElement === focusedRow && focusedRow?.dataset.taskId === taskId;
    state.currentSession = data.session;
    renderBoard(state.currentSession.plan);
    if (keepFocus) els.scheduleBody.querySelector(`[data-task-id="${CSS.escape(taskId)}"]`)?.focus({ preventScroll: true });
  }
}

function clearAttachment() {
  state.pendingAttachment = null;
  els.fileInput.value = "";
  els.attachmentBar.classList.add("hidden");
  els.attachmentLabel.textContent = "";
}

async function handleFileSelected(file) {
  if (!file) return;
  els.uploadBtn.disabled = true;
  els.uploadBtn.textContent = "解析中...";
  try {
    const formData = new FormData();
    formData.append("file", file);
    const res = await fetch("/api/upload", { method: "POST", body: formData });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "文件解析失败");
    state.pendingAttachment = { filename: data.filename, charCount: data.char_count, content: data.content };
    els.attachmentLabel.textContent = `已导入：${data.filename}（${data.char_count} 字）`;
    els.attachmentBar.classList.remove("hidden");
  } catch (err) {
    alert(`导入失败：${err.message}`);
    clearAttachment();
  } finally {
    els.uploadBtn.disabled = false;
    els.uploadBtn.textContent = "导入文件";
  }
}

async function sendMessage(text) {
  const targetSessionId = state.currentSessionId;
  let userText = text.trim();
  const attachment = state.pendingAttachment;
  if (!userText && !attachment) return;
  if (!userText && attachment) {
    userText = `请根据我导入的文件《${attachment.filename}》的内容，帮我拆解并制定详细的任务规划。`;
  }

  const fullPrompt = attachment
    ? `${userText}\n\n以下是导入文件《${attachment.filename}》的提取内容：\n---\n${attachment.content}\n---`
    : userText;

  if (targetSessionId) {
    state.drafts[targetSessionId] = { text: userText, attachment };
    state.generatingSessions.add(targetSessionId);
  }
  els.sendErrorBar.classList.add("hidden");
  syncComposerBusyState();

  try {
    const res = await apiFetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: targetSessionId,
        message: fullPrompt,
        api_key: state.settings.demoMode ? null : (state.settings.apiKey || null),
        base_url: state.settings.baseUrl || null,
        model: state.settings.model || null,
        demo_mode: state.settings.demoMode,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "请求失败");

    const returnedId = data.session.session_id;
    delete state.drafts[targetSessionId];
    delete state.drafts[returnedId];

    // Only update active view & clear composer if user is STILL on the originating session
    if (state.currentSessionId === targetSessionId || state.currentSessionId === returnedId) {
      clearAttachment();
      els.chatInput.value = "";
      state.currentSession = data.session;
      state.currentSessionId = returnedId;
      renderAll();
    }
    await refreshSessionListOnly();
  } catch (err) {
    if (state.currentSessionId === targetSessionId) {
      els.sendErrorText.textContent = `发送失败（${err.message}），内容已保留`;
      els.sendErrorBar.classList.remove("hidden");
    }
  } finally {
    if (targetSessionId) {
      state.generatingSessions.delete(targetSessionId);
    }
    syncComposerBusyState();
  }
}

let lastFocusBeforeOverlay = null;

function openHistoryDrawer() {
  lastFocusBeforeOverlay = document.activeElement;
  els.drawerBackdrop.classList.remove("hidden");
  els.historyDrawer.classList.remove("hidden");
  els.newSessionBtn.focus();
}

function closeHistoryDrawer() {
  els.drawerBackdrop.classList.add("hidden");
  els.historyDrawer.classList.add("hidden");
  if (lastFocusBeforeOverlay && typeof lastFocusBeforeOverlay.focus === "function") {
    lastFocusBeforeOverlay.focus();
    lastFocusBeforeOverlay = null;
  }
}

function openSettingsModal() {
  lastFocusBeforeOverlay = document.activeElement;
  els.demoModeToggle.checked = state.settings.demoMode;
  els.apiKeyInput.value = state.settings.apiKey;
  els.baseUrlInput.value = state.settings.baseUrl;
  els.modelInput.value = state.settings.model;
  els.envKeyHint.textContent = state.hasEnvKey
    ? "检测到后端 .env 已配置默认密钥（此处留空将使用默认配置）。"
    : "未检测到 .env 配置，可在此填写或开启免 Key 演示模式。";
  els.settingsModal.classList.remove("hidden");
  els.demoModeToggle.focus();
}

function closeSettingsModal() {
  els.settingsModal.classList.add("hidden");
  if (lastFocusBeforeOverlay && typeof lastFocusBeforeOverlay.focus === "function") {
    lastFocusBeforeOverlay.focus();
    lastFocusBeforeOverlay = null;
  }
}

function switchMobileTab(tab) {
  state.mobileTab = tab;
  els.mobileTabs.forEach((button) => {
    const active = button.dataset.mobileTab === tab;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  els.workspace.classList.toggle("mobile-view-chat", tab === "chat");
  els.workspace.classList.toggle("mobile-view-plan", tab === "plan");
}

// Event bindings
els.openHistoryBtn.addEventListener("click", openHistoryDrawer);
els.closeDrawerBtn.addEventListener("click", closeHistoryDrawer);
els.drawerBackdrop.addEventListener("click", closeHistoryDrawer);
els.newSessionBtn.addEventListener("click", async () => {
  await createNewSession();
  closeHistoryDrawer();
});

els.openSettingsBtn.addEventListener("click", openSettingsModal);
els.closeSettingsBtn.addEventListener("click", closeSettingsModal);
els.clearKeyBtn.addEventListener("click", () => {
  els.apiKeyInput.value = "";
  state.settings.apiKey = "";
  localStorage.removeItem("tp_api_key");
  updateModeBadge();
});
els.saveSettingsBtn.addEventListener("click", () => {
  state.settings.demoMode = els.demoModeToggle.checked;
  state.settings.apiKey = els.apiKeyInput.value.trim();
  state.settings.baseUrl = els.baseUrlInput.value.trim() || "https://api.deepseek.com";
  state.settings.model = els.modelInput.value.trim() || "deepseek-chat";
  localStorage.setItem("tp_demo_mode", String(state.settings.demoMode));
  if (state.settings.apiKey) {
    localStorage.setItem("tp_api_key", state.settings.apiKey);
  } else {
    localStorage.removeItem("tp_api_key");
  }
  localStorage.setItem("tp_base_url", state.settings.baseUrl);
  localStorage.setItem("tp_model", state.settings.model);
  updateModeBadge();
  closeSettingsModal();
});

// Keyboard support: Escape closes modal/drawer; Tab trapped inside open settings modal
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!els.settingsModal.classList.contains("hidden")) {
      e.preventDefault();
      closeSettingsModal();
    } else if (!els.historyDrawer.classList.contains("hidden")) {
      e.preventDefault();
      closeHistoryDrawer();
    }
    return;
  }

  if (e.key === "Tab" && !els.settingsModal.classList.contains("hidden")) {
    const focusables = Array.from(
      els.settingsModal.querySelectorAll("button, input, select, textarea, [tabindex]:not([tabindex='-1'])")
    ).filter((el) => !el.disabled && el.offsetParent !== null);
    if (focusables.length === 0) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }
});

els.mobileMenuBtn.addEventListener("click", (e) => {
  e.stopPropagation();
  els.mobileMenuDropdown.classList.toggle("hidden");
});
els.mobileHistoryBtn.addEventListener("click", () => {
  els.mobileMenuDropdown.classList.add("hidden");
  openHistoryDrawer();
});
els.mobileSettingsBtn.addEventListener("click", () => {
  els.mobileMenuDropdown.classList.add("hidden");
  openSettingsModal();
});

els.mobileTabs.forEach((btn) => {
  btn.addEventListener("click", () => switchMobileTab(btn.dataset.mobileTab));
});
els.viewPlanMobileBtn.addEventListener("click", () => {
  switchMobileTab("plan");
  document.querySelector('[data-mobile-tab="plan"]').focus({ preventScroll: true });
});

els.prevWeekBtn.addEventListener("click", () => {
  state.weekOffset -= 1;
  state.selectedDate = null;
  renderBoard(state.currentSession?.plan);
});
els.nextWeekBtn.addEventListener("click", () => {
  state.weekOffset += 1;
  state.selectedDate = null;
  renderBoard(state.currentSession?.plan);
});
els.todayWeekBtn.addEventListener("click", () => {
  state.weekOffset = 0;
  state.showAllWeekDays = false;
  state.selectedDate = toIsoDate(new Date());
  renderBoard(state.currentSession?.plan);
});
els.allWeekDaysBtn.addEventListener("click", () => {
  state.showAllWeekDays = !state.showAllWeekDays;
  renderBoard(state.currentSession?.plan);
});

els.viewSwitch.addEventListener("click", (e) => {
  const btn = e.target.closest(".seg-btn");
  if (!btn) return;
  state.boardView = btn.dataset.view;
  els.viewSwitch.querySelectorAll(".seg-btn").forEach((b) => {
    const active = b.dataset.view === state.boardView;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", String(active));
  });
  applyBoardVisibility();
});

els.statusFilter.addEventListener("change", () => renderBoard(state.currentSession?.plan));

els.exportMenuBtn.addEventListener("click", (e) => {
  e.stopPropagation();
  els.exportDropdown.classList.toggle("hidden");
});
let lastExportAction = null;

async function downloadExportFile(url, fallbackFilename) {
  lastExportAction = () => downloadExportFile(url, fallbackFilename);
  els.exportErrorBar.classList.add("hidden");
  try {
    const res = await apiFetch(url);
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try {
        const errData = await res.json();
        if (errData.detail) msg = errData.detail;
      } catch (_) {}
      throw new Error(msg);
    }
    const blob = await res.blob();
    const objectUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = fallbackFilename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  } catch (err) {
    els.exportErrorText.textContent = `导出失败（${err.message}）`;
    els.exportErrorBar.classList.remove("hidden");
  }
}

els.exportIcsBtn.addEventListener("click", () => {
  els.exportDropdown.classList.add("hidden");
  if (state.currentSessionId) {
    downloadExportFile(`/api/sessions/${state.currentSessionId}/export.ics`, `plan_${state.currentSessionId}.ics`);
  }
});
els.exportMdBtn.addEventListener("click", () => {
  els.exportDropdown.classList.add("hidden");
  if (state.currentSessionId) {
    downloadExportFile(`/api/sessions/${state.currentSessionId}/export`, `plan_${state.currentSessionId}.md`);
  }
});
els.retryExportBtn.addEventListener("click", () => {
  if (typeof lastExportAction === "function") lastExportAction();
});

document.addEventListener("click", () => {
  els.mobileMenuDropdown.classList.add("hidden");
  els.exportDropdown.classList.add("hidden");
});

els.uploadBtn.addEventListener("click", () => els.fileInput.click());
els.fileInput.addEventListener("change", (e) => {
  const file = e.target.files?.[0];
  if (file) handleFileSelected(file);
});
els.removeAttachmentBtn.addEventListener("click", clearAttachment);

els.retrySendBtn.addEventListener("click", () => sendMessage(els.chatInput.value));

els.chatForm.addEventListener("submit", (e) => {
  e.preventDefault();
  sendMessage(els.chatInput.value);
});
els.chatInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendMessage(els.chatInput.value);
  }
});

els.quickPrompts.addEventListener("click", (e) => {
  const chip = e.target.closest(".prompt-link");
  if (chip) {
    els.chatInput.value = chip.dataset.prompt || "";
    els.chatInput.focus();
  }
});

(async function init() {
  renderWeekStrip();
  await fetchConfigStatus();
  await loadSessions();
})();
