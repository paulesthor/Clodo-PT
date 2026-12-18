/* Clodo PT — Frontend SSE Client & UI Controller */

(() => {
  "use strict";

  const MODEL_META = {
    "gemini-4-neon": { label: "Gemini 4 Neon", cls: "badge-neon" },
    "claude-opus-5.5": { label: "Claude Opus 5.5", cls: "badge-opus" },
    "gemini-4-hydrogen": { label: "Gemini 4 Hydrogen", cls: "badge-hydrogen" },
  };

  const state = {
    conversationId: null,
    cwd: document.body.dataset.defaultCwd || "",
    conversations: [],
    streaming: false,
    activeRunId: null,
    abortController: null,
    browseCurrent: "",
    browseParent: "",
  };

  // DOM Elements
  const els = {
    sidebar: document.getElementById("sidebar"),
    btnToggleSidebar: document.getElementById("btnToggleSidebar"),
    btnNewChat: document.getElementById("btnNewChat"),
    cwdInput: document.getElementById("cwdInput"),
    btnApplyCwd: document.getElementById("btnApplyCwd"),
    btnBrowseCwd: document.getElementById("btnBrowseCwd"),
    gitPill: document.getElementById("gitPill"),
    btnGitDiff: document.getElementById("btnGitDiff"),
    historyList: document.getElementById("historyList"),
    convCount: document.getElementById("convCount"),
    btnRefreshStatus: document.getElementById("btnRefreshStatus"),
    cliAgyDot: document.getElementById("cliAgyDot"),
    cliAgyDetail: document.getElementById("cliAgyDetail"),
    cliClaudeDot: document.getElementById("cliClaudeDot"),
    cliClaudeDetail: document.getElementById("cliClaudeDetail"),
    chatTitle: document.getElementById("chatTitle"),
    topbarCwd: document.getElementById("topbarCwd"),
    activeModelBadge: document.getElementById("activeModelBadge"),
    activeModelLabel: document.getElementById("activeModelLabel"),
    routingModeSelect: document.getElementById("routingModeSelect"),
    messagesViewport: document.getElementById("messagesViewport"),
    messagesList: document.getElementById("messagesList"),
    welcomeScreen: document.getElementById("welcomeScreen"),
    promptInput: document.getElementById("promptInput"),
    autoEscalateToggle: document.getElementById("autoEscalateToggle"),
    btnSend: document.getElementById("btnSend"),
    btnStop: document.getElementById("btnStop"),
    browseModal: document.getElementById("browseModal"),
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
  // Safe HTML & Lightweight Markdown Renderer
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
    out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/\*([^*]+)\*/g, "<em>$1</em>");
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
          `<button class="btn-copy-code" type="button" data-copy-idx="${idx}">Copier</button></div>` +
          `<pre><code>${safeCode}</code></pre></div>`
      );
      return `\u0000CODEBLOCK_${idx}\u0000`;
    });

    const lines = withPlaceholders.split("\n");
    const html = [];
    let inList = false;

    for (const line of lines) {
      const trimmed = line.trim();
      if (trimmed.startsWith("\u0000CODEBLOCK_")) {
        if (inList) {
          html.push("</ul>");
          inList = false;
        }
        html.push(trimmed);
        continue;
      }
      if (/^---+$/.test(trimmed)) {
        if (inList) {
          html.push("</ul>");
          inList = false;
        }
        html.push("<hr />");
        continue;
      }
      const h3 = trimmed.match(/^###\s+(.*)$/);
      if (h3) {
        if (inList) { html.push("</ul>"); inList = false; }
        html.push(`<h3>${renderInline(h3[1])}</h3>`);
        continue;
      }
      const h2 = trimmed.match(/^##\s+(.*)$/);
      if (h2) {
        if (inList) { html.push("</ul>"); inList = false; }
        html.push(`<h2>${renderInline(h2[1])}</h2>`);
        continue;
      }
      const h1 = trimmed.match(/^#\s+(.*)$/);
      if (h1) {
        if (inList) { html.push("</ul>"); inList = false; }
        html.push(`<h1>${renderInline(h1[1])}</h1>`);
        continue;
      }
      const li = trimmed.match(/^[-*]\s+(.*)$/);
      if (li) {
        if (!inList) {
          html.push("<ul>");
          inList = true;
        }
        html.push(`<li>${renderInline(li[1])}</li>`);
        continue;
      }
      if (inList && trimmed === "") {
        html.push("</ul>");
        inList = false;
        continue;
      }
      if (trimmed !== "") {
        html.push(`<p>${renderInline(line)}</p>`);
      }
    }
    if (inList) html.push("</ul>");

    let joined = html.join("\n");
    codeBlocks.forEach((blockHtml, idx) => {
      joined = joined.replace(`\u0000CODEBLOCK_${idx}\u0000`, blockHtml);
    });
    return joined;
  }

  function makeModelBadgeHtml(modelId, pulsing = false) {
    const meta = MODEL_META[modelId] || { label: modelId, cls: "badge-neon" };
    return `<span class="model-badge ${meta.cls}${pulsing ? " pulsing" : ""}"><span class="badge-dot"></span>${escapeHtml(meta.label)}</span>`;
  }

  function setTopbarActiveModel(modelId, pulsing = false) {
    const meta = MODEL_META[modelId] || MODEL_META["gemini-4-neon"];
    els.activeModelBadge.className = `model-badge ${meta.cls}${pulsing ? " pulsing" : ""}`;
    els.activeModelLabel.textContent = meta.label;
  }

  function scrollToBottom() {
    els.messagesViewport.scrollTop = els.messagesViewport.scrollHeight;
  }

  // -------------------------------------------------------------------------
  // Status & Git Helpers
  // -------------------------------------------------------------------------

  function updateGitBar(git) {
    if (!git || !git.is_repo) {
      els.gitPill.textContent = "Git : non initialisé dans ce dossier";
      els.gitPill.className = "git-pill git-warn";
      els.btnGitDiff.classList.add("hidden");
      return;
    }
    if (git.dirty) {
      els.gitPill.textContent = `Git : ${git.branch} · ${git.changed_count} modif(s)`;
      els.gitPill.className = "git-pill git-dirty";
      els.btnGitDiff.classList.remove("hidden");
    } else {
      els.gitPill.textContent = `Git : ${git.branch} · propre`;
      els.gitPill.className = "git-pill git-ok";
      els.btnGitDiff.classList.add("hidden");
    }
  }

  async function refreshStatus() {
    els.cliAgyDot.className = "status-dot pending";
    els.cliClaudeDot.className = "status-dot pending";
    try {
      const url = `/api/status?cwd=${encodeURIComponent(state.cwd)}`;
      const res = await fetch(url);
      if (!res.ok) return;
      const data = await res.json();

      const agy = data.clis.agy;
      els.cliAgyDot.className = `status-dot ${agy.status}`;
      els.cliAgyDetail.textContent = agy.detail;
      els.cliAgyDetail.title = agy.path || agy.detail;

      const claude = data.clis.claude;
      els.cliClaudeDot.className = `status-dot ${claude.status}`;
      els.cliClaudeDetail.textContent = claude.detail;
      els.cliClaudeDetail.title = claude.path || claude.detail;

      updateGitBar(data.git);
    } catch (err) {
      els.cliAgyDetail.textContent = "Erreur de vérification";
      els.cliClaudeDetail.textContent = "Erreur de vérification";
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
      els.topbarCwd.textContent = data.cwd;
      els.topbarCwd.title = data.cwd;
      updateGitBar(data.git);

      if (state.conversationId) {
        await fetch(`/api/conversations/${state.conversationId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ cwd: data.cwd }),
        });
        await loadConversationsList();
      }
    } catch (err) {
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
      const shortCwd = (conv.cwd || "").split(/[\\/]/).filter(Boolean).pop() || conv.cwd;
      item.innerHTML = `
        <div class="history-item-text">
          <div class="history-item-title">${escapeHtml(conv.title)}</div>
          <div class="history-item-sub">${escapeHtml(shortCwd)} · ${conv.message_count} msg</div>
        </div>
        <button class="history-delete" title="Supprimer">✕</button>
      `;
      item.addEventListener("click", (e) => {
        if (e.target.closest(".history-delete")) return;
        openConversation(conv.id);
      });
      item.querySelector(".history-delete").addEventListener("click", async (e) => {
        e.stopPropagation();
        await fetch(`/api/conversations/${conv.id}`, { method: "DELETE" });
        if (state.conversationId === conv.id) {
          startNewConversation();
        }
        await loadConversationsList();
      });
      els.historyList.appendChild(item);
    }
  }

  function startNewConversation() {
    state.conversationId = null;
    els.chatTitle.textContent = "Nouvelle conversation";
    els.messagesList.innerHTML = "";
    els.messagesList.appendChild(els.welcomeScreen);
    els.welcomeScreen.classList.remove("hidden");
    setTopbarActiveModel("gemini-4-neon", false);
    renderHistoryList();
  }

  async function openConversation(convId) {
    const res = await fetch(`/api/conversations/${convId}`);
    if (!res.ok) return;
    const { conversation } = await res.json();
    state.conversationId = conversation.id;
    state.cwd = conversation.cwd || state.cwd;
    els.cwdInput.value = state.cwd;
    els.topbarCwd.textContent = state.cwd;
    els.topbarCwd.title = state.cwd;
    els.chatTitle.textContent = conversation.title || "Conversation";

    els.messagesList.innerHTML = "";
    if (!conversation.messages || !conversation.messages.length) {
      els.messagesList.appendChild(els.welcomeScreen);
      els.welcomeScreen.classList.remove("hidden");
    } else {
      for (const msg of conversation.messages) {
        if (msg.role === "user") {
          appendUserMessage(msg.content);
        } else {
          appendCompletedAssistantMessage(msg);
        }
      }
      scrollToBottom();
    }
    renderHistoryList();
    refreshStatus();
  }

  // -------------------------------------------------------------------------
  // Rendering Messages & Collapsible Orchestration Plan
  // -------------------------------------------------------------------------

  function hideWelcome() {
    if (els.welcomeScreen && els.welcomeScreen.parentElement === els.messagesList) {
      els.welcomeScreen.classList.add("hidden");
    }
  }

  function appendUserMessage(content) {
    hideWelcome();
    const row = document.createElement("div");
    row.className = "msg-row user";
    row.innerHTML = `<div class="msg-user-bubble">${escapeHtml(content)}</div>`;
    els.messagesList.appendChild(row);
    scrollToBottom();
  }

  function buildPlanElement(plan, warning = null, openByDefault = false) {
    const details = document.createElement("details");
    details.className = "plan-details";
    if (openByDefault) details.open = true;

    const steps = plan.steps || [];
    const doneCount = steps.filter((s) => s.status === "done").length;

    details.innerHTML = `
      <summary class="plan-summary">
        <span class="plan-summary-left">
          <span class="plan-chevron">▸</span>
          <span>Plan d'orchestration</span>
        </span>
        <span class="plan-summary-meta">${doneCount}/${steps.length} étape(s) · ${escapeHtml(plan.summary || "")}</span>
      </summary>
      <div class="plan-body">
        ${plan.reasoning ? `<div class="plan-reasoning">${escapeHtml(plan.reasoning)}</div>` : ""}
        ${warning ? `<div class="plan-warning">${escapeHtml(warning)}</div>` : ""}
        <div class="plan-steps"></div>
      </div>
    `;

    const stepsContainer = details.querySelector(".plan-steps");
    for (const step of steps) {
      const stepEl = document.createElement("div");
      stepEl.className = `plan-step ${step.status || "pending"}`;
      stepEl.dataset.stepId = String(step.id);
      const iconMap = { pending: "○", running: "◌", done: "✓", failed: "✕", cancelled: "■" };
      const icon = iconMap[step.status] || "○";
      const dur = step.duration_ms != null ? `${(step.duration_ms / 1000).toFixed(1)}s` : "";

      stepEl.innerHTML = `
        <div class="plan-step-top">
          <span class="step-state-icon">${icon}</span>
          <span class="step-title">${step.id}. ${escapeHtml(step.title)}</span>
          <span class="step-meta">
            <span class="tier-pill">${escapeHtml(step.complexity)}</span>
            ${makeModelBadgeHtml(step.model, step.status === "running")}
            ${dur ? `<span class="step-duration">${dur}</span>` : ""}
          </span>
        </div>
        ${step.rationale ? `<div class="step-rationale">${escapeHtml(step.rationale)}</div>` : ""}
        ${step.command ? `<div class="step-cmd">$ ${escapeHtml(step.command)}</div>` : ""}
      `;
      stepsContainer.appendChild(stepEl);
    }
    return details;
  }

  function appendCompletedAssistantMessage(msg) {
    hideWelcome();
    const row = document.createElement("div");
    row.className = "msg-row assistant";
    const card = document.createElement("div");
    card.className = "msg-assistant-card";

    const header = document.createElement("div");
    header.className = "msg-assistant-header";
    const models = msg.models_used && msg.models_used.length ? msg.models_used : ["gemini-4-neon"];
    header.innerHTML = models.map((m) => makeModelBadgeHtml(m, false)).join("");
    card.appendChild(header);

    if (msg.plan && msg.plan.steps && msg.plan.steps.length) {
      card.appendChild(buildPlanElement(msg.plan, null, false));
    }

    const contentEl = document.createElement("div");
    contentEl.className = "msg-content";
    contentEl.innerHTML = renderMarkdown(msg.content || "_Aucune sortie._");
    card.appendChild(contentEl);

    row.appendChild(card);
    els.messagesList.appendChild(row);
  }

  function createLiveAssistantCard() {
    hideWelcome();
    const row = document.createElement("div");
    row.className = "msg-row assistant";
    const card = document.createElement("div");
    card.className = "msg-assistant-card";

    const header = document.createElement("div");
    header.className = "msg-assistant-header";
    header.innerHTML = `${makeModelBadgeHtml("gemini-4-neon", true)}<span class="msg-status-text">Initialisation…</span>`;

    const planSlot = document.createElement("div");
    const contentEl = document.createElement("div");
    contentEl.className = "msg-content";

    card.appendChild(header);
    card.appendChild(planSlot);
    card.appendChild(contentEl);
    row.appendChild(card);
    els.messagesList.appendChild(row);
    scrollToBottom();

    return { card, header, planSlot, contentEl };
  }

  // -------------------------------------------------------------------------
  // Streaming Chat Execution (SSE over fetch)
  // -------------------------------------------------------------------------

  function setStreamingUi(isStreaming) {
    state.streaming = isStreaming;
    els.btnSend.disabled = isStreaming;
    els.btnStop.classList.toggle("hidden", !isStreaming);
  }

  async function sendMessage() {
    if (state.streaming) return;
    const message = els.promptInput.value.trim();
    if (!message) return;

    els.promptInput.value = "";
    autoResizeTextarea();
    appendUserMessage(message);

    const live = createLiveAssistantCard();
    let currentPlan = null;
    let planWarning = null;
    let streamedMarkdown = "";
    const modelsSeen = new Set();

    setStreamingUi(true);
    setTopbarActiveModel("gemini-4-neon", true);
    state.abortController = new AbortController();

    function refreshLiveHeader(activeModel, statusText, isDone = false) {
      if (activeModel) modelsSeen.add(activeModel);
      const list = Array.from(modelsSeen);
      const badgesHtml = list
        .map((m) => makeModelBadgeHtml(m, !isDone && m === activeModel))
        .join("");
      live.header.innerHTML = `${badgesHtml}<span class="msg-status-text">${escapeHtml(statusText || "")}</span>`;
    }

    function rerenderLivePlan(open = true) {
      if (!currentPlan) return;
      const existing = live.planSlot.querySelector("details");
      const shouldBeOpen = existing ? existing.open : open;
      live.planSlot.innerHTML = "";
      live.planSlot.appendChild(buildPlanElement(currentPlan, planWarning, shouldBeOpen));
    }

    try {
      const res = await fetch("/api/chat/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: state.abortController.signal,
        body: JSON.stringify({
          conversation_id: state.conversationId,
          message,
          cwd: state.cwd,
          routing_mode: els.routingModeSelect.value,
          auto_escalate: els.autoEscalateToggle.checked,
        }),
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
          const dataLine = frame
            .split("\n")
            .find((ln) => ln.startsWith("data: "));
          if (!dataLine) continue;

          let evt;
          try {
            evt = JSON.parse(dataLine.slice(6));
          } catch {
            continue;
          }

          switch (evt.type) {
            case "conversation":
              state.conversationId = evt.conversation_id;
              state.activeRunId = evt.run_id;
              if (evt.title) els.chatTitle.textContent = evt.title;
              loadConversationsList();
              break;

            case "status":
              setTopbarActiveModel(evt.model || "gemini-4-neon", true);
              refreshLiveHeader(evt.model || "gemini-4-neon", evt.message);
              break;

            case "plan":
              currentPlan = evt.plan;
              planWarning = evt.warning || null;
              rerenderLivePlan(true);
              scrollToBottom();
              break;

            case "step_start":
              setTopbarActiveModel(evt.model, true);
              refreshLiveHeader(evt.model, `Exécution étape ${evt.step_id} : ${evt.title}`);
              if (currentPlan) {
                const st = currentPlan.steps.find((s) => s.id === evt.step_id);
                if (st) {
                  st.status = "running";
                  st.model = evt.model;
                  st.complexity = evt.complexity;
                  st.command = evt.command;
                  if (evt.escalated) st.title = evt.title;
                }
                rerenderLivePlan(true);
              }
              if (currentPlan && currentPlan.steps.length > 1) {
                if (streamedMarkdown) streamedMarkdown += "\n\n---\n\n";
                streamedMarkdown += `### ${evt.step_id}. ${evt.title} — \`${evt.model_label}\`\n\n`;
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
              live.card.appendChild(errEl);
              refreshLiveHeader(null, "Erreur", true);
              scrollToBottom();
              break;
            }

            case "cancelled":
              refreshLiveHeader(null, "Interrompu", true);
              break;

            case "done":
              currentPlan = evt.plan || currentPlan;
              rerenderLivePlan(false);
              live.contentEl.innerHTML = renderMarkdown(evt.content || streamedMarkdown || "_Terminé._");
              const lastModel = (evt.models_used && evt.models_used[evt.models_used.length - 1]) || "gemini-4-neon";
              setTopbarActiveModel(lastModel, false);
              refreshLiveHeader(lastModel, "Terminé", true);
              if (evt.git) updateGitBar(evt.git);
              loadConversationsList();
              scrollToBottom();
              break;
          }
        }
      }
    } catch (err) {
      if (err.name !== "AbortError") {
        const errEl = document.createElement("div");
        errEl.className = "msg-error";
        errEl.textContent = err.message || "Erreur réseau.";
        live.card.appendChild(errEl);
        refreshLiveHeader(null, "Erreur", true);
      }
    } finally {
      setStreamingUi(false);
      state.activeRunId = null;
      state.abortController = null;
      setTopbarActiveModel("gemini-4-neon", false);
    }
  }

  async function stopCurrentRun() {
    if (state.activeRunId) {
      fetch(`/api/chat/cancel/${state.activeRunId}`, { method: "POST" }).catch(() => {});
    }
    if (state.abortController) {
      state.abortController.abort();
    }
  }

  // -------------------------------------------------------------------------
  // Folder Browser & Git Diff Modals
  // -------------------------------------------------------------------------

  async function openBrowseModal(targetPath) {
    els.browseModal.classList.remove("hidden");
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
      btn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" /></svg><span>${escapeHtml(dir.name)}</span>`;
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
    els.promptInput.style.height = `${Math.min(els.promptInput.scrollHeight, 200)}px`;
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
  els.btnRefreshStatus.addEventListener("click", refreshStatus);
  els.btnApplyCwd.addEventListener("click", () => applyCwd(els.cwdInput.value));
  els.cwdInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") applyCwd(els.cwdInput.value);
  });

  els.btnBrowseCwd.addEventListener("click", () => openBrowseModal(state.cwd));
  els.btnCloseBrowse.addEventListener("click", () => els.browseModal.classList.add("hidden"));
  els.btnCancelBrowse.addEventListener("click", () => els.browseModal.classList.add("hidden"));
  els.btnBrowseUp.addEventListener("click", () => loadBrowseDirectory(state.browseParent));
  els.btnSelectBrowse.addEventListener("click", async () => {
    if (state.browseCurrent) {
      await applyCwd(state.browseCurrent);
    }
    els.browseModal.classList.add("hidden");
  });

  els.btnGitDiff.addEventListener("click", openDiffModal);
  els.btnCloseDiff.addEventListener("click", () => els.diffModal.classList.add("hidden"));

  els.btnToggleSidebar.addEventListener("click", () => {
    els.sidebar.classList.toggle("open");
  });

  // Starter prompt chips & code copy delegation
  els.messagesList.addEventListener("click", (e) => {
    const chip = e.target.closest(".starter-chip");
    if (chip) {
      els.promptInput.value = chip.dataset.prompt || "";
      autoResizeTextarea();
      els.promptInput.focus();
      return;
    }
    const copyBtn = e.target.closest(".btn-copy-code");
    if (copyBtn) {
      const codeEl = copyBtn.closest(".code-block-wrap")?.querySelector("pre code");
      if (codeEl) {
        navigator.clipboard.writeText(codeEl.textContent || "");
        copyBtn.textContent = "Copié !";
        setTimeout(() => (copyBtn.textContent = "Copier"), 1200);
      }
    }
  });

  // Initial load
  refreshStatus();
  loadConversationsList();
})();
