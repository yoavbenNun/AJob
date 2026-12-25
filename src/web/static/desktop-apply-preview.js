(() => {
  "use strict";
  function bindProgress() {
    const progress = document.querySelector("[data-apply-progress]");
    if (!progress || progress.dataset.bound === "yes") return;
    progress.dataset.bound = "yes";
    const pending = Array.from(progress.querySelectorAll("[data-milestone]:not(:disabled)"));
    const notice = progress.querySelector(".desktop-apply-progress-message");
    let saving = false;
    pending.forEach(box => {
      box.addEventListener("change", async () => {
        if (saving || !box.checked) return;
        saving = true;
        pending.forEach(item => { item.disabled = true; });
        notice.textContent = "Recording milestone...";
        const fields = new URLSearchParams({artifact_id: progress.dataset.artifactId,
          expected_status: "applied", milestone: box.dataset.milestone,
          recorded: "yes", csrf_token: progress.dataset.csrf});
        try {
          const response = await fetch(`/jobs/${encodeURIComponent(progress.dataset.jobId)}/apply-preview/milestone`, {
            method: "POST", credentials: "same-origin", headers: {Accept: "application/json"}, body: fields
          });
          if (!response.ok) throw new Error(response.status === 409
            ? "Progress changed. Refresh to see the current record."
            : "Could not record the milestone. Try again.");
          const result = await response.json();
          if (result.recorded !== box.dataset.milestone) throw new Error("Unexpected record response.");
          if (document.querySelector("[data-focused-workspace]")) {
            document.dispatchEvent(new CustomEvent("ajob:focused-milestone", {detail:{jobId:progress.dataset.jobId}}));
          } else window.location.reload();
        } catch (error) {
          box.checked = false;
          pending.forEach(item => { item.disabled = false; });
          notice.textContent = error.message;
          saving = false;
        }
      });
    });
  }
  bindProgress();
  document.addEventListener("ajob:focused-render", bindProgress);
  const dialog = document.querySelector(".desktop-apply-dialog");
  if (!dialog) return;
  const form = dialog.querySelector("form");
  const contact = form.elements.namedItem("contact");
  const check = form.elements.namedItem("message_sent");
  const generate = dialog.querySelector("[data-apply-generate]");
  const apply = dialog.querySelector("[data-apply-confirm]");
  const download = dialog.querySelector(".desktop-apply-download");
  const message = dialog.querySelector(".desktop-apply-message");
  let selected, artifact, busy = false, serial = 0;
  function update() {
    generate.disabled = busy || !contact.value.trim();
    check.disabled = busy || !artifact;
    apply.disabled = busy || !artifact || !contact.value.trim() || !check.checked;
    form.setAttribute("aria-busy", String(busy));
  }
  function invalidate() {
    artifact = null;
    download.hidden = true;
    download.removeAttribute("href");
    check.checked = false;
    message.textContent = "";
    update();
  }
  function fields(extra = {}) {
    return new URLSearchParams({contact: contact.value.trim(), expected_status: selected.jobStatus,
      csrf_token: selected.csrf, ...extra});
  }
  async function post(path, body) {
    const response = await fetch(`/jobs/${encodeURIComponent(selected.jobId)}/apply-preview/${path}`, {
      method: "POST", credentials: "same-origin", headers: {Accept: "application/json"}, body
    });
    if (!response.ok) {
      if (response.status === 409) throw new Error("Job or artifact changed. Refresh and try again.");
      throw new Error("Could not complete the preview action. Try again.");
    }
    return response.json();
  }
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-desktop-apply-open]");
    if (!button || dialog.open) return;
    serial++;
    selected = {...button.dataset};
    busy = false;
    form.reset();
    dialog.querySelector(".desktop-apply-job").textContent = selected.jobTitle;
    invalidate();
    dialog.showModal();
    contact.focus();
  });
  dialog.querySelector("[data-apply-cancel]").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { serial++; busy = false; invalidate(); });
  contact.addEventListener("input", () => { serial++; busy = false; invalidate(); });
  check.addEventListener("change", update);
  generate.addEventListener("click", async () => {
    if (generate.disabled || !selected) return;
    const request = ++serial;
    invalidate(); busy = true; update();
    message.textContent = "Generating mock PDF...";
    try {
      const result = await post("generate", fields());
      if (request !== serial || !dialog.open) return;
      if (!/^[0-9a-f]{32}$/.test(result.artifact_id)) throw new Error("Unexpected artifact response.");
      artifact = result.artifact_id;
      download.href = `/jobs/${encodeURIComponent(selected.jobId)}/apply-preview/pdf/${artifact}`;
      download.hidden = false;
      message.textContent = "Mock CV generated. Download it before proceeding.";
    } catch (error) { if (request === serial) message.textContent = error.message; }
    finally { if (request === serial) { busy = false; update(); } }
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (apply.disabled || !selected) return;
    const request = ++serial;
    busy = true; update();
    // Freeze contact/cancel during confirmation to prevent ambiguous final state.
    contact.readOnly = true;
    dialog.querySelector("[data-apply-cancel]").disabled = true;
    try {
      const result = await post("confirm", fields({artifact_id: artifact, message_sent: "yes"}));
      if (request !== serial || !dialog.open) return;
      if (result.status !== "applied") throw new Error("Could not verify the recorded status.");
      if (document.querySelector("[data-focused-workspace]")) {
        const jobId = selected.jobId;
        // Reset controls before close invalidates this request's serial.
        busy = false;
        contact.readOnly = false;
        dialog.querySelector("[data-apply-cancel]").disabled = false;
        dialog.close();
        document.dispatchEvent(new CustomEvent("ajob:focused-applied", {detail:{jobId}}));
      } else window.location.assign(`/jobs/${encodeURIComponent(selected.jobId)}`);
    } catch (error) { if (request === serial) message.textContent = error.message; }
    finally { if (request === serial) { busy = false; contact.readOnly = false;
      dialog.querySelector("[data-apply-cancel]").disabled = false; update(); } }
  });
  dialog.addEventListener("cancel", event => { if (busy && contact.readOnly) event.preventDefault(); });
})();
