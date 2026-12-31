(() => {
  const textarea = document.getElementById("requirements");
  const container = document.getElementById("requirements-editor");
  const form = textarea?.closest("form");
  if (!textarea || !container || !form) return;

  const LEVELS = ["Required", "Preferred", "Unspecified"];
  const list = document.createElement("div");
  list.className = "req-list";

  const addButton = document.createElement("button");
  addButton.type = "button";
  addButton.className = "secondary req-add";
  addButton.textContent = "+ Add requirement";

  function syncTextarea() {
    const lines = [];
    for (const row of list.querySelectorAll(".req-row")) {
      const level = row.querySelector("select").value;
      const skill = row.querySelector("input").value.trim().replace(/[|\r\n]/g, " ");
      if (skill) lines.push(`${level} | ${skill}`);
    }
    textarea.value = lines.join("\n");
  }

  function addRow(level = "Required", skill = "") {
    const row = document.createElement("div");
    row.className = "req-row";

    const select = document.createElement("select");
    select.setAttribute("aria-label", "Requirement level");
    for (const optionValue of LEVELS) {
      const opt = document.createElement("option");
      opt.value = optionValue;
      opt.textContent = optionValue;
      if (optionValue === level) opt.selected = true;
      select.append(opt);
    }

    const input = document.createElement("input");
    input.type = "text";
    input.maxLength = 100;
    input.placeholder = "Skill name (e.g., Python)";
    input.setAttribute("aria-label", "Skill name");
    input.value = skill;

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "secondary req-remove";
    remove.setAttribute("aria-label", "Remove requirement");
    remove.textContent = "×";
    remove.addEventListener("click", () => {
      row.remove();
      syncTextarea();
    });

    select.addEventListener("change", syncTextarea);
    input.addEventListener("input", syncTextarea);
    row.append(select, input, remove);
    list.append(row);
    return input;
  }

  const existing = textarea.value.split("\n").map((line) => line.trim()).filter(Boolean);
  for (const line of existing) {
    const bar = line.indexOf("|");
    if (bar === -1) {
      addRow("Unspecified", line);
    } else {
      const level = line.slice(0, bar).trim();
      const skill = line.slice(bar + 1).trim();
      addRow(LEVELS.includes(level) ? level : "Unspecified", skill);
    }
  }
  if (!existing.length) addRow("Required", "");

  addButton.addEventListener("click", () => {
    const input = addRow("Required", "");
    input.focus();
  });

  form.addEventListener("submit", syncTextarea);

  container.append(list, addButton);
  container.hidden = false;
  textarea.hidden = true;
  textarea.required = false;
})();
