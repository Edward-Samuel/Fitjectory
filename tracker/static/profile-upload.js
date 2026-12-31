(() => {
  const form = document.getElementById("profile-form");
  const panel = document.getElementById("profile-upload-progress");
  const statusEl = document.getElementById("upload-status-text");
  const pctEl = document.getElementById("upload-status-pct");
  const fillEl = document.getElementById("upload-progress-fill");
  const trackEl = panel?.querySelector('[role="progressbar"]');
  const submitBtn = form?.querySelector('button[type="submit"], button:not([type="button"])');
  const fileInput = form?.querySelector('input[type="file"][name="resume_file"]');

  if (!form || !panel || !statusEl || !pctEl || !fillEl || !submitBtn) return;

  let timer = null;

  function setProgress(pct, label) {
    const clamped = Math.max(0, Math.min(100, Math.round(pct)));
    statusEl.textContent = label;
    pctEl.textContent = `${clamped}%`;
    fillEl.style.width = `${clamped}%`;
    if (trackEl) trackEl.setAttribute("aria-valuenow", String(clamped));
  }

  function stopTimer() {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  form.addEventListener("submit", (event) => {
    if (event.defaultPrevented || submitBtn.disabled) return;
    event.preventDefault();

    const hasFile = Boolean(fileInput && fileInput.files && fileInput.files.length > 0);
    submitBtn.disabled = true;
    submitBtn.dataset.originalText = submitBtn.textContent;
    submitBtn.textContent = hasFile ? "Uploading & analyzing…" : "Saving…";
    form.setAttribute("aria-busy", "true");
    panel.hidden = false;

    let current = hasFile ? 8 : 25;
    setProgress(current, hasFile ? "Uploading resume…" : "Saving profile & updating AI skills…");

    const xhr = new XMLHttpRequest();
    xhr.open("POST", form.action || window.location.href);
    xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");

    if (hasFile) {
      xhr.upload.onprogress = (e) => {
        if (!e.lengthComputable) return;
        const uploadPct = Math.round((e.loaded / e.total) * 100);
        current = Math.max(current, Math.round(uploadPct * 0.45));
        setProgress(current, `Uploading resume… (${uploadPct}%)`);
      };
    }

    const startProcessingPhase = () => {
      stopTimer();
      current = Math.max(current, 50);
      setProgress(current, "Extracting skills with AI & indexing…");
      timer = setInterval(() => {
        if (current < 92) {
          current += current < 75 ? 4 : 1;
          setProgress(current, "Extracting skills with AI & indexing…");
        }
      }, 450);
    };

    xhr.upload.onload = startProcessingPhase;
    if (!hasFile) startProcessingPhase();

    xhr.onload = () => {
      stopTimer();
      if (xhr.status >= 200 && xhr.status < 400) {
        setProgress(100, "Done! Updating profile…");
        window.location.assign(xhr.responseURL || window.location.href);
      } else {
        panel.hidden = true;
        submitBtn.disabled = false;
        submitBtn.textContent = submitBtn.dataset.originalText || "Save profile";
        form.removeAttribute("aria-busy");
        alert("Could not save profile. Please try again.");
      }
    };

    xhr.onerror = () => {
      stopTimer();
      panel.hidden = true;
      submitBtn.disabled = false;
      submitBtn.textContent = submitBtn.dataset.originalText || "Save profile";
      form.removeAttribute("aria-busy");
      alert("Network error while uploading resume. Please try again.");
    };

    xhr.send(new FormData(form));
  });
})();
