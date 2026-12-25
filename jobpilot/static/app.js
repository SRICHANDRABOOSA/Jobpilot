"use strict";
document.addEventListener("click", event => {
  const hit = event.target.closest("[data-modal],[data-close],[data-menu],[data-dismiss],tr[data-link]");
  if (hit?.dataset.modal) document.getElementById(hit.dataset.modal).showModal();
  if (hit?.matches("[data-close]")) hit.closest("dialog").close();
  if (hit?.matches("[data-menu]")) document.body.classList.toggle("open");
  if (hit?.matches("[data-dismiss]")) hit.closest(".notice").remove();
  if (hit?.dataset.link && !event.target.closest("a")) location.href = hit.dataset.link;
  if (!event.target.closest(".dropdown")) document.querySelector(".dropdown[open]")?.removeAttribute("open");
});
const file = document.querySelector(".drop input");
file.addEventListener("change", () => {
  const picked = file.files[0];
  file.setCustomValidity(picked?.size > 5242880 ? "Choose a file under 5 MiB." : "");
  file.closest(".drop").querySelector("strong").textContent = picked?.name || "Choose a file or drop it here";
});
if (!["settings", "profile", "guide"].includes(document.body.dataset.page)) {
  setInterval(async () => {
    if (document.hidden || document.querySelector("dialog[open], input:focus, main textarea, select:focus, details[open], .open")) return;
    try {
      const data = await (await fetch("/api/status")).json();
      if (data.revision !== document.body.dataset.revision) location.reload();
    } catch { /* Preserve the current view during a local server restart. */ }
  }, 5000);
}

const guide = document.querySelector("[data-guide]");
if (guide) {
  const search = guide.querySelector("[data-guide-search]");
  const filter = guide.querySelector("[data-guide-filter]");
  const groups = guide.querySelectorAll("[data-guide-section]");
  const form = guide.querySelector("form");
  const message = guide.querySelector("[data-guide-message]");
  const note = guide.querySelector("[data-guide-note]");
  const editors = [...form.querySelectorAll("textarea")];
  const dirty = () => editors.some(editor => editor.value !== editor.defaultValue);
  const answer = el => (el?.value ?? el?.textContent ?? "").trim();
  const normalize = text => text.toLowerCase().replace(/[_\s/-]+/g, " ").trim();
  function updateRows() {
    const words = normalize(search.value).split(" ");
    let shown = 0;
    for (const section of groups) {
      const title = section.querySelector("h2").textContent;
      let matches = 0;
      for (const row of section.querySelectorAll("[data-guide-row]")) {
        const editor = row.querySelector("textarea");
        const question = row.querySelector(".guide-question").textContent;
        const value = answer(row.querySelector("[data-guide-value]"));
        const hint = row.querySelector("small")?.textContent ?? "";
        const content = normalize([title, question, row.dataset.key, value, hint].join(" "));
        row.hidden = (filter.value === "review" && !row.hasAttribute("data-review"))
          || (filter.value === "editable" && !editor)
          || !words.every(word => content.includes(word));
        if (!row.hidden) matches++;
      }
      section.hidden = matches === 0;
      shown += matches;
    }
    guide.querySelector("[data-guide-count]").textContent = shown + (shown === 1 ? " field" : " fields");
    guide.querySelector("[data-guide-empty]").hidden = shown !== 0;
  }
  search.addEventListener("input", updateRows);
  filter.addEventListener("change", updateRows);
  updateRows();

  let clearMessage;
  guide.addEventListener("click", async event => {
    const button = event.target.closest("[data-guide-copy]");
    if (!button) return;
    const field = button.closest("[data-guide-row]").querySelector("[data-guide-value]");
    const value = answer(field);
    if (!value) return;
    clearTimeout(clearMessage);
    try {
      await navigator.clipboard.writeText(value);
      message.textContent = "Answer copied";
    } catch {
      if (field.select) field.select();
      else window.getSelection().selectAllChildren(field);
      message.textContent = "Answer selected. Use your device’s Copy command.";
    }
    clearMessage = setTimeout(() => { message.textContent = ""; }, 2600);
  });
  if (note) {
    const unsaved = document.createElement("small");
    unsaved.textContent = "Unsaved changes";
    unsaved.hidden = true;
    note.after(unsaved);
    form.addEventListener("input", event => {
      if (!event.target.matches("textarea")) return;
      const button = event.target.closest("[data-guide-row]").querySelector("[data-guide-copy]");
      button.hidden = !answer(event.target);
      note.hidden = dirty();
      unsaved.hidden = !note.hidden;
    });
    function guardChanges(event) {
      if (!dirty()) return;
      event.preventDefault();
      event.returnValue = true;
    }
    window.addEventListener("beforeunload", guardChanges);
    form.addEventListener("submit", () => window.removeEventListener("beforeunload", guardChanges));
  }
}
