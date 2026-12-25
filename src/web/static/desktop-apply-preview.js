(() => {
  "use strict";
  const progress = document.querySelector("[data-apply-progress]");
  if (progress) {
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
          const response = await fetch(`/jobs/${encodeURIComponent(progress.dataset.jobId)}/${progress.dataset.applyMode === "real" ? "apply" : "apply-preview"}/milestone`, {
            method: "POST", credentials: "same-origin", headers: {Accept: "application/json", "Content-Type": "application/x-www-form-urlencoded"}, body: fields
          });
          if (!response.ok) throw new Error(response.status === 409
            ? "Progress changed. Refresh to see the current record."
            : "Could not record the milestone. Try again.");
          const result = await response.json();
          if (result.recorded !== box.dataset.milestone) throw new Error("Unexpected record response.");
          window.location.reload();
        } catch (error) {
          box.checked = false;
          pending.forEach(item => { item.disabled = false; });
          notice.textContent = error.message;
          saving = false;
        }
      });
    });
  }
  const dialog = document.querySelector(".desktop-apply-dialog");
  if (!dialog) return;
  const form = dialog.querySelector("form");
  const real = dialog.dataset.applyMode === "real";
  const endpoint = real ? "apply" : "apply-preview";
  const newOperation = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), v => v.toString(16).padStart(2, "0")).join("");
  let generationOperation, confirmationOperation, downloaded = false, blocked = false;
  const contact = form.elements.namedItem("contact");
  const check = form.elements.namedItem("message_sent");
  const generate = dialog.querySelector("[data-apply-generate]");
  const apply = dialog.querySelector("[data-apply-confirm]");
  const download = dialog.querySelector(".desktop-apply-download");
  const message = dialog.querySelector(".desktop-apply-message");
  let selected, artifact, busy = false, serial = 0;
  function update() {
    generate.disabled = busy || blocked || !contact.value.trim() || (real && !!artifact);
    check.disabled = busy || blocked || !artifact || (real && !downloaded);
    apply.disabled = busy || blocked || !artifact || !contact.value.trim() || !check.checked;
    form.setAttribute("aria-busy", String(busy));
    if (real) { contact.readOnly = busy || blocked || !!artifact; }
  }
  function invalidate() {
    artifact = null; downloaded = false;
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
    const response = await fetch(`/jobs/${encodeURIComponent(selected.jobId)}/${endpoint}/${path}`, {
      method: "POST", credentials: "same-origin", headers: {Accept: "application/json", "Content-Type": "application/x-www-form-urlencoded"}, body
    });
    if (!response.ok) {
      if (real && response.status === 503) {
        const failure = await response.json().catch(() => ({}));
        if (failure.error === "generation_not_started") { generationOperation = undefined; throw new Error("Generation did not start. Correct the setup before trying again."); }
      }
      if (real && response.status === 409) {
        const failure = await response.json().catch(() => ({}));
        if (failure.error === "pending_operation") { blocked = true; throw new Error("The operation is pending. No additional request will be sent; reopen to check its saved state."); }
      }
      if (response.status === 409) throw new Error("Job or artifact changed. Refresh and try again.");
      throw new Error("Could not complete the Apply action. Try again.");
    }
    return response.json();
  }
  async function restore() {
    if (!real) return;
    const request = ++serial;
    busy = true; blocked = false; update();
    message.textContent = "Checking for saved application work...";
    try {
      const state = await post("resume", new URLSearchParams({expected_status: selected.jobStatus, csrf_token: selected.csrf}));
      if (request !== serial || !dialog.open) return;
      if (state.state === "empty") {
        message.textContent = "";
      } else if (state.state === "ready" && /^[0-9a-f]{32}$/.test(state.artifact_id)
                 && typeof state.contact === "string" && state.contact.trim() && state.contact.length <= 120) {
        contact.value = state.contact;
        artifact = state.artifact_id;
        download.href = "/jobs/" + encodeURIComponent(selected.jobId) + "/apply/pdf/" + artifact;
        download.hidden = false;
        message.textContent = "Saved PDF found. Download and review it; no new paid request is needed.";
      } else {
        blocked = true;
        message.textContent = state.state === "pending_generation"
          ? "PDF generation is pending or uncertain. No new request will be sent."
          : state.state === "pending_confirmation"
            ? "Application confirmation is pending. Check the saved status with the owner."
            : "Application already recorded or unavailable. Refresh to check.";
      }
    } catch (err) {
      if (request === serial && dialog.open) {
        blocked = true;
        message.textContent = "Could not safely resume this job. No new request will be sent; review the saved application.";
      }
    } finally {
      if (request === serial) { busy = false; update(); }
    }
  }
  document.querySelectorAll("[data-desktop-apply-open]").forEach(button => {
    button.addEventListener("click", () => {
      serial++;
      selected = {...button.dataset}; generationOperation = confirmationOperation = undefined; blocked = false;
      busy = false;
      form.reset();
      dialog.querySelector(".desktop-apply-job").textContent = selected.jobTitle;
      invalidate();
      dialog.showModal();
      contact.focus();
      void restore();
    });
  });
  dialog.querySelector("[data-apply-cancel]").addEventListener("click", () => { if (!real || !busy) dialog.close(); });
  dialog.addEventListener("close", () => { serial++; busy = false; blocked = false; invalidate(); });
  contact.addEventListener("input", () => { if (real && (busy || artifact || blocked)) return; generationOperation = confirmationOperation = undefined; serial++; busy = false; blocked = false; invalidate(); });
  check.addEventListener("change", update);
  download.addEventListener("click", () => { if (real && artifact) { downloaded = true; update(); } });
  generate.addEventListener("click", async () => {
    if (generate.disabled || !selected) return;
    if (real) { generationOperation ||= newOperation(); }
    const request = ++serial;
    invalidate(); busy = true; update();
    message.textContent = real ? "Generating tailored PDF..." : "Generating mock PDF...";
    try {
      const result = await post("generate", fields(real ? {operation_id: generationOperation} : {}));
      if (request !== serial || !dialog.open) return;
      if (!/^[0-9a-f]{32}$/.test(result.artifact_id)) throw new Error("Unexpected artifact response.");
      artifact = result.artifact_id;
      download.href = `/jobs/${encodeURIComponent(selected.jobId)}/${endpoint}/pdf/${artifact}`;
      download.hidden = false;
      message.textContent = real ? "Download and review your PDF before proceeding." : "Mock CV generated. Download it before proceeding.";
    } catch (error) { if (request === serial) message.textContent = error.message; }
    finally { if (request === serial) { busy = false; update(); } }
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (apply.disabled || !selected) return;
    if (real) confirmationOperation ||= newOperation();
    const request = ++serial;
    busy = true; update();
    // Freeze contact/cancel during confirmation to prevent ambiguous final state.
    contact.readOnly = true;
    dialog.querySelector("[data-apply-cancel]").disabled = true;
    try {
      const result = await post("confirm", fields({artifact_id: artifact, message_sent: "yes", ...(real ? {operation_id: confirmationOperation, pdf_reviewed: "yes"} : {})}));
      if (request !== serial || !dialog.open) return;
      if (result.status !== "applied") throw new Error("Could not verify the recorded status.");
      window.location.assign(`/jobs/${encodeURIComponent(selected.jobId)}`);
    } catch (error) { if (request === serial) message.textContent = error.message; }
    finally { if (request === serial) { busy = false; contact.readOnly = false;
      dialog.querySelector("[data-apply-cancel]").disabled = false; update(); } }
  });
  dialog.addEventListener("cancel", event => { if (busy && contact.readOnly) event.preventDefault(); });
})();
