/* Clodo PT — Frontend Controller (Deep Olive + Warm Cream + Live Preview) */

(() => {
  "use strict";

  const MODEL_NAMES = {
    "gemini-4-neon": "Gemini Neon",
    "claude-opus-5.5": "Claude Opus (Medium)",
    "gemini-4-hydrogen": "Gemini Hydrogen",
  };

  const state = {
    clientId: Math.random().toString(36).slice(2, 12),
    conversationId: null,
    cwd: document.body.dataset.defaultCwd || "",
    conversations: [],
    streaming: false,
    activeRunId: null,
    abortController: null,
    browseCurrent: "",
    browseParent: "",
    previewMobile: false,
    previewLoaded: false,
    timerInterval: null,
    runStartTs: 0,
    pendingAttachments: [],
    lastClis: null,
    remoteLive: null,
    eventSource: null,
  };

  const els = {
    sidebar: document.getElementById("sidebar"),
    btnToggleSidebar: document.getElementById("btnToggleSidebar"),
    btnNewChat: document.getElementById("btnNewChat"),
    connDot: document.getElementById("connDot"),
    connText: document.getElementById("connText"),
    btnOpenProject: document.getElementById("btnOpenProject"),
    projectName: document.getElementById("projectName"),
    projectBranch: document.getElementById("projectBranch"),
    historyList: document.getElementById("historyList"),
    convCount: document.getElementById("convCount"),
    btnRefreshStatus: document.getElementById("btnRefreshStatus"),
    cliAgyDetail: document.getElementById("cliAgyDetail"),
    cliAgyBar: document.getElementById("cliAgyBar"),
    cliClaudeDetail: document.getElementById("cliClaudeDetail"),
    cliClaudeBar: document.getElementById("cliClaudeBar"),
    tailscaleDot: document.getElementById("tailscaleDot"),
    tailscaleDetail: document.getElementById("tailscaleDetail"),
    chatTitle: document.getElementById("chatTitle"),
    chatSubtitle: document.getElementById("chatSubtitle"),
    btnGitDiff: document.getElementById("btnGitDiff"),
    btnTogglePreview: document.getElementById("btnTogglePreview"),
    btnStop: document.getElementById("btnStop"),
    messagesViewport: document.getElementById("messagesViewport"),
    messagesList: document.getElementById("messagesList"),
    welcomeScreen: document.getElementById("welcomeScreen"),
    welcomeCwd: document.getElementById("welcomeCwd"),
    gitFooterLine: document.getElementById("gitFooterLine"),
    gitFooterText: document.getElementById("gitFooterText"),
    btnInlineDiff: document.getElementById("btnInlineDiff"),
    composerCard: document.getElementById("composerCard"),
    attachmentsBar: document.getElementById("attachmentsBar"),
    fileInput: document.getElementById("fileInput"),
    btnAttachFile: document.getElementById("btnAttachFile"),
    promptInput: document.getElementById("promptInput"),
    routingModeSelect: document.getElementById("routingModeSelect"),
    effortSelect: document.getElementById("effortSelect"),
    planOnlyToggle: document.getElementById("planOnlyToggle"),
    planOnlyWrap: document.getElementById("planOnlyWrap"),
    autoEscalateToggle: document.getElementById("autoEscalateToggle"),
    escalateToggleWrap: document.getElementById("escalateToggleWrap"),
    escalateToggleLabel: document.getElementById("escalateToggleLabel"),
    btnSend: document.getElementById("btnSend"),
    previewPane: document.getElementById("previewPane"),
    previewUrlInput: document.getElementById("previewUrlInput"),
    btnPreviewMode: document.getElementById("btnPreviewMode"),
    btnPreviewReload: document.getElementById("btnPreviewReload"),
    previewFrameShell: document.getElementById("previewFrameShell"),
    previewPlaceholder: document.getElementById("previewPlaceholder"),
    btnLoadPreview: document.getElementById("btnLoadPreview"),
    previewIframe: document.getElementById("previewIframe"),
    previewStatusText: document.getElementById("previewStatusText"),
    previewExtLink: document.getElementById("previewExtLink"),
    browseModal: document.getElementById("browseModal"),
    cwdInput: document.getElementById("cwdInput"),
    btnApplyCwd: document.getElementById("btnApplyCwd"),
    btnCloseBrowse: document.getElementById("btnCloseBrowse"),
    btnCancelBrowse: document.getElementById("btnCancelBrowse"),
    btnBrowseUp: document.getElementById("btnBrowseUp"),
    btnSelectBrowse: document.getElementById("btnSelectBrowse"),
    browseCurrentPath: document.getElementById("browseCurrentPath"),
    browseList: document.getElementById("browseList"),
    diffModal: document.getElementById("diffModal"),
    btnCloseDiff: document.getElementById("btnCloseDiff"),
    diffCwdLabel: document.getElementById("diffCwdLabel"),
    diffViewer: document.getElementById("diffViewer"),
  };

  // -------------------------------------------------------------------------
  // Safe HTML & Markdown Renderer
  // -------------------------------------------------------------------------

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderInline(text) {
    let out = escapeHtml(text);
    // Clean markdown links: http(s) -> clickable link, file:// -> crisp filename badge (no raw URL)
    out = out.replace(
      /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
      '<a class="inline-link" href="$2" target="_blank" rel="noopener">$1</a>'
    );
    out = out.replace(
      /\[([^\]]+)\]\((file:\/\/[^)\s]+)\)/g,
      '<code title="$2">$1</code>'
    );
    out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
    out = out.replace(/\*\*\*([^*]+)\*\*\*/g, "<strong><em>$1</em></strong>");
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
    return out;
  }

  function renderMarkdown(raw) {
    if (!raw) return "";
    const text = String(raw).replace(/\r\n/g, "\n");
    const codeBlocks = [];

    const withPlaceholders = text.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
      const idx = codeBlocks.length;
      const safeLang = escapeHtml(lang || "code");
      const safeCode = escapeHtml(code.replace(/\n$/, ""));
      codeBlocks.push(
        `<div class="code-block-wrap">` +
          `<div class="code-block-head"><span>${safeLang}</span>` +
          `<button class="btn-copy-code" type="button">Copy</button></div>` +
          `<pre><code>${safeCode}</code></pre></div>`
      );
      return `\u0000CODEBLOCK_${idx}\u0000`;
    });

    const lines = withPlaceholders.split("\n");
    const html = [];
    let listTag = null;

    function closeList() {
      if (listTag) {
        html.push(`</${listTag}>`);
        listTag = null;
      }
    }

    for (const line of lines) {
      const trimmed = line.trim();
      if (trimmed.startsWith("\u0000CODEBLOCK_")) {
        closeList();
        html.push(trimmed);
        continue;
      }
      if (/^---+$/.test(trimmed)) {
        closeList();
        html.push("<hr />");
        continue;
      }
      const heading = trimmed.match(/^(#{1,4})\s+(.*)$/);
      if (heading) {
        closeList();
        const level = Math.min(heading[1].length, 3);
        html.push(`<h${level}>${renderInline(heading[2])}</h${level}>`);
        continue;
      }
      const ul = trimmed.match(/^[-*•]\s+(.*)$/);
      if (ul) {
        if (listTag !== "ul") { closeList(); html.push("<ul>"); listTag = "ul"; }
        html.push(`<li>${renderInline(ul[1])}</li>`);
        continue;
      }
      const ol = trimmed.match(/^\d+\.\s+(.*)$/);
      if (ol) {
        if (listTag !== "ol") { closeList(); html.push("<ol>"); listTag = "ol"; }
        html.push(`<li>${renderInline(ol[1])}</li>`);
        continue;
      }
      const bq = trimmed.match(/^>\s+(.*)$/);
      if (bq) {
        closeList();
        html.push(`<blockquote>${renderInline(bq[1])}</blockquote>`);
        continue;
      }
      if (trimmed === "") {
        closeList();
        continue;
      }
      closeList();
      html.push(`<p>${renderInline(line)}</p>`);
    }
    closeList();

    let joined = html.join("\n");
    codeBlocks.forEach((blockHtml, idx) => {
      joined = joined.replace(`\u0000CODEBLOCK_${idx}\u0000`, blockHtml);
    });
    return joined;
  }

  function folderBasename(path) {
    const parts = String(path || "").split(/[\\/]/).filter(Boolean);
    return parts.pop() || path || "workspace";
  }

  function scrollToBottom() {
    els.messagesViewport.scrollTop = els.messagesViewport.scrollHeight;
  }

  // -------------------------------------------------------------------------
  // Status, Project & Git
  // -------------------------------------------------------------------------

  function updateProjectHeader(cwd, git) {
    els.projectName.textContent = `Project: ${folderBasename(cwd)}`;
    if (els.welcomeCwd) els.welcomeCwd.textContent = cwd;

    if (!git || !git.is_repo) {
      els.projectBranch.textContent = "branch: no git";
      els.btnGitDiff.classList.add("hidden");
      els.gitFooterLine.classList.add("hidden");
      return;
    }

    els.projectBranch.textContent = `branch: ${git.branch}`;
    if (git.dirty) {
      els.btnGitDiff.classList.remove("hidden");
      els.gitFooterLine.classList.remove("hidden");
      els.gitFooterText.textContent = `${git.changed_count} git change(s) ready on ${git.branch}`;
    } else {
      els.btnGitDiff.classList.add("hidden");
      els.gitFooterLine.classList.add("hidden");
    }
  }

  function applyQuotaDisplay(clis, quotas) {
    if (!clis) return;
    const q = quotas || {};

    const agy = clis.agy;
    const neonQ = q["gemini-4-neon"];
    if (!agy.installed) {
      els.cliAgyDetail.textContent = agy.detail;
      els.cliAgyDetail.classList.remove("limited");
      els.cliAgyBar.style.width = "14%";
      els.cliAgyBar.className = "meter-fill missing";
    } else if (neonQ && neonQ.limited) {
      els.cliAgyDetail.textContent = `Limite · ${neonQ.reset_label || "temporaire"}`;
      els.cliAgyDetail.classList.add("limited");
      els.cliAgyBar.style.width = "15%";
      els.cliAgyBar.className = "meter-fill limited";
    } else {
      els.cliAgyDetail.textContent = agy.detail;
      els.cliAgyDetail.classList.remove("limited");
      els.cliAgyBar.style.width = "88%";
      els.cliAgyBar.className = "meter-fill";
    }

    const claude = clis.claude;
    const opusQ = q["claude-opus-5.5"];
    if (!claude.installed) {
      els.cliClaudeDetail.textContent = claude.detail;
      els.cliClaudeDetail.classList.remove("limited");
      els.cliClaudeBar.style.width = "14%";
      els.cliClaudeBar.className = "meter-fill missing";
    } else if (opusQ && opusQ.limited) {
      els.cliClaudeDetail.textContent = `Limite · ${opusQ.reset_label || "temporaire"}`;
      els.cliClaudeDetail.classList.add("limited");
      els.cliClaudeBar.style.width = "12%";
      els.cliClaudeBar.className = "meter-fill limited";
    } else {
      els.cliClaudeDetail.textContent = claude.detail;
      els.cliClaudeDetail.classList.remove("limited");
      els.cliClaudeBar.style.width = "84%";
      els.cliClaudeBar.className = "meter-fill";
    }
  }

  async function refreshStatus(forceRefresh = false) {
    try {
      const qs = `cwd=${encodeURIComponent(state.cwd)}${forceRefresh ? "&refresh=1" : ""}`;
      const res = await fetch(`/api/status?${qs}`);
      if (!res.ok) return;
      const data = await res.json();

      state.lastClis = data.clis;
      applyQuotaDisplay(data.clis, data.quotas);

      const bothReady = data.clis.agy.installed && data.clis.claude.installed;
      els.connDot.className = `conn-dot ${bothReady ? "ready" : "warning"}`;
      els.connText.textContent = bothReady ? "Connected" : "CLI check needed";

      const ts = data.tailscale || { connected: false, detail: "non installé" };
      els.tailscaleDot.className = `conn-dot ${ts.connected ? "ready" : "missing"}`;
      els.tailscaleDetail.textContent = ts.detail;

      updateProjectHeader(state.cwd, data.git);
    } catch {
      els.connDot.className = "conn-dot missing";
      els.connText.textContent = "Disconnected";
    }
  }

  async function applyCwd(newCwd) {
    const trimmed = (newCwd || "").trim();
    if (!trimmed) return;
    try {
      const res = await fetch("/api/cwd/validate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cwd: trimmed }),
      });
      const data = await res.json();
      if (!res.ok) {
        alert(data.detail || "Dossier invalide.");
        return;
      }
      state.cwd = data.cwd;
      els.cwdInput.value = data.cwd;
      updateProjectHeader(data.cwd, data.git);

      if (state.conversationId) {
        await fetch(`/api/conversations/${state.conversationId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ cwd: data.cwd }),
        });
        await loadConversationsList();
      }
      els.browseModal.classList.add("hidden");
    } catch {
      alert("Impossible de valider ce dossier.");
    }
  }

  // -------------------------------------------------------------------------
  // Conversations History
  // -------------------------------------------------------------------------

  async function loadConversationsList() {
    const res = await fetch("/api/conversations");
    if (!res.ok) return;
    const data = await res.json();
    state.conversations = data.conversations || [];
    els.convCount.textContent = String(state.conversations.length);
    renderHistoryList();
  }

  function renderHistoryList() {
    if (!state.conversations.length) {
      els.historyList.innerHTML = `<div class="history-empty">Aucune conversation</div>`;
      return;
    }
    els.historyList.innerHTML = "";
    for (const conv of state.conversations) {
      const item = document.createElement("div");
      item.className = `history-item${conv.id === state.conversationId ? " active" : ""}`;
      item.innerHTML = `
        <span class="history-item-title">${escapeHtml(conv.title)}</span>
        <button class="history-delete" title="Supprimer">✕</button>
      `;
      item.addEventListener("click", (e) => {
        if (e.target.closest(".history-delete")) return;
        openConversation(conv.id);
        els.sidebar.classList.remove("open");
      });
      item.querySelector(".history-delete").addEventListener("click", async (e) => {
        e.stopPropagation();
        await fetch(`/api/conversations/${conv.id}`, { method: "DELETE" });
        if (state.conversationId === conv.id) startNewConversation();
        await loadConversationsList();
      });
      els.historyList.appendChild(item);
    }
  }

  function startNewConversation() {
    state.conversationId = null;
    els.chatTitle.textContent = "Nouvelle session";
    els.chatSubtitle.textContent = "Active session";
    els.messagesList.innerHTML = "";
    els.messagesList.appendChild(els.welcomeScreen);
    els.welcomeScreen.classList.remove("hidden");
    renderHistoryList();
  }

  async function openConversation(convId) {
    const res = await fetch(`/api/conversations/${convId}`);
    if (!res.ok) return;
    const { conversation, active_run } = await res.json();
    state.conversationId = conversation.id;
    state.remoteLive = null;
    state.cwd = conversation.cwd || state.cwd;
    els.cwdInput.value = state.cwd;
    els.chatTitle.textContent = conversation.title || "Session";
    els.chatSubtitle.textContent = "Active session";

    els.messagesList.innerHTML = "";
    if (!conversation.messages || !conversation.messages.length) {
      els.messagesList.appendChild(els.welcomeScreen);
      els.welcomeScreen.classList.remove("hidden");
    } else {
      for (const msg of conversation.messages) {
        if (msg.role === "user") appendUserMessage(msg.content, msg.attachments || []);
        else appendCompletedAssistantMessage(msg);
      }
      scrollToBottom();
    }

    // If another device (PC/phone) is currently streaming in this conversation, attach live!
    if (active_run && !state.streaming) {
      attachRemoteLiveBlock(active_run);
    }

    renderHistoryList();
    refreshStatus();
  }

  // -------------------------------------------------------------------------
  // Messages & Clean Orchestration Plan Card
  // -------------------------------------------------------------------------

  function hideWelcome() {
    if (els.welcomeScreen && els.welcomeScreen.parentElement === els.messagesList) {
      els.welcomeScreen.classList.add("hidden");
    }
  }

  function appendUserMessage(content, attachments = []) {
    hideWelcome();
    const row = document.createElement("div");
    row.className = "msg-row user";
    let attHtml = "";
    if (attachments && attachments.length) {
      const items = attachments
        .map((att) => {
          const isImg = (att.mime_type || "").startsWith("image/");
          if (isImg && att.url) {
            return `<a href="${escapeHtml(att.url)}" target="_blank" rel="noopener"><img class="msg-att-img" src="${escapeHtml(att.url)}" alt="${escapeHtml(att.name)}" /></a>`;
          }
          return `<a class="msg-att-file" href="${escapeHtml(att.url || "#")}" target="_blank" rel="noopener">📎 ${escapeHtml(att.name || "fichier")}</a>`;
        })
        .join("");
      attHtml = `<div class="msg-attachments">${items}</div>`;
    }
    row.innerHTML = `<div class="msg-user-bubble">${attHtml}${escapeHtml(content)}</div>`;
    els.messagesList.appendChild(row);
    scrollToBottom();
  }

  // -------------------------------------------------------------------------
  // File & Image Attachments
  // -------------------------------------------------------------------------

  function renderPendingAttachments() {
    if (!state.pendingAttachments.length) {
      els.attachmentsBar.innerHTML = "";
      els.attachmentsBar.classList.add("hidden");
      return;
    }
    els.attachmentsBar.classList.remove("hidden");
    els.attachmentsBar.innerHTML = "";
    for (const att of state.pendingAttachments) {
      const chip = document.createElement("div");
      chip.className = "att-chip";
      const isImg = (att.mime_type || "").startsWith("image/");
      chip.innerHTML =
        (isImg && att.url ? `<img class="att-thumb" src="${escapeHtml(att.url)}" alt="" />` : `<span>📎</span>`) +
        `<span class="att-name" title="${escapeHtml(att.name)}">${escapeHtml(att.name)}</span>` +
        `<button class="att-remove" type="button" title="Retirer">✕</button>`;
      chip.querySelector(".att-remove").addEventListener("click", () => {
        state.pendingAttachments = state.pendingAttachments.filter((a) => a.id !== att.id);
        renderPendingAttachments();
      });
      els.attachmentsBar.appendChild(chip);
    }
  }

  async function uploadFiles(fileList) {
    for (const file of Array.from(fileList || [])) {
      if (state.pendingAttachments.length >= 6) break;
      if (file.size > 15 * 1024 * 1024) {
        alert(`Fichier trop volumineux (> 15 Mo) : ${file.name}`);
        continue;
      }
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("Lecture du fichier impossible."));
        reader.readAsDataURL(file);
      });
      const res = await fetch("/api/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          filename: file.name || "capture.png",
          content_base64: dataUrl,
          mime_type: file.type || "application/octet-stream",
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        alert(err.detail || "Erreur d'upload.");
        continue;
      }
      const { attachment } = await res.json();
      state.pendingAttachments.push(attachment);
      renderPendingAttachments();
    }
  }

  function buildPlanElement(plan, warning = null, openByDefault = true) {
    const details = document.createElement("details");
    details.className = "plan-details";
    if (openByDefault) details.open = true;

    const steps = plan.steps || [];
    const doneCount = steps.filter((s) => s.status === "done").length;

    details.innerHTML = `
      <summary class="plan-summary">
        <span class="plan-summary-left">
          <span class="plan-chevron">▸</span>
          <span>PLAN D'ORCHESTRATION</span>
        </span>
        <span class="plan-summary-meta">${doneCount}/${steps.length} done</span>
      </summary>
      <div class="plan-body">
        ${warning ? `<div class="plan-warning">${escapeHtml(warning)}</div>` : ""}
      </div>
    `;

    const body = details.querySelector(".plan-body");
    const statusLabels = {
      pending: "Pending",
      running: "Active",
      done: "Done",
      failed: "Failed",
      cancelled: "Stopped",
    };

    for (const step of steps) {
      const idx = String(step.id).padStart(2, "0");
      const modelName = MODEL_NAMES[step.model] || step.model_label || step.model;
      const stLabel = statusLabels[step.status] || "Pending";
      const dur = step.duration_ms != null ? ` · ${(step.duration_ms / 1000).toFixed(1)}s` : "";

      const line = document.createElement("div");
      line.className = `plan-step-line ${step.status || "pending"}`;
      line.innerHTML = `
        <span>${idx} / ${escapeHtml(modelName)} — ${escapeHtml(step.title)}</span>
        <span class="plan-step-status">(${stLabel}${dur})</span>
      `;
      body.appendChild(line);
    }
    return details;
  }

  function buildPlanReviewElement(plan, warning, onExecute, onCancel) {
    const card = document.createElement("div");
    card.className = "plan-details";

    const steps = plan.steps || [];
    card.innerHTML = `
      <div class="plan-summary">
        <span class="plan-summary-left">
          <span>PLAN D'ORCHESTRATION — À VALIDER</span>
        </span>
        <span class="plan-summary-meta">${steps.length} étape(s)</span>
      </div>
      <div class="plan-body">
        ${warning ? `<div class="plan-warning">${escapeHtml(warning)}</div>` : ""}
        <div class="plan-review-steps"></div>
        <div class="plan-review-actions">
          <button class="btn-outline btn-cancel-plan" type="button">Annuler</button>
          <button class="btn-send btn-sm btn-exec-plan" type="button">Exécuter le plan →</button>
        </div>
      </div>
    `;

    const stepsBox = card.querySelector(".plan-review-steps");
    steps.forEach((step) => {
      const idx = String(step.id).padStart(2, "0");
      const row = document.createElement("div");
      row.className = "plan-review-row";
      row.innerHTML = `
        <span class="plan-review-title">${idx} / ${escapeHtml(step.title)}</span>
        <select class="plan-review-select">
          <option value="gemini-4-hydrogen"${step.model === "gemini-4-hydrogen" ? " selected" : ""}>Gemini Hydrogen</option>
          <option value="gemini-4-neon"${step.model === "gemini-4-neon" ? " selected" : ""}>Gemini Neon</option>
          <option value="claude-opus-5.5"${step.model === "claude-opus-5.5" ? " selected" : ""}>Claude Opus 5.5</option>
        </select>
      `;
      const sel = row.querySelector("select");
      sel.addEventListener("change", () => {
        step.model = sel.value;
        step.model_label = MODEL_NAMES[sel.value] || sel.value;
        step.pre_rerouted_high = false;
      });
      stepsBox.appendChild(row);
    });

    card.querySelector(".btn-cancel-plan").addEventListener("click", () => onCancel(card));
    card.querySelector(".btn-exec-plan").addEventListener("click", () => onExecute(plan));
    return card;
  }

  function appendCompletedAssistantMessage(msg) {
    hideWelcome();
    const row = document.createElement("div");
    row.className = "msg-row assistant";
    const block = document.createElement("div");
    block.className = "msg-assistant-block";

    if (msg.plan && msg.plan.steps && msg.plan.steps.length) {
      block.appendChild(buildPlanElement(msg.plan, null, false));
    }

    const models = msg.models_used && msg.models_used.length ? msg.models_used : ["gemini-4-neon"];
    const lastModel = models[models.length - 1];
    const head = document.createElement("div");
    head.className = "model-heading";
    head.textContent = MODEL_NAMES[lastModel] || lastModel;
    block.appendChild(head);

    const contentEl = document.createElement("div");
    contentEl.className = "msg-content";
    contentEl.innerHTML = renderMarkdown(msg.content || "_Aucune sortie._");
    block.appendChild(contentEl);

    row.appendChild(block);
    els.messagesList.appendChild(row);
  }

  function createLiveAssistantBlock() {
    hideWelcome();
    const row = document.createElement("div");
    row.className = "msg-row assistant";
    const block = document.createElement("div");
    block.className = "msg-assistant-block";

    const planSlot = document.createElement("div");
    const headerBar = document.createElement("div");
    headerBar.className = "msg-model-bar";
    headerBar.innerHTML = `<span class="model-heading">Gemini Neon</span><span class="msg-status-note">Initialisation…</span>`;

    const contentEl = document.createElement("div");
    contentEl.className = "msg-content";

    block.appendChild(planSlot);
    block.appendChild(headerBar);
    block.appendChild(contentEl);
    row.appendChild(block);
    els.messagesList.appendChild(row);
    scrollToBottom();

    return { block, planSlot, headerBar, contentEl };
  }

  // -------------------------------------------------------------------------
  // SSE Streaming Chat
  // -------------------------------------------------------------------------

  function setStreamingUi(isStreaming) {
    state.streaming = isStreaming;
    els.btnSend.disabled = isStreaming;
    els.btnStop.disabled = !isStreaming;
    if (state.timerInterval) {
      clearInterval(state.timerInterval);
      state.timerInterval = null;
    }
    if (isStreaming) {
      state.runStartTs = performance.now();
      els.chatSubtitle.textContent = "Running CLI… (0.0s)";
      state.timerInterval = setInterval(() => {
        const elapsed = ((performance.now() - state.runStartTs) / 1000).toFixed(1);
        els.chatSubtitle.textContent = `Running CLI… (${elapsed}s)`;
      }, 200);
    } else {
      els.chatSubtitle.textContent = "Active session";
    }
  }

  async function consumeSseStream(endpoint, bodyPayload, live) {
    let currentPlan = null;
    let planWarning = null;
    let streamedMarkdown = "";

    setStreamingUi(true);
    state.abortController = new AbortController();

    function setLiveHeader(modelId, note = "") {
      const label = MODEL_NAMES[modelId] || "Gemini Neon";
      live.headerBar.innerHTML =
        `<span class="model-heading">${escapeHtml(label)}</span>` +
        (note ? `<span class="msg-status-note">${escapeHtml(note)}</span>` : "");
    }

    function rerenderLivePlan(open = true) {
      if (!currentPlan) return;
      const existing = live.planSlot.querySelector("details");
      const shouldBeOpen = existing ? existing.open : open;
      live.planSlot.innerHTML = "";
      live.planSlot.appendChild(buildPlanElement(currentPlan, planWarning, shouldBeOpen));
    }

    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: state.abortController.signal,
        body: JSON.stringify(bodyPayload),
      });

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || `Erreur serveur (${res.status})`);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const frames = buffer.split("\n\n");
        buffer = frames.pop() || "";

        for (const frame of frames) {
          const dataLine = frame.split("\n").find((ln) => ln.startsWith("data: "));
          if (!dataLine) continue;

          let evt;
          try { evt = JSON.parse(dataLine.slice(6)); } catch { continue; }

          switch (evt.type) {
            case "conversation":
              state.conversationId = evt.conversation_id;
              state.activeRunId = evt.run_id;
              if (evt.title) els.chatTitle.textContent = evt.title;
              loadConversationsList();
              break;

            case "status":
              setLiveHeader(evt.model || "gemini-4-neon", evt.message);
              break;

            case "plan_review": {
              currentPlan = evt.plan;
              planWarning = evt.warning || null;
              setLiveHeader("gemini-4-hydrogen", "En attente de validation du plan");
              live.planSlot.innerHTML = "";
              live.planSlot.appendChild(
                buildPlanReviewElement(
                  currentPlan,
                  planWarning,
                  (approvedPlan) => {
                    live.planSlot.innerHTML = "";
                    consumeSseStream(
                      "/api/chat/execute_plan",
                      {
                        conversation_id: state.conversationId,
                        client_id: state.clientId,
                        cwd: state.cwd,
                        plan: approvedPlan,
                        routing_mode: els.routingModeSelect.value,
                        effort: els.effortSelect.value,
                        auto_escalate: els.autoEscalateToggle.checked,
                      },
                      live
                    );
                  },
                  () => {
                    live.planSlot.innerHTML = "";
                    setLiveHeader("gemini-4-hydrogen", "Plan annulé");
                  }
                )
              );
              scrollToBottom();
              break;
            }

            case "plan":
              currentPlan = evt.plan;
              planWarning = evt.warning || null;
              rerenderLivePlan(true);
              scrollToBottom();
              break;

            case "step_start":
              setLiveHeader(evt.model, `Step ${evt.step_id}: ${evt.title}`);
              if (currentPlan) {
                const st = currentPlan.steps.find((s) => s.id === evt.step_id);
                if (st) {
                  st.status = "running";
                  st.model = evt.model;
                  if (evt.escalated) st.title = evt.title;
                }
                rerenderLivePlan(true);
              }
              if (currentPlan && currentPlan.steps.length > 1) {
                if (streamedMarkdown) streamedMarkdown += "\n\n---\n\n";
                streamedMarkdown += `### ${MODEL_NAMES[evt.model] || evt.model_label} — ${evt.title}\n\n`;
                live.contentEl.innerHTML = renderMarkdown(streamedMarkdown);
              }
              scrollToBottom();
              break;

            case "token":
              streamedMarkdown += evt.content;
              live.contentEl.innerHTML = renderMarkdown(streamedMarkdown);
              scrollToBottom();
              break;

            case "step_done":
              if (currentPlan) {
                const st = currentPlan.steps.find((s) => s.id === evt.step_id);
                if (st) {
                  st.status = evt.status;
                  st.duration_ms = evt.duration_ms;
                }
                rerenderLivePlan(true);
              }
              break;

            case "step_error":
            case "error": {
              const errEl = document.createElement("div");
              errEl.className = "msg-error";
              errEl.textContent = evt.message || "Erreur pendant l'exécution.";
              live.block.appendChild(errEl);
              scrollToBottom();
              break;
            }

            case "cancelled":
              setLiveHeader("gemini-4-neon", "Stopped");
              break;

            case "quota_update":
              if (evt.quotas && state.lastClis) {
                applyQuotaDisplay(state.lastClis, evt.quotas);
              }
              break;

            case "done": {
              currentPlan = evt.plan || currentPlan;
              rerenderLivePlan(true);
              live.contentEl.innerHTML = renderMarkdown(evt.content || streamedMarkdown || "_Terminé._");
              const lastModel =
                (evt.models_used && evt.models_used[evt.models_used.length - 1]) || "gemini-4-neon";
              setLiveHeader(lastModel, "");
              if (evt.quotas && state.lastClis) {
                applyQuotaDisplay(state.lastClis, evt.quotas);
              }
              if (evt.git) {
                updateProjectHeader(state.cwd, evt.git);
                if (state.previewLoaded && evt.git.dirty) {
                  reloadPreviewIframe();
                }
              }
              loadConversationsList();
              scrollToBottom();
              break;
            }
          }
        }
      }
    } catch (err) {
      if (err.name !== "AbortError") {
        const errEl = document.createElement("div");
        errEl.className = "msg-error";
        errEl.textContent = err.message || "Erreur réseau.";
        live.block.appendChild(errEl);
      }
    } finally {
      setStreamingUi(false);
      state.activeRunId = null;
      state.abortController = null;
    }
  }

  async function sendMessage() {
    if (state.streaming) return;
    const message = els.promptInput.value.trim();
    const attachmentsToSend = [...state.pendingAttachments];
    if (!message && !attachmentsToSend.length) return;
    const effectiveMsg = message || "Analyse la ou les pièces jointes fournies.";

    els.promptInput.value = "";
    state.pendingAttachments = [];
    renderPendingAttachments();
    autoResizeTextarea();
    appendUserMessage(effectiveMsg, attachmentsToSend);

    const live = createLiveAssistantBlock();
    const isStrict = els.routingModeSelect.value.startsWith("strict_");
    await consumeSseStream(
      "/api/chat/stream",
      {
        conversation_id: state.conversationId,
        client_id: state.clientId,
        message: effectiveMsg,
        cwd: state.cwd,
        routing_mode: els.routingModeSelect.value,
        effort: els.effortSelect.value,
        auto_escalate: els.autoEscalateToggle.checked,
        plan_only: !isStrict && els.planOnlyToggle.checked,
        attachments: attachmentsToSend,
      },
      live
    );
  }

  function stopCurrentRun() {
    if (state.activeRunId) {
      fetch(`/api/chat/cancel/${state.activeRunId}`, { method: "POST" }).catch(() => {});
    }
    if (state.abortController) state.abortController.abort();
  }

  // -------------------------------------------------------------------------
  // Live Preview Pane
  // -------------------------------------------------------------------------

  function normalizePreviewUrl(raw) {
    const trimmed = (raw || "").trim();
    if (!trimmed) return "";
    if (/^https?:\/\//i.test(trimmed)) return trimmed;
    return `http://${trimmed}`;
  }

  function loadPreviewUrl() {
    const url = normalizePreviewUrl(els.previewUrlInput.value);
    if (!url) return;
    els.previewUrlInput.value = url;
    els.previewExtLink.href = url;
    els.previewPlaceholder.classList.add("hidden");
    els.previewIframe.classList.remove("hidden");
    els.previewIframe.src = url;
    state.previewLoaded = true;
    els.previewStatusText.textContent = "Live reload active";
    try { localStorage.setItem("clodo_preview_url", url); } catch {}
  }

  function reloadPreviewIframe() {
    if (!state.previewLoaded || !els.previewIframe.src) return;
    const current = els.previewIframe.src;
    els.previewIframe.src = current;
  }

  // -------------------------------------------------------------------------
  // Project Browser & Git Diff Modals
  // -------------------------------------------------------------------------

  async function openBrowseModal(targetPath) {
    els.browseModal.classList.remove("hidden");
    els.cwdInput.value = state.cwd;
    await loadBrowseDirectory(targetPath ?? state.cwd);
  }

  async function loadBrowseDirectory(path) {
    els.browseList.innerHTML = `<div class="history-empty">Chargement…</div>`;
    const query = path ? `?path=${encodeURIComponent(path)}` : "";
    const res = await fetch(`/api/cwd/browse${query}`);
    if (!res.ok) {
      els.browseList.innerHTML = `<div class="history-empty">Impossible d'ouvrir ce dossier.</div>`;
      return;
    }
    const data = await res.json();
    state.browseCurrent = data.current || "";
    state.browseParent = data.parent ?? "";
    els.browseCurrentPath.textContent = state.browseCurrent || "Lecteurs";
    els.btnBrowseUp.disabled = data.parent === null;

    els.browseList.innerHTML = "";
    if (!data.directories.length) {
      els.browseList.innerHTML = `<div class="history-empty">Aucun sous-dossier.</div>`;
      return;
    }
    for (const dir of data.directories) {
      const btn = document.createElement("button");
      btn.className = "browse-item";
      btn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" /></svg><span>${escapeHtml(dir.name)}</span>`;
      btn.addEventListener("click", () => loadBrowseDirectory(dir.path));
      els.browseList.appendChild(btn);
    }
  }

  async function openDiffModal() {
    els.diffModal.classList.remove("hidden");
    els.diffCwdLabel.textContent = state.cwd;
    els.diffViewer.textContent = "Chargement du diff Git…";
    try {
      const res = await fetch(`/api/git/diff?cwd=${encodeURIComponent(state.cwd)}`);
      const data = await res.json();
      const raw = (data.diff || "").trim();
      if (!raw) {
        els.diffViewer.textContent = "Aucune modification suivie (git diff vide).";
        return;
      }
      els.diffViewer.innerHTML = raw
        .split("\n")
        .map((ln) => {
          const esc = escapeHtml(ln);
          if (ln.startsWith("+") && !ln.startsWith("+++")) return `<span class="diff-add">${esc}</span>`;
          if (ln.startsWith("-") && !ln.startsWith("---")) return `<span class="diff-del">${esc}</span>`;
          if (ln.startsWith("@@")) return `<span class="diff-hunk">${esc}</span>`;
          return esc;
        })
        .join("\n");
    } catch {
      els.diffViewer.textContent = "Impossible de récupérer le diff Git.";
    }
  }

  // -------------------------------------------------------------------------
  // Event Wiring
  // -------------------------------------------------------------------------

  function autoResizeTextarea() {
    els.promptInput.style.height = "auto";
    els.promptInput.style.height = `${Math.min(els.promptInput.scrollHeight, 180)}px`;
  }

  els.promptInput.addEventListener("input", autoResizeTextarea);
  els.promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  els.btnSend.addEventListener("click", sendMessage);
  els.btnStop.addEventListener("click", stopCurrentRun);
  els.btnNewChat.addEventListener("click", startNewConversation);
  els.btnRefreshStatus.addEventListener("click", () => refreshStatus(true));

  // File attach, paste image (Ctrl+V), and drag-and-drop
  els.btnAttachFile.addEventListener("click", () => els.fileInput.click());
  els.fileInput.addEventListener("change", () => {
    if (els.fileInput.files && els.fileInput.files.length) {
      uploadFiles(els.fileInput.files);
      els.fileInput.value = "";
    }
  });
  els.promptInput.addEventListener("paste", (e) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    const files = [];
    for (const item of items) {
      if (item.kind === "file") {
        const f = item.getAsFile();
        if (f) files.push(f);
      }
    }
    if (files.length) uploadFiles(files);
  });
  els.composerCard.addEventListener("dragover", (e) => {
    e.preventDefault();
    els.composerCard.classList.add("drag-over");
  });
  els.composerCard.addEventListener("dragleave", () => {
    els.composerCard.classList.remove("drag-over");
  });
  els.composerCard.addEventListener("drop", (e) => {
    e.preventDefault();
    els.composerCard.classList.remove("drag-over");
    if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files);
  });

  function syncRoutingModeUi() {
    const mode = els.routingModeSelect.value;
    const isStrict = mode.startsWith("strict_");
    els.autoEscalateToggle.disabled = isStrict;
    els.escalateToggleWrap.classList.toggle("disabled", isStrict);
    els.escalateToggleLabel.textContent = isStrict
      ? "Strict : 1 seul modèle"
      : "Auto-escalade Opus";
    els.planOnlyToggle.disabled = isStrict;
    els.planOnlyWrap.classList.toggle("disabled", isStrict);
  }

  // Persist user preferences in localStorage
  const VALID_MODES = ["auto_fast", "auto_neon", "strict_hydrogen", "strict_neon", "strict_opus"];
  try {
    const savedMode = localStorage.getItem("clodo_routing_mode");
    if (savedMode && VALID_MODES.includes(savedMode)) {
      els.routingModeSelect.value = savedMode;
    }
    const savedEffort = localStorage.getItem("clodo_effort");
    if (savedEffort && ["auto", "low", "medium", "high", "max"].includes(savedEffort)) {
      els.effortSelect.value = savedEffort;
    }
    const savedEsc = localStorage.getItem("clodo_auto_escalate");
    if (savedEsc !== null) {
      els.autoEscalateToggle.checked = savedEsc === "true";
    }
    const savedPreview = localStorage.getItem("clodo_preview_url");
    if (savedPreview) {
      els.previewUrlInput.value = savedPreview;
      els.previewExtLink.href = savedPreview;
    }
  } catch {}
  syncRoutingModeUi();

  els.routingModeSelect.addEventListener("change", () => {
    syncRoutingModeUi();
    try { localStorage.setItem("clodo_routing_mode", els.routingModeSelect.value); } catch {}
  });
  els.effortSelect.addEventListener("change", () => {
    try { localStorage.setItem("clodo_effort", els.effortSelect.value); } catch {}
  });
  els.autoEscalateToggle.addEventListener("change", () => {
    try { localStorage.setItem("clodo_auto_escalate", String(els.autoEscalateToggle.checked)); } catch {}
  });

  // Escape closes modals and mobile drawers
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      els.browseModal.classList.add("hidden");
      els.diffModal.classList.add("hidden");
      els.sidebar.classList.remove("open");
      els.previewPane.classList.remove("open");
    }
  });

  els.btnOpenProject.addEventListener("click", () => openBrowseModal(state.cwd));
  els.btnApplyCwd.addEventListener("click", () => applyCwd(els.cwdInput.value));
  els.cwdInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") applyCwd(els.cwdInput.value);
  });
  els.btnCloseBrowse.addEventListener("click", () => els.browseModal.classList.add("hidden"));
  els.btnCancelBrowse.addEventListener("click", () => els.browseModal.classList.add("hidden"));
  els.btnBrowseUp.addEventListener("click", () => loadBrowseDirectory(state.browseParent));
  els.btnSelectBrowse.addEventListener("click", async () => {
    if (state.browseCurrent) await applyCwd(state.browseCurrent);
  });

  els.btnGitDiff.addEventListener("click", openDiffModal);
  els.btnInlineDiff.addEventListener("click", openDiffModal);
  els.btnCloseDiff.addEventListener("click", () => els.diffModal.classList.add("hidden"));

  els.btnToggleSidebar.addEventListener("click", () => els.sidebar.classList.toggle("open"));
  els.btnTogglePreview.addEventListener("click", () => els.previewPane.classList.toggle("open"));

  els.btnLoadPreview.addEventListener("click", loadPreviewUrl);
  els.btnPreviewReload.addEventListener("click", loadPreviewUrl);
  els.previewUrlInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadPreviewUrl();
  });
  els.btnPreviewMode.addEventListener("click", () => {
    state.previewMobile = !state.previewMobile;
    els.previewFrameShell.classList.toggle("mobile-mode", state.previewMobile);
    els.btnPreviewMode.classList.toggle("mobile-active", state.previewMobile);
  });

  els.messagesList.addEventListener("click", (e) => {
    const pill = e.target.closest(".starter-pill");
    if (pill) {
      els.promptInput.value = pill.dataset.prompt || "";
      autoResizeTextarea();
      els.promptInput.focus();
      return;
    }
    const copyBtn = e.target.closest(".btn-copy-code");
    if (copyBtn) {
      const codeEl = copyBtn.closest(".code-block-wrap")?.querySelector("pre code");
      if (codeEl) {
        navigator.clipboard.writeText(codeEl.textContent || "");
        copyBtn.textContent = "Copied";
        setTimeout(() => (copyBtn.textContent = "Copy"), 1200);
      }
    }
  });

  // -------------------------------------------------------------------------
  // Multi-Device Real-Time Sync (PC <-> Phone via /api/events)
  // -------------------------------------------------------------------------

  function attachRemoteLiveBlock(snapshot = null) {
    const live = createLiveAssistantBlock();
    const ctx = {
      live,
      plan: snapshot?.plan || null,
      text: snapshot?.text || "",
      model: snapshot?.model || "gemini-4-neon",
    };
    if (ctx.plan) {
      live.planSlot.appendChild(buildPlanElement(ctx.plan, null, true));
    }
    if (ctx.text) {
      live.contentEl.innerHTML = renderMarkdown(ctx.text);
    }
    const label = MODEL_NAMES[ctx.model] || "Gemini Neon";
    live.headerBar.innerHTML =
      `<span class="model-heading">${escapeHtml(label)}</span>` +
      `<span class="msg-status-note">${escapeHtml(snapshot?.status || "Synchronisé en direct…")}</span>`;
    state.remoteLive = ctx;
    els.chatSubtitle.textContent = "Live sync (autre appareil)…";
    scrollToBottom();
    return ctx;
  }

  function handleSyncEvent(evt) {
    if (!evt || !evt.type || evt.type === "sync_connected") return;
    if (evt.origin_client && evt.origin_client === state.clientId) return;

    if (evt.type === "sync_conversations_changed") {
      loadConversationsList();
      if (state.conversationId === evt.conversation_id) {
        startNewConversation();
      }
      return;
    }

    if (evt.type === "sync_user_message") {
      loadConversationsList();
      // Auto-follow if viewing same conversation or sitting on an empty New Session
      if (state.conversationId === null) {
        state.conversationId = evt.conversation_id;
        if (evt.title) els.chatTitle.textContent = evt.title;
      }
      if (state.conversationId === evt.conversation_id) {
        if (evt.title) els.chatTitle.textContent = evt.title;
        const msg = evt.message || {};
        appendUserMessage(msg.content || "", msg.attachments || []);
        state.remoteLive = null;
      }
      return;
    }

    if (evt.conversation_id !== state.conversationId) {
      if (evt.type === "done") loadConversationsList();
      return;
    }

    if (evt.type === "sync_run_start") {
      if (!state.remoteLive) attachRemoteLiveBlock();
      return;
    }

    const ctx = state.remoteLive || attachRemoteLiveBlock();
    const { live } = ctx;

    function setHeader(modelId, note = "") {
      ctx.model = modelId || ctx.model;
      const label = MODEL_NAMES[ctx.model] || "Gemini Neon";
      live.headerBar.innerHTML =
        `<span class="model-heading">${escapeHtml(label)}</span>` +
        (note ? `<span class="msg-status-note">${escapeHtml(note)}</span>` : "");
    }

    function rerenderPlan(open = true) {
      if (!ctx.plan) return;
      const existing = live.planSlot.querySelector("details");
      const shouldBeOpen = existing ? existing.open : open;
      live.planSlot.innerHTML = "";
      live.planSlot.appendChild(buildPlanElement(ctx.plan, null, shouldBeOpen));
    }

    switch (evt.type) {
      case "status":
        setHeader(evt.model, evt.message);
        break;
      case "plan":
        ctx.plan = evt.plan;
        rerenderPlan(true);
        scrollToBottom();
        break;
      case "step_start":
        setHeader(evt.model, `Step ${evt.step_id}: ${evt.title}`);
        if (ctx.plan) {
          const st = ctx.plan.steps.find((s) => s.id === evt.step_id);
          if (st) { st.status = "running"; st.model = evt.model; }
          rerenderPlan(true);
        }
        if (ctx.plan && ctx.plan.steps.length > 1) {
          if (ctx.text) ctx.text += "\n\n---\n\n";
          ctx.text += `### ${MODEL_NAMES[evt.model] || evt.model_label} — ${evt.title}\n\n`;
          live.contentEl.innerHTML = renderMarkdown(ctx.text);
        }
        scrollToBottom();
        break;
      case "token":
        ctx.text += evt.content || "";
        live.contentEl.innerHTML = renderMarkdown(ctx.text);
        scrollToBottom();
        break;
      case "step_done":
        if (ctx.plan) {
          const st = ctx.plan.steps.find((s) => s.id === evt.step_id);
          if (st) { st.status = evt.status; st.duration_ms = evt.duration_ms; }
          rerenderPlan(true);
        }
        break;
      case "quota_update":
        if (evt.quotas && state.lastClis) applyQuotaDisplay(state.lastClis, evt.quotas);
        break;
      case "error":
      case "step_error": {
        const errEl = document.createElement("div");
        errEl.className = "msg-error";
        errEl.textContent = evt.message || "Erreur pendant l'exécution.";
        live.block.appendChild(errEl);
        state.remoteLive = null;
        els.chatSubtitle.textContent = "Active session";
        break;
      }
      case "cancelled":
        setHeader(ctx.model, "Stopped");
        state.remoteLive = null;
        els.chatSubtitle.textContent = "Active session";
        break;
      case "done": {
        ctx.plan = evt.plan || ctx.plan;
        rerenderPlan(true);
        live.contentEl.innerHTML = renderMarkdown(evt.content || ctx.text || "_Terminé._");
        const lastModel =
          (evt.models_used && evt.models_used[evt.models_used.length - 1]) || ctx.model;
        setHeader(lastModel, "");
        if (evt.quotas && state.lastClis) applyQuotaDisplay(state.lastClis, evt.quotas);
        if (evt.git) updateProjectHeader(state.cwd, evt.git);
        state.remoteLive = null;
        els.chatSubtitle.textContent = "Active session";
        loadConversationsList();
        scrollToBottom();
        break;
      }
    }
  }

  function connectSyncEvents() {
    if (state.eventSource) {
      try { state.eventSource.close(); } catch {}
    }
    const es = new EventSource("/api/events");
    es.onmessage = (msg) => {
      try {
        handleSyncEvent(JSON.parse(msg.data));
      } catch {}
    };
    state.eventSource = es;
  }

  // Re-sync cleanly when returning to the phone browser tab after screen lock
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      loadConversationsList();
      if (state.conversationId && !state.streaming && !state.remoteLive) {
        openConversation(state.conversationId);
      }
    }
  });

  // Init
  refreshStatus();
  loadConversationsList();
  connectSyncEvents();
})();
