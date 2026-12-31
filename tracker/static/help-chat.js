(() => {
  const chat = document.querySelector(".help-chat");
  if (!chat) return;
  const trigger = chat.querySelector("summary");
  const close = chat.querySelector(".chat-close");
  const clearBtn = chat.querySelector(".chat-clear");
  const form = chat.querySelector(".chat-form");
  const send = form.querySelector(".chat-send-btn");
  const log = chat.querySelector(".chat-log");
  const prompts = chat.querySelector(".chat-prompts");
  const input = form.elements.question;
  const resumeToggle = form.elements.use_resume;
  const privacyText = chat.querySelector(".chat-privacy");
  const counter = chat.querySelector(".chat-counter");
  const STORAGE_KEY = "skill-tracker-help-chat-v1";
  const CONTEXT_KEY = "skill-tracker-help-use-resume";

  let history = loadHistory();

  function loadHistory() {
    try {
      const saved = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || "[]");
      return Array.isArray(saved) ? saved.slice(-12) : [];
    } catch {
      return [];
    }
  }

  function saveHistory() {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(history.slice(-12)));
    } catch {
      // Ignore storage quota errors.
    }
  }

  function formatTime(iso) {
    try {
      const date = iso ? new Date(iso) : new Date();
      return date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    } catch {
      return "";
    }
  }

  function createBotAvatar() {
    const avatar = document.createElement("div");
    avatar.className = "chat-msg-avatar";
    avatar.setAttribute("aria-hidden", "true");
    avatar.innerHTML =
      '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z"/></svg>';
    return avatar;
  }

  function appendInlineMarkdown(parent, text) {
    const tokenRe = /(\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|`([^`]+)`|\*\*([^*]+)\*\*|\*([^*]+)\*)/g;
    let lastIndex = 0;
    let match;
    while ((match = tokenRe.exec(text)) !== null) {
      if (match.index > lastIndex) {
        parent.append(document.createTextNode(text.slice(lastIndex, match.index)));
      }
      if (match[2] && match[3]) {
        const a = document.createElement("a");
        a.href = match[3];
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = match[2];
        parent.append(a);
      } else if (match[4] !== undefined) {
        const code = document.createElement("code");
        code.textContent = match[4];
        parent.append(code);
      } else if (match[5] !== undefined) {
        const strong = document.createElement("strong");
        strong.textContent = match[5];
        parent.append(strong);
      } else if (match[6] !== undefined) {
        const em = document.createElement("em");
        em.textContent = match[6];
        parent.append(em);
      }
      lastIndex = tokenRe.lastIndex;
    }
    if (lastIndex < text.length) {
      parent.append(document.createTextNode(text.slice(lastIndex)));
    }
  }

  function splitTableRow(line) {
    let trimmed = line.trim();
    if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
    if (trimmed.endsWith("|")) trimmed = trimmed.slice(0, -1);
    return trimmed.split("|").map((cell) => cell.trim());
  }

  function isTableSeparator(line) {
    const cells = splitTableRow(line);
    return cells.length > 0 && cells.every((c) => /^:?-{3,}:?$/.test(c));
  }

  function renderMarkdown(container, markdown) {
    const lines = markdown.replace(/\r\n?/g, "\n").split("\n");
    let listEl = null;
    let listType = null;

    function closeList() {
      if (listEl) {
        container.append(listEl);
        listEl = null;
        listType = null;
      }
    }

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trim();
      if (!line) {
        closeList();
        continue;
      }

      if (line.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1].trim())) {
        closeList();
        const headers = splitTableRow(line);
        i += 1; // skip separator row

        const wrap = document.createElement("div");
        wrap.className = "chat-table-wrap";
        const table = document.createElement("table");
        table.className = "chat-table";

        const thead = document.createElement("thead");
        const headTr = document.createElement("tr");
        for (const h of headers) {
          const th = document.createElement("th");
          appendInlineMarkdown(th, h);
          headTr.append(th);
        }
        thead.append(headTr);
        table.append(thead);

        const tbody = document.createElement("tbody");
        while (i + 1 < lines.length && lines[i + 1].trim().includes("|")) {
          const rowLine = lines[i + 1].trim();
          if (!rowLine || isTableSeparator(rowLine)) break;
          i += 1;
          const cells = splitTableRow(rowLine);
          const tr = document.createElement("tr");
          for (let col = 0; col < headers.length; col++) {
            const td = document.createElement("td");
            appendInlineMarkdown(td, cells[col] || "");
            tr.append(td);
          }
          tbody.append(tr);
        }
        if (tbody.children.length) table.append(tbody);
        wrap.append(table);
        container.append(wrap);
        continue;
      }

      const ulMatch = line.match(/^[-*]\s+(.+)$/);
      const olMatch = line.match(/^\d+\.\s+(.+)$/);
      const hMatch = line.match(/^#{1,3}\s+(.+)$/);

      if (ulMatch) {
        if (listType !== "ul") {
          closeList();
          listEl = document.createElement("ul");
          listType = "ul";
        }
        const li = document.createElement("li");
        appendInlineMarkdown(li, ulMatch[1]);
        listEl.append(li);
      } else if (olMatch) {
        if (listType !== "ol") {
          closeList();
          listEl = document.createElement("ol");
          listType = "ol";
        }
        const li = document.createElement("li");
        appendInlineMarkdown(li, olMatch[1]);
        listEl.append(li);
      } else if (hMatch) {
        closeList();
        const p = document.createElement("p");
        p.className = "chat-md-h";
        appendInlineMarkdown(p, hMatch[1]);
        container.append(p);
      } else {
        closeList();
        const p = document.createElement("p");
        appendInlineMarkdown(p, line);
        container.append(p);
      }
    }
    closeList();
  }

  function appendMessage(role, message, { time = null, isError = false } = {}) {
    const row = document.createElement("div");
    row.className = role === "user" ? "chat-row chat-row-user" : "chat-row chat-row-bot";
    row.dataset.dynamic = "1";

    const wrap = document.createElement("div");
    wrap.className = "chat-bubble-wrap";

    const bubble = document.createElement("div");
    bubble.className =
      role === "user"
        ? "chat-bubble chat-bubble-user"
        : isError
          ? "chat-bubble chat-bubble-error"
          : "chat-bubble chat-bubble-md";
    if (role === "user" || isError) {
      bubble.textContent = message;
    } else {
      renderMarkdown(bubble, message);
    }

    const meta = document.createElement("span");
    meta.className = "chat-time";
    meta.textContent = formatTime(time);

    wrap.append(bubble, meta);
    if (role !== "user") row.append(createBotAvatar());
    row.append(wrap);
    log.append(row);
    log.scrollTop = log.scrollHeight;
  }

  function showTyping() {
    const row = document.createElement("div");
    row.className = "chat-row chat-row-bot chat-typing-row";
    row.setAttribute("role", "status");
    row.setAttribute("aria-label", "Assistant is thinking");

    const bubble = document.createElement("div");
    bubble.className = "chat-bubble chat-typing";
    bubble.innerHTML = "<span></span><span></span><span></span>";

    row.append(createBotAvatar(), bubble);
    log.append(row);
    log.scrollTop = log.scrollHeight;
    return row;
  }

  function updateCounter() {
    if (!counter) return;
    const len = input.value.length;
    counter.textContent = `${len}/250`;
    counter.classList.toggle("chat-counter-warn", len >= 220);
  }

  function syncPrompts() {
    if (prompts) prompts.hidden = history.length > 0;
  }

  function syncContextHint() {
    if (!resumeToggle || !privacyText) return;
    privacyText.textContent = resumeToggle.checked
      ? "Uses your resume & analyses via RAG (falls back to NVIDIA)."
      : "General app help only · No resume data sent.";
  }

  if (resumeToggle) {
    try {
      const savedPref = sessionStorage.getItem(CONTEXT_KEY);
      if (savedPref !== null) resumeToggle.checked = savedPref === "1";
    } catch {
      // Ignore storage access errors.
    }
    syncContextHint();
    resumeToggle.addEventListener("change", () => {
      try {
        sessionStorage.setItem(CONTEXT_KEY, resumeToggle.checked ? "1" : "0");
      } catch {
        // Ignore storage errors.
      }
      syncContextHint();
    });
  }

  async function remoteAnswer(question) {
    if (!form.dataset.endpoint) {
      return { answer: null, error: "Please sign in to use the AI help assistant." };
    }
    try {
      const data = new FormData(form);
      data.set("question", question);
      if (resumeToggle) data.set("use_resume", resumeToggle.checked ? "1" : "0");
      const apiHistory = history.slice(-6).map(({ role, content }) => ({ role, content }));
      data.append("history", JSON.stringify(apiHistory));
      const response = await fetch(form.dataset.endpoint, {
        method: "POST",
        body: data,
        signal: AbortSignal.timeout(50000),
      });
      const payload = await response.json().catch(() => ({}));
      if (response.ok) return { answer: payload.answer || null, error: null };
      return { answer: null, error: payload.error || null };
    } catch {
      return { answer: null, error: null };
    }
  }

  function closeChat() {
    chat.open = false;
    trigger.focus();
  }

  // Restore active conversation from sessionStorage.
  for (const item of history) {
    if ((item.role === "user" || item.role === "assistant") && typeof item.content === "string") {
      appendMessage(item.role, item.content, { time: item.time });
    }
  }
  syncPrompts();
  updateCounter();

  form.hidden = false;
  close.hidden = false;
  clearBtn.hidden = false;

  close.addEventListener("click", closeChat);
  clearBtn.addEventListener("click", () => {
    history = [];
    saveHistory();
    for (const el of log.querySelectorAll("[data-dynamic]")) el.remove();
    syncPrompts();
    if (form.dataset.clearEndpoint) {
      const csrf = form.elements.csrfmiddlewaretoken;
      const body = new FormData();
      if (csrf) body.append("csrfmiddlewaretoken", csrf.value);
      fetch(form.dataset.clearEndpoint, { method: "POST", body }).catch(() => {});
    }
    input.focus();
  });

  chat.addEventListener("toggle", () => {
    if (chat.open) {
      log.scrollTop = log.scrollHeight;
      input.focus();
    }
  });
  chat.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && chat.open) closeChat();
  });

  input.addEventListener("input", updateCounter);

  for (const prompt of chat.querySelectorAll("[data-question]")) {
    prompt.addEventListener("click", () => {
      if (send.disabled) return;
      input.value = prompt.dataset.question;
      updateCounter();
      form.requestSubmit();
    });
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (send.disabled) return;
    const question = input.value.trim();
    if (!question) return;

    const now = new Date().toISOString();
    appendMessage("user", question, { time: now });
    if (prompts) prompts.hidden = true;

    input.value = "";
    updateCounter();
    send.disabled = true;
    input.readOnly = true;
    const typing = showTyping();

    const { answer, error } = await remoteAnswer(question);
    typing.remove();

    if (answer) {
      const replyTime = new Date().toISOString();
      history.push(
        { role: "user", content: question, time: now },
        { role: "assistant", content: answer, time: replyTime }
      );
      if (history.length > 12) history = history.slice(-12);
      saveHistory();
      appendMessage("assistant", answer, { time: replyTime });
    } else {
      appendMessage(
        "assistant",
        error || "The AI help assistant is temporarily unavailable. Please try again shortly.",
        { isError: true }
      );
    }

    input.readOnly = false;
    send.disabled = false;
    if (chat.open) input.focus();
  });
})();
