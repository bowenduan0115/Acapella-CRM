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
        el.hidden = !el.dataset.forAction.split(" ").includes(action.value);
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

  // Search results: follow the email lookup. Reload to show new emails, but never
  // while someone has ticked places (that would lose their selection).
  const progressBox = document.querySelector("[data-email-progress]");
  if (progressBox) {
    let polls = 0;
    const poll = async () => {
      try {
        const data = await (await fetch(progressBox.dataset.emailProgress, { credentials: "same-origin" })).json();
        progressBox.querySelector("[data-progress-text]").textContent = `${data.checked} of ${data.total} checked`;
        progressBox.querySelector("[data-progress-bar]").style.width = data.total ? `${(100 * data.checked) / data.total}%` : "0%";
        polls += 1;
        const nothingTicked = !document.querySelector(".result-check:checked");
        if (nothingTicked && (data.status !== "finding_emails" || polls % 3 === 0)) {
          window.location.reload();
          return;
        }
        if (data.status !== "finding_emails") {
          progressBox.querySelector("[data-progress-text]").textContent = "All done. Refresh the page to see every email.";
          return;
        }
      } catch (e) { /* try again next time */ }
      setTimeout(poll, 4000);
    };
    setTimeout(poll, 4000);
  }
});
