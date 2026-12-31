(() => {
  const createProgressPanel = (initialText) => {
    const panel = document.createElement("div");
    panel.className = "upload-progress";
    panel.dataset.autoProgress = "1";

    const top = document.createElement("div");
    top.className = "upload-progress-top";

    const statusEl = document.createElement("span");
    statusEl.setAttribute("role", "status");
    statusEl.setAttribute("aria-live", "polite");
    statusEl.textContent = initialText || "Working…";

    const pctEl = document.createElement("span");
    pctEl.className = "badge badge-accent";
    pctEl.textContent = "12%";

    top.append(statusEl, pctEl);

    const trackEl = document.createElement("div");
    trackEl.className = "progress-track";
    trackEl.setAttribute("role", "progressbar");
    trackEl.setAttribute("aria-valuenow", "12");
    trackEl.setAttribute("aria-valuemin", "0");
    trackEl.setAttribute("aria-valuemax", "100");

    const fillEl = document.createElement("div");
    fillEl.className = "progress-fill";
    fillEl.style.width = "12%";
    trackEl.appendChild(fillEl);

    panel.append(top, trackEl);
    return { panel, statusEl, pctEl, fillEl, trackEl };
  };

  const startProgress = (form, button) => {
    const targetSelector = form.dataset.progressTarget;
    let panel = targetSelector
      ? document.querySelector(targetSelector)
      : form.querySelector("#job-search-progress, [data-progress-panel]");
    let statusEl;
    let pctEl;
    let fillEl;
    let trackEl;
    const defaultText = button.dataset.progressText || button.dataset.loadingText || "Working…";

    if (panel) {
      statusEl = panel.querySelector("#job-search-status, [data-progress-status], [role='status']");
      pctEl = panel.querySelector("#job-search-pct, [data-progress-pct], .badge");
      fillEl = panel.querySelector("#job-search-fill, .progress-fill");
      trackEl = panel.querySelector('[role="progressbar"]');
      panel.hidden = false;
    } else {
      const created = createProgressPanel(defaultText);
      panel = created.panel;
      statusEl = created.statusEl;
      pctEl = created.pctEl;
      fillEl = created.fillEl;
      trackEl = created.trackEl;
      const actions = button.closest(".form-actions, .actions");
      if (actions && form.contains(actions)) {
        actions.insertAdjacentElement("beforebegin", panel);
      } else {
        form.appendChild(panel);
      }
    }

    const isJobSearch = panel.id === "job-search-progress" || panel.id === "matching-jobs-progress";
    const useResume = Boolean(document.querySelector('input[name="use_resume"]:checked'));
    const setProgress = (pct, text) => {
      const val = Math.max(0, Math.min(95, Math.round(pct)));
      if (statusEl && text) statusEl.textContent = text;
      if (pctEl) pctEl.textContent = `${val}%`;
      if (fillEl) fillEl.style.width = `${val}%`;
      if (trackEl) trackEl.setAttribute("aria-valuenow", String(val));
    };

    setProgress(12, isJobSearch ? "Searching job listings…" : defaultText);
    let current = 12;
    const timer = window.setInterval(() => {
      if (!panel.isConnected || panel.hidden) {
        window.clearInterval(timer);
        return;
      }
      if (current < 42) {
        current += 7;
        setProgress(current, isJobSearch ? "Searching job listings…" : defaultText);
      } else if (current < 72) {
        current += 5;
        setProgress(
          current,
          isJobSearch ? "Checking visa & role metadata…" : (button.dataset.progressMid || defaultText),
        );
      } else if (current < 92) {
        current += 2;
        setProgress(
          current,
          isJobSearch
            ? (useResume ? "Ranking jobs with your resume…" : "Preparing matching jobs…")
            : (button.dataset.progressLate || "Finalizing…"),
        );
      } else {
        window.clearInterval(timer);
      }
    }, 450);
    form._progressTimer = timer;
    form._progressPanel = panel;
  };

  for (const form of document.querySelectorAll("form")) {
    if (form.classList.contains("chat-form")) continue;
    form.addEventListener("submit", (event) => {
      if (event.defaultPrevented) return;
      const confirmMsg = form.dataset.confirm;
      if (confirmMsg && !window.confirm(confirmMsg)) {
        event.preventDefault();
        return;
      }
      if (form.dataset.noLoading !== undefined) return;
      const button = event.submitter || form.querySelector('button:not([type="button"])');
      if (!button || button.disabled) return;
      form.setAttribute("aria-busy", "true");
      button.dataset.originalText = button.textContent;
      button.textContent = button.dataset.loadingText || "Working…";
      button.disabled = true;
      startProgress(form, button);
    });
  }

  window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    for (const form of document.querySelectorAll('form[aria-busy="true"]')) {
      form.removeAttribute("aria-busy");
      if (form._progressTimer) {
        window.clearInterval(form._progressTimer);
        delete form._progressTimer;
      }
      if (form._progressPanel) {
        if (form._progressPanel.dataset.autoProgress === "1") {
          form._progressPanel.remove();
        } else {
          form._progressPanel.hidden = true;
        }
        delete form._progressPanel;
      }
      for (const button of form.querySelectorAll("button[data-original-text]")) {
        button.textContent = button.dataset.originalText;
        delete button.dataset.originalText;
        button.disabled = false;
      }
    }
  });
})();
