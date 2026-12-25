(() => {
  "use strict";
  const sheet = document.querySelector(".mobile-apply-sheet");
  if (!sheet) return;
  const real = sheet.dataset.applyMode === "real";
  const endpoint = real ? "apply" : "apply-preview";
  const newOperation = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), v => v.toString(16).padStart(2, "0")).join("");
  let generationOperation, confirmationOperation, downloaded = false, blocked = false;
  const form = sheet.querySelector("form"), contact = form.elements.namedItem("contact"),
    check = form.elements.namedItem("message_sent"), generate = sheet.querySelector("[data-mobile-apply-generate]"),
    apply = sheet.querySelector("[data-mobile-apply-confirm]"), artifactBox = sheet.querySelector(".mobile-apply-artifact"),
    download = sheet.querySelector(".mobile-apply-download"), message = sheet.querySelector(".mobile-apply-message"),
    cancels = [...sheet.querySelectorAll("[data-mobile-apply-cancel]")];
  let selected = null, artifact = null, busy = false, confirming = false, serial = 0;
  function update() {
    generate.disabled = busy || blocked || !contact.value.trim() || (real && !!artifact);
    check.disabled = busy || blocked || !artifact || (real && !downloaded);
    apply.disabled = busy || blocked || !artifact || !contact.value.trim() || !check.checked;
    generate.classList.toggle("primary-button", !artifact && !!contact.value.trim());
    generate.classList.toggle("secondary-button", !!artifact || !contact.value.trim());
    apply.classList.toggle("primary-button", !!artifact);
    apply.classList.toggle("secondary-button", !artifact);
    contact.readOnly = confirming;
    cancels.forEach(button => { button.disabled = confirming; });
    form.setAttribute("aria-busy", String(busy));
    if (real) { contact.readOnly = busy || blocked || !!artifact; }
    const current = !contact.value.trim() ? "contact" : !artifact ? "cv" : "confirm";
    const names = ["contact", "cv", "confirm"];
    sheet.querySelectorAll("[data-step]").forEach(node => {
      const step = node.dataset.step;
      node.classList.toggle("current", step === current);
      node.classList.toggle("done", names.indexOf(step) < names.indexOf(current));
      if (step === current) node.setAttribute("aria-current", "step");
      else node.removeAttribute("aria-current");
    });
  }
  function invalidate() {
    artifact = null; downloaded = false; artifactBox.hidden = true; generate.textContent = "Generate Tailored CV";
    download.removeAttribute("href"); check.checked = false;
    message.textContent = ""; update();
  }
  function fields(extra = {}) {
    return { contact: contact.value.trim(), expected_status: selected.expectedStatus, csrf_token: selected.csrf, ...extra };
  }
  async function post(jobId, path, body) {
    const response = await fetch(`/jobs/${encodeURIComponent(jobId)}/${endpoint}/${path}`, {
      method: "POST", credentials: "same-origin", mode: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
      body: new URLSearchParams(body)
    });
    if (!response.ok && real && response.status === 503) {
      const failure = await response.json().catch(() => ({}));
      if (failure.error === "generation_not_started") { generationOperation = undefined; throw new Error("Generation did not start. Correct the setup before trying again."); }
    }
    if (!response.ok && real && response.status === 409) {
      const failure = await response.json().catch(() => ({}));
      if (failure.error === "pending_operation") { blocked = true; throw new Error("The operation is pending. No additional request will be sent; reopen to check its saved state."); }
    }
    if (!response.ok) throw new Error(response.status === 409 ? "Job or artifact changed. Refresh and try again." : "Could not complete the Apply action.");
    return response.json();
  }
  async function restore() {
    if (!real) return;
    const request = ++serial;
    busy = true; blocked = false; update();
    message.textContent = "Checking for saved application work...";
    try {
      const state = await post(selected.jobId, "resume", {expected_status: selected.expectedStatus, csrf_token: selected.csrf});
      if (request !== serial || !sheet.open) return;
      if (state.state === "empty") {
        message.textContent = "";
      } else if (state.state === "ready" && /^[0-9a-f]{32}$/.test(state.artifact_id)
                 && typeof state.contact === "string" && state.contact.trim() && state.contact.length <= 120) {
        contact.value = state.contact;
        artifact = state.artifact_id;
        download.href = "/jobs/" + encodeURIComponent(selected.jobId) + "/apply/pdf/" + artifact;
        artifactBox.hidden = false; generate.textContent = "PDF ready";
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
      if (request === serial && sheet.open) {
        blocked = true;
        message.textContent = "Could not safely resume this job. No new request will be sent; review the saved application.";
      }
    } finally {
      if (request === serial) { busy = false; update(); }
    }
  }
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-mobile-apply-open]");
    if (!button || !document.body.contains(button)) return;
    event.preventDefault();
    serial++; selected = {...button.dataset}; generationOperation = confirmationOperation = undefined; blocked = false; busy = confirming = false;
    form.reset(); invalidate(); sheet.querySelector(".mobile-apply-job").textContent = `${selected.company} · ${selected.jobTitle}`;
    sheet.showModal(); contact.focus({preventScroll:true}); void restore();
  });
  cancels.forEach(button => button.addEventListener("click", () => { if (!real || !busy) sheet.close(); }));
  sheet.addEventListener("cancel", event => { if (confirming || (real && busy)) event.preventDefault(); });
  sheet.addEventListener("close", () => { serial++; confirming = busy = false; blocked = false; invalidate(); });
  contact.addEventListener("input", () => { if (real && (busy || artifact || blocked)) return; generationOperation = confirmationOperation = undefined; serial++; busy = false; invalidate(); });
  check.addEventListener("change", update);
  download.addEventListener("click", () => { if (real && artifact) { downloaded = true; update(); } });
  generate.addEventListener("click", async () => {
    if (generate.disabled || !selected) return;
    if (real) { generationOperation ||= newOperation(); }
    const call = ++serial; invalidate(); busy = true; update(); message.textContent = real ? "Generating tailored PDF…" : "Generating mock PDF…";
    try {
      const result = await post(selected.jobId, "generate", fields(real ? {operation_id: generationOperation} : {}));
      if (call !== serial || !sheet.open) return;
      if (!/^[0-9a-f]{32}$/.test(result.artifact_id)) throw new Error("Unexpected artifact response.");
      artifact = result.artifact_id;
      download.href = `/jobs/${encodeURIComponent(selected.jobId)}/${endpoint}/pdf/${artifact}`;
      artifactBox.hidden = false;
      generate.textContent = real ? "PDF ready" : "Generate again";
      message.textContent = real ? "Download and review your PDF before confirming." : "Mock PDF generated. Review it before confirming.";
    } catch (err) { if (call === serial) message.textContent = err.message; }
    finally { if (call === serial) { busy = false; update(); } }
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (apply.disabled || !selected) return;
    if (real) confirmationOperation ||= newOperation();
    const call = ++serial; busy = confirming = true; update();
    try {
      const result = await post(selected.jobId, "confirm", fields({artifact_id:artifact, message_sent:"yes", ...(real ? {operation_id: confirmationOperation, pdf_reviewed: "yes"} : {})}));
      if (call !== serial || !sheet.open) return;
      if (result.status !== "applied") throw new Error("Could not verify saved status.");
      window.location.assign(`/jobs/${encodeURIComponent(selected.jobId)}`);
    } catch (err) { if (call === serial) message.textContent = err.message; }
    finally { if (call === serial) { busy = confirming = false; update(); } }
  });
  document.addEventListener("click", async event => {
    const button = event.target.closest("[data-mobile-milestone]");
    if (!button || button.disabled) return;
    event.preventDefault();
    const error = button.closest(".mobile-apply-record").querySelector(".mobile-apply-milestone-error");
    const pending = Array.from(button.closest(".mobile-apply-record").querySelectorAll("[data-mobile-milestone]")); pending.forEach(control => { control.disabled = true; }); button.setAttribute("aria-busy", "true"); error.hidden = true;
    try {
      const result = await post(button.dataset.jobId, "milestone", { artifact_id:button.dataset.artifactId,
        expected_status:"applied", milestone:button.dataset.mobileMilestone, recorded:"yes", csrf_token:button.dataset.csrf });
      if (result.recorded !== button.dataset.mobileMilestone) throw new Error("Could not verify saved milestone.");
      // Read the committed record back before displaying a checked circle.
      const detail = await fetch(`/jobs/${encodeURIComponent(button.dataset.jobId)}`, {credentials:"same-origin", cache:"no-store", headers:{Accept:"text/html"}});
      if (!detail.ok) throw new Error("Saved, but could not verify the updated view. Refresh to confirm.");
      const fresh = new DOMParser().parseFromString(await detail.text(), "text/html").querySelector(".mobile-apply-record");
      const row = fresh?.querySelector(`[data-milestone-row="${button.dataset.mobileMilestone}"]`);
      if (fresh?.dataset.applicationId !== button.dataset.artifactId || !row?.querySelector("[aria-checked=true]")) throw new Error("Could not verify the saved milestone. Refresh to confirm.");
      const current = button.closest(".mobile-apply-record");
      row.classList.add("just-recorded");
      current.replaceWith(fresh);
      fresh.querySelector(".mobile-apply-announcement").textContent = `${button.getAttribute("aria-label")} recorded.`;
      const next = fresh.querySelector("[data-mobile-milestone]"); if (next) next.focus({preventScroll:true});
    } catch (err) { error.textContent = err.message; error.hidden = false; pending.forEach(control => { control.disabled = false; }); button.removeAttribute("aria-busy"); }
  });
})();
