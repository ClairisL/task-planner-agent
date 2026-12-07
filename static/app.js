const state = {
  currentSessionId: null,
  currentSession: null,
  hasEnvKey: false,
  pendingAttachment: null,
  settings: {
    apiKey: localStorage.getItem("tp_api_key") || "",
    baseUrl: localStorage.getItem("tp_base_url") || "https://api.deepseek.com",
    model: localStorage.getItem("tp_model") || "deepseek-chat",
    demoMode: localStorage.getItem("tp_demo_mode") === "true",
  },
};

const els = {
  workspaceLayout: document.getElementById("workspaceLayout"),
  toggleSidebarBtn: document.getElementById("toggleSidebarBtn"),
  sessionList: document.getElementById("sessionList"),
  newSessionBtn: document.getElementById("newSessionBtn"),
  currentSessionTitle: document.getElementById("currentSessionTitle"),
  chatMessages: document.getElementById("chatMessages"),
  chatForm: document.getElementById("chatForm"),
  chatInput: document.getElementById("chatInput"),
  sendBtn: document.getElementById("sendBtn"),
  fileInput: document.getElementById("fileInput"),
  uploadBtn: document.getElementById("uploadBtn"),
  attachmentBar: document.getElementById("attachmentBar"),
  attachmentLabel: document.getElementById("attachmentLabel"),
  removeAttachmentBtn: document.getElementById("removeAttachmentBtn"),
  quickPrompts: document.getElementById("quickPrompts"),
  planSummaryText: document.getElementById("planSummaryText"),
  statusFilter: document.getElementById("statusFilter"),
  exportBtn: document.getElementById("exportBtn"),
  exportIcsBtn: document.getElementById("exportIcsBtn"),
  statsBar: document.getElementById("statsBar"),
  statProgress: document.getElementById("statProgress"),
  statCount: document.getElementById("statCount"),
  statHours: document.getElementById("statHours"),
  progressTrack: document.getElementById("progressTrack"),
  progressFill: document.getElementById("progressFill"),
  taskBoard: document.getElementById("taskBoard"),
  modeBadge: document.getElementById("modeBadge"),
  settingsModal: document.getElementById("settingsModal"),
  openSettingsBtn: document.getElementById("openSettingsBtn"),
  closeSettingsBtn: document.getElementById("closeSettingsBtn"),
  saveSettingsBtn: document.getElementById("saveSettingsBtn"),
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
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    if (trimmed.startsWith("@@CODEBLOCK_") && trimmed.endsWith("@@")) {
      const idx = Number(trimmed.slice(12, -2));
      html.push(codeBlocks[idx] || "");
      i++;
      continue;
    }

    // Horizontal rule
    if (/^(-{3,}|\*{3,})$/.test(trimmed)) {
      html.push("<hr />");
      i++;
      continue;
    }

    // Headings
    const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      const level = hMatch[1].length;
      html.push(`<h${level}>${renderInlineMarkdown(hMatch[2])}</h${level}>`);
      i++;
      continue;
    }

    // Markdown Table
    if (
      trimmed.startsWith("|") &&
      i + 1 < lines.length &&
      /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])
    ) {
      const parseCells = (row) =>
        row
          .trim()
          .replace(/^\|/, "")
          .replace(/\|$/, "")
          .split("|")
          .map((c) => c.trim());

      const headers = parseCells(trimmed);
      i += 2; // skip header & separator
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        rows.push(parseCells(lines[i]));
        i++;
      }

      const ths = headers.map((h) => `<th>${renderInlineMarkdown(h)}</th>`).join("");
      const trs = rows
        .map(
          (r) =>
            `<tr>${r.map((c) => `<td>${renderInlineMarkdown(c)}</td>`).join("")}</tr>`
        )
        .join("");
      html.push(`<div class="md-table-wrap"><table><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`);
      continue;
    }

    // Blockquote
    if (trimmed.startsWith("&gt;")) {
      const quoteLines = [];
      while (i < lines.length && lines[i].trim().startsWith("&gt;")) {
        quoteLines.push(renderInlineMarkdown(lines[i].trim().replace(/^&gt;\s?/, "")));
        i++;
      }
      html.push(`<blockquote>${quoteLines.join("<br />")}</blockquote>`);
      continue;
    }

    // Unordered list
    if (/^[-*+]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(`<li>${renderInlineMarkdown(lines[i].trim().replace(/^[-*+]\s+/, ""))}</li>`);
        i++;
      }
      html.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(`<li>${renderInlineMarkdown(lines[i].trim().replace(/^\d+\.\s+/, ""))}</li>`);
        i++;
      }
      html.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    // Paragraph
    const paraLines = [];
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
      paraLines.push(renderInlineMarkdown(lines[i].trim()));
      i++;
    }
    html.push(`<p>${paraLines.join("<br />")}</p>`);
  }

  return `<div class="md-body">${html.join("")}</div>`;
}

function updateModeBadge() {
  const isLive = !state.settings.demoMode && (Boolean(state.settings.apiKey.trim()) || state.hasEnvKey);
  els.modeBadge.textContent = isLive ? `DeepSeek · ${state.settings.model}` : "免 Key 演示模式";
  els.modeBadge.className = `mode-badge ${isLive ? "live" : "demo"}`;
}

async function fetchConfigStatus() {
  const res = await fetch("/api/config/status");
  const data = await res.json();
  state.hasEnvKey = Boolean(data.has_env_key);
  if (!localStorage.getItem("tp_base_url") && data.default_base_url) {
    state.settings.baseUrl = data.default_base_url;
  }
  if (!localStorage.getItem("tp_model") && data.default_model) {
    state.settings.model = data.default_model;
  }
  updateModeBadge();
}

async function loadSessions() {
  const res = await fetch("/api/sessions");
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
      <button class="session-del-btn" title="删除会话">&times;</button>
    `;
    item.addEventListener("click", (e) => {
      if (e.target.classList.contains("session-del-btn")) {
        deleteSession(s.session_id);
      } else {
        selectSession(s.session_id);
      }
    });
    els.sessionList.appendChild(item);
  });
}

async function createNewSession() {
  const res = await fetch("/api/sessions", { method: "POST" });
  const data = await res.json();
  state.currentSession = data.session;
  state.currentSessionId = data.session.session_id;
  renderAll();
  await refreshSessionListOnly();
}

async function refreshSessionListOnly() {
  const res = await fetch("/api/sessions");
  const data = await res.json();
  renderSessionList(data.sessions || []);
}

async function selectSession(sessionId) {
  const res = await fetch(`/api/sessions/${sessionId}`);
  if (!res.ok) return;
  const data = await res.json();
  state.currentSession = data.session;
  state.currentSessionId = data.session.session_id;
  renderAll();
  await refreshSessionListOnly();
}

async function deleteSession(sessionId) {
  await fetch(`/api/sessions/${sessionId}`, { method: "DELETE" });
  if (state.currentSessionId === sessionId) {
    state.currentSessionId = null;
    state.currentSession = null;
  }
  await loadSessions();
}

function renderAll() {
  const session = state.currentSession;
  if (!session) return;
  els.currentSessionTitle.textContent = session.title || "新任务规划";
  renderMessages(session.messages || []);
  renderBoard(session.plan);
}

function renderMessages(messages) {
  els.chatMessages.innerHTML = "";
  if (messages.length === 0) {
    const welcome = document.createElement("div");
    welcome.className = "msg assistant";
    welcome.innerHTML = renderMarkdown(
      "你好！我是你的 **AI 任务规划智能体**。\n\n告诉我你的目标、截止时间或每天可用时间，我会：\n- 自动感知当前日期并拆解为可执行子任务\n- 评估总工时与优先级依赖\n- 支持直接导出为 **Markdown 清单** 或 **日历日程 (.ics)** 提醒"
    );
    els.chatMessages.appendChild(welcome);
    return;
  }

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
      details.innerHTML = `<summary>查看智能体推理与工具调用轨迹（${m.trace.length} 步）</summary>`;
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

function renderBoard(plan) {
  if (!plan || !Array.isArray(plan.tasks) || plan.tasks.length === 0) {
    els.planSummaryText.textContent = "暂无规划，请在左侧输入目标";
    els.statsBar.classList.add("hidden");
    els.progressTrack.classList.add("hidden");
    els.exportBtn.disabled = true;
    els.exportIcsBtn.disabled = true;
    els.taskBoard.innerHTML = `
      <div class="empty-board">
        <div class="empty-icon">📋</div>
        <p>智能体生成规划后，这里会实时展示可交互的任务清单、优先级、依赖关系与工时统计，并支持一键导入手机/电脑日历。</p>
      </div>`;
    return;
  }

  els.planSummaryText.textContent = plan.summary || plan.goal;
  els.statsBar.classList.remove("hidden");
  els.progressTrack.classList.remove("hidden");
  els.exportBtn.disabled = false;
  els.exportIcsBtn.disabled = false;

  const total = plan.tasks.length;
  const done = plan.tasks.filter((t) => t.status === "done").length;
  const pct = total ? Math.round((done / total) * 100) : 0;
  const totalHours = plan.tasks.reduce((acc, t) => acc + (Number(t.estimated_hours) || 0), 0);

  els.statProgress.textContent = `${pct}%`;
  els.statCount.textContent = `${done} / ${total}`;
  els.statHours.textContent = `${totalHours.toFixed(1)}h`;
  els.progressFill.style.width = `${pct}%`;

  const filter = els.statusFilter.value;
  const visibleTasks = filter === "all" ? plan.tasks : plan.tasks.filter((t) => t.status === filter);

  els.taskBoard.innerHTML = "";
  const priorityLabel = { high: "高优先", medium: "中优先", low: "低优先" };

  visibleTasks.forEach((task) => {
    const card = document.createElement("div");
    card.className = `task-card ${task.status === "done" ? "done" : ""}`;
    const deps = task.dependencies && task.dependencies.length ? `依赖: ${task.dependencies.join(", ")}` : "";

    card.innerHTML = `
      <div class="task-top">
        <div class="task-title-wrap">
          <span class="task-id">${escapeHtml(task.id)}</span>
          <span class="task-title">${escapeHtml(task.title)}</span>
        </div>
        <select class="task-status-select" data-task-id="${escapeHtml(task.id)}">
          <option value="todo" ${task.status === "todo" ? "selected" : ""}>待办</option>
          <option value="in_progress" ${task.status === "in_progress" ? "selected" : ""}>进行中</option>
          <option value="done" ${task.status === "done" ? "selected" : ""}>已完成</option>
        </select>
      </div>
      ${task.description ? `<div class="task-desc">${escapeHtml(task.description)}</div>` : ""}
      <div class="task-meta">
        <span class="badge ${task.priority}">${priorityLabel[task.priority] || task.priority}</span>
        <span class="meta-pill">${escapeHtml(task.phase)}</span>
        <span class="meta-pill">⏱ ${task.estimated_hours}h</span>
        ${task.due_date ? `<span class="meta-pill">📅 ${escapeHtml(task.due_date)}</span>` : ""}
        ${deps ? `<span class="meta-pill">${escapeHtml(deps)}</span>` : ""}
      </div>
    `;

    card.querySelector(".task-status-select").addEventListener("change", (e) => {
      updateTaskStatus(task.id, e.target.value);
    });
    els.taskBoard.appendChild(card);
  });
}

async function updateTaskStatus(taskId, status) {
  if (!state.currentSessionId) return;
  const res = await fetch(`/api/sessions/${state.currentSessionId}/tasks/${taskId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status }),
  });
  if (res.ok) {
    const data = await res.json();
    state.currentSession = data.session;
    renderBoard(state.currentSession.plan);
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
    const res = await fetch("/api/upload", {
      method: "POST",
      body: formData,
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "文件解析失败");
    }

    state.pendingAttachment = {
      filename: data.filename,
      charCount: data.char_count,
      content: data.content,
    };
    els.attachmentLabel.textContent = `📎 已导入：${data.filename}（${data.char_count} 字）`;
    els.attachmentBar.classList.remove("hidden");
  } catch (err) {
    alert(`导入失败：${err.message}`);
    clearAttachment();
  } finally {
    els.uploadBtn.disabled = false;
    els.uploadBtn.textContent = "📎 导入文件";
  }
}

async function sendMessage(text) {
  let userText = text.trim();
  const attachment = state.pendingAttachment;
  if (!userText && !attachment) return;

  if (!userText && attachment) {
    userText = `请根据我导入的文件《${attachment.filename}》的内容，帮我拆解并制定详细的任务规划。`;
  }

  const displayContent = attachment
    ? `${userText}\n\n[附件: ${attachment.filename} (${attachment.charCount} 字)]`
    : userText;

  const fullPrompt = attachment
    ? `${userText}\n\n以下是导入文件《${attachment.filename}》的提取内容：\n---\n${attachment.content}\n---`
    : userText;

  clearAttachment();
  els.sendBtn.disabled = true;
  els.chatInput.value = "";

  if (state.currentSession) {
    state.currentSession.messages.push({ role: "user", content: displayContent, trace: [] });
    renderMessages(state.currentSession.messages);
  }

  const loadingBubble = document.createElement("div");
  loadingBubble.className = "msg assistant";
  loadingBubble.textContent = "智能体正在思考并调用规划工具...";
  els.chatMessages.appendChild(loadingBubble);
  els.chatMessages.scrollTop = els.chatMessages.scrollHeight;

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: state.currentSessionId,
        message: fullPrompt,
        api_key: state.settings.apiKey || null,
        base_url: state.settings.baseUrl || null,
        model: state.settings.model || null,
        demo_mode: state.settings.demoMode,
      }),
    });

    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "请求失败");
    }

    state.currentSession = data.session;
    state.currentSessionId = data.session.session_id;
    renderAll();
    await refreshSessionListOnly();
  } catch (err) {
    loadingBubble.textContent = `调用出错：${err.message}\n提示：请检查 DeepSeek API Key 是否正确，或在右上角「API 设置」中开启演示模式。`;
  } finally {
    els.sendBtn.disabled = false;
  }
}

// Event bindings
els.toggleSidebarBtn.addEventListener("click", () => {
  els.workspaceLayout.classList.toggle("sidebar-collapsed");
});

els.newSessionBtn.addEventListener("click", createNewSession);
els.statusFilter.addEventListener("change", () => renderBoard(state.currentSession?.plan));

els.exportBtn.addEventListener("click", () => {
  if (!state.currentSessionId) return;
  window.open(`/api/sessions/${state.currentSessionId}/export`, "_blank");
});

els.exportIcsBtn.addEventListener("click", () => {
  if (!state.currentSessionId) return;
  window.open(`/api/sessions/${state.currentSessionId}/export.ics`, "_blank");
});

els.uploadBtn.addEventListener("click", () => {
  els.fileInput.click();
});

els.fileInput.addEventListener("change", (e) => {
  const file = e.target.files?.[0];
  if (file) handleFileSelected(file);
});

els.removeAttachmentBtn.addEventListener("click", clearAttachment);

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
  if (e.target.classList.contains("chip")) {
    sendMessage(e.target.dataset.prompt);
  }
});

// Settings modal
els.openSettingsBtn.addEventListener("click", () => {
  els.demoModeToggle.checked = state.settings.demoMode;
  els.apiKeyInput.value = state.settings.apiKey;
  els.baseUrlInput.value = state.settings.baseUrl;
  els.modelInput.value = state.settings.model;
  els.envKeyHint.textContent = state.hasEnvKey
    ? "检测到后端 .env 已配置 DEEPSEEK_API_KEY（留空此处将默认使用 .env 中的 Key）。"
    : "未检测到 .env 配置，请在此填写或开启免 Key 演示模式。";
  els.settingsModal.classList.remove("hidden");
});

els.closeSettingsBtn.addEventListener("click", () => {
  els.settingsModal.classList.add("hidden");
});

els.saveSettingsBtn.addEventListener("click", () => {
  state.settings.demoMode = els.demoModeToggle.checked;
  state.settings.apiKey = els.apiKeyInput.value.trim();
  state.settings.baseUrl = els.baseUrlInput.value.trim() || "https://api.deepseek.com";
  state.settings.model = els.modelInput.value.trim() || "deepseek-chat";

  localStorage.setItem("tp_demo_mode", String(state.settings.demoMode));
  localStorage.setItem("tp_api_key", state.settings.apiKey);
  localStorage.setItem("tp_base_url", state.settings.baseUrl);
  localStorage.setItem("tp_model", state.settings.model);

  updateModeBadge();
  els.settingsModal.classList.add("hidden");
});

(async function init() {
  await fetchConfigStatus();
  await loadSessions();
})();
