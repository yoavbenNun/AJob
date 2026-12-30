(() => {
  "use strict";
  const toast = document.querySelector(".desktop-status-toast");
  if (!toast) return;
  let timer;
  const scheduleHide = () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => { toast.hidden = true; }, 1920);
  };
  const showSuccess = (message = "Job status updated") => {
    toast.hidden = true;
    toast.querySelector("span:last-child").textContent = message;
    void toast.offsetWidth; // Restart the animation on back-to-back saves.
    toast.hidden = false;
    scheduleHide();
  };
  document.addEventListener("ajob:status-saved", (event) => {
    showSuccess(event.detail === "move" ? "Job status changed" : "Job status updated");
  });
  if (!toast.hidden) {
    scheduleHide();
    const url = new URL(window.location.href);
    if (url.searchParams.has("updated")) {
      url.searchParams.delete("updated");
      window.history.replaceState(window.history.state, "", url);
    }
  }
  const form = document.querySelector(".detail-stage-form");
  const error = document.querySelector(".desktop-status-error");
  if (!form || !error || !window.fetch) return;
  const buttons = [...form.querySelectorAll("button[name=status]")];
  let pending = false;
  form.addEventListener("submit", async (event) => {
    const button = event.submitter;
    if (!button || !buttons.includes(button)) return;
    event.preventDefault();
    if (pending) return;
    pending = true;
    const body = new URLSearchParams(new FormData(form));
    body.set("status", button.value);
    error.hidden = true;
    toast.hidden = true;
    form.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(form.action, {
        method: "POST", credentials: "same-origin", body,
        headers: { Accept: "application/json" }
      });
      if (!response.ok) {
        error.textContent = response.status === 409
          ? "This job changed. Refresh before trying again."
          : "Could not save the job status. Please try again.";
        error.hidden = false;
        return;
      }
      const saved = await response.json();
      const active = buttons.find(item => item.value === saved.stage);
      if (!active || !["new", "reviewed", "applied"].includes(saved.status)) throw new Error("Unexpected response");
      form.elements.namedItem("expected_status").value = saved.status;
      for (const item of buttons) {
        item.setAttribute("aria-pressed", String(item === active));
        item.disabled = item === active;
      }
      showSuccess();
      if (document.querySelector('.desktop-apply-dialog, [data-manual-progress]')) window.location.reload();
    } catch {
      error.textContent = "Could not confirm the save. Refresh to check the current status.";
      error.hidden = false;
    } finally {
      pending = false;
      form.removeAttribute("aria-busy");
    }
  });
})();
