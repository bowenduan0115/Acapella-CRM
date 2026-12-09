// Small progressive enhancements. The app works without JavaScript.
document.addEventListener("DOMContentLoaded", () => {
  // "Select all" checkboxes
  document.querySelectorAll("[data-select-all]").forEach((box) => {
    box.addEventListener("change", () => {
      document.querySelectorAll(box.dataset.selectAll).forEach((cb) => { cb.checked = box.checked; });
      updateCount();
    });
  });
  const counter = document.querySelector("[data-selected-count]");
  function updateCount() {
    if (!counter) return;
    const n = document.querySelectorAll(counter.dataset.selectedCount + ":checked").length;
    counter.textContent = n ? `${n} selected` : "";
  }
  document.addEventListener("change", (e) => { if (e.target.matches("input[type=checkbox]")) updateCount(); });

  // Bulk action bar: only show the extra control relevant to the chosen action.
  const action = document.querySelector("[data-bulk-action]");
  if (action) {
    const sync = () => {
      document.querySelectorAll("[data-for-action]").forEach((el) => {
        el.hidden = el.dataset.forAction !== action.value;
      });
    };
    action.addEventListener("change", sync);
    sync();
  }

  // Confirm dangerous buttons.
  document.querySelectorAll("[data-confirm]").forEach((el) => {
    el.addEventListener("click", (e) => { if (!confirm(el.dataset.confirm)) e.preventDefault(); });
  });

  // Merge-field chips insert text at the cursor of the last focused field.
  let lastField = null;
  document.addEventListener("focusin", (e) => {
    if (e.target.matches("textarea, input[type=text]")) lastField = e.target;
  });
  document.addEventListener("click", (e) => {
    const chip = e.target.closest("[data-insert]");
    if (!chip || !lastField) return;
    e.preventDefault();
    const text = chip.dataset.insert;
    const { selectionStart: s, selectionEnd: t, value } = lastField;
    lastField.value = value.slice(0, s) + text + value.slice(t);
    lastField.focus();
    lastField.selectionStart = lastField.selectionEnd = s + text.length;
  });

  // Campaign editor: add / remove steps.
  const steps = document.querySelector("[data-steps]");
  const addStep = document.querySelector("[data-add-step]");
  if (steps && addStep) {
    const renumber = () => {
      steps.querySelectorAll(".step").forEach((el, i) => {
        el.querySelector("[data-step-title]").textContent = i === 0 ? "Email 1 — first contact" : `Email ${i + 1} — follow-up`;
        el.querySelector("[data-delay-label]").textContent = i === 0 ? "Send after enrolling (days)" : "Days after the previous email";
        el.querySelector("[data-subject-hint]").textContent = i === 0 ? "" : "Leave blank to send as a reply in the same thread (recommended for bumps).";
      });
    };
    addStep.addEventListener("click", (e) => {
      e.preventDefault();
      const tpl = document.querySelector("#step-template").content.cloneNode(true);
      steps.appendChild(tpl);
      renumber();
    });
    steps.addEventListener("click", (e) => {
      if (e.target.matches("[data-remove-step]")) {
        e.preventDefault();
        if (steps.querySelectorAll(".step").length > 1) e.target.closest(".step").remove();
        renumber();
      }
    });
    renumber();
  }

  // Compose box: fill from a saved template.
  const picker = document.querySelector("[data-template-picker]");
  if (picker) {
    picker.addEventListener("change", async () => {
      if (!picker.value) return;
      const res = await fetch(picker.value);
      if (!res.ok) return;
      const data = await res.json();
      const form = picker.closest("form");
      if (data.subject) form.querySelector("[name=subject]").value = data.subject;
      form.querySelector("[name=body]").value = data.body;
      picker.value = "";
    });
  }

  // Reply button pre-fills the compose box with the thread subject.
  document.querySelectorAll("[data-reply-to]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const form = document.querySelector("#compose form");
      form.querySelector("[name=in_reply_to]").value = btn.dataset.replyTo;
      form.querySelector("[name=subject]").value = btn.dataset.subject;
      form.querySelector("[data-reply-note]").hidden = false;
      form.querySelector("[name=body]").focus();
    });
  });
  const clearReply = document.querySelector("[data-clear-reply]");
  if (clearReply) {
    clearReply.addEventListener("click", (e) => {
      e.preventDefault();
      const form = clearReply.closest("form");
      form.querySelector("[name=in_reply_to]").value = "";
      form.querySelector("[data-reply-note]").hidden = true;
    });
  }
});
