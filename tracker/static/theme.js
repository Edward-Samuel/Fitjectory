(() => {
  const key = "skill-tracker-theme";
  const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
  const root = document.documentElement;
  let preference;

  try {
    preference = localStorage.getItem(key);
  } catch {
    // The switch still works for this page when storage is unavailable.
  }

  function applyTheme() {
    const dark = preference === "dark" ||
      (preference !== "light" && systemTheme.matches);
    root.dataset.theme = dark ? "dark" : "light";
    document.querySelector(".theme-toggle")?.setAttribute("aria-pressed", String(dark));
  }

  applyTheme();
  systemTheme.addEventListener("change", applyTheme);
  document.addEventListener("DOMContentLoaded", () => {
    const toggle = document.querySelector(".theme-toggle");
    if (!toggle) return;

    applyTheme();
    toggle.hidden = false;
    toggle.addEventListener("click", () => {
      preference = root.dataset.theme === "dark" ? "light" : "dark";
      applyTheme();
      try {
        localStorage.setItem(key, preference);
      } catch {
        // Applying the theme does not depend on storage.
      }
    });
  });
})();
