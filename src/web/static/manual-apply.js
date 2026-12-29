(() => {
  "use strict";
  const dialog = document.querySelector('[data-apply-mode="manual"]');
  if (!dialog) return;
  const form = dialog.querySelector("form"), check = form.elements.namedItem("message_sent"),
    confirm = dialog.querySelector("[data-manual-confirm]"),
    notice = dialog.querySelector("[data-manual-notice]"),
    cancels = [...dialog.querySelectorAll("[data-manual-cancel]")];
  let selected, operation, busy = false, blocked = false, serial = 0;
  const freshOperation = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), v => v.toString(16).padStart(2,"0")).join("");
  const post = async (id, action, fields) => {
    const response = await fetch("/jobs/" + encodeURIComponent(id) + "/apply/" + action, {
      method:"POST", credentials:"same-origin", mode:"same-origin", cache:"no-store",
      headers:{"Content-Type":"application/x-www-form-urlencoded",Accept:"application/json"},
      body:new URLSearchParams(fields)
    });
    if (!response.ok) {
      const failure = await response.json().catch(() => ({}));
      if (failure.error === "pending_operation") throw new Error("Confirmation is pending. Refresh before doing anything else.");
      throw new Error(response.status === 409 ? "Application changed. Refresh to check its saved state." : "Could not save application. Refresh to check its saved state.");
    }
    return response.json();
  };
  const update = () => {
    check.disabled = busy || blocked;
    confirm.disabled = busy || blocked || !check.checked;
    form.setAttribute("aria-busy", String(busy));
    cancels.forEach(button => {button.disabled = busy;});
  };
  document.querySelectorAll("[data-desktop-apply-open],[data-mobile-apply-open]").forEach(button => {
    button.addEventListener("click", async () => {
      const n = ++serial;
      selected = {...button.dataset}; operation = undefined;
      form.reset(); busy = true; blocked = false; update();
      dialog.querySelector(".desktop-apply-job,.mobile-apply-job").textContent = selected.jobTitle;
      const historical = (selected.jobStatus || selected.expectedStatus) === "applied";
      dialog.querySelector("h2").textContent = historical ? "Track progress" : "Apply";
      confirm.textContent = historical ? "Save progress" : "Apply";
      notice.textContent = "Checking saved application…";
      dialog.showModal();
      try {
        const result = await post(selected.jobId,"resume",{
          expected_status:selected.jobStatus || selected.expectedStatus,csrf_token:selected.csrf
        });
        if (n !== serial || !dialog.open) return;
        blocked = result.state !== "empty";
        notice.textContent = blocked ? "Application already recorded or pending. Refresh to check." : "";
      } catch (error) { if(n === serial) {blocked = true; notice.textContent = error.message;} }
      finally {if(n === serial) {busy = false; update(); if(!blocked) check.focus();}}
    });
  });
  check.addEventListener("change",update);
  cancels.forEach(button => button.addEventListener("click",() => {if (!busy) dialog.close();}));
  dialog.addEventListener("cancel",event => {if(busy) event.preventDefault();});
  dialog.addEventListener("close",() => {serial++; busy = false; blocked = false;});
  form.addEventListener("submit",async event => {
    event.preventDefault();
    if (confirm.disabled || !selected) return;
    operation ||= freshOperation();
    const n = ++serial; busy = true; update();
    notice.textContent = "Saving application…";
    try {
      const result = await post(selected.jobId,"confirm",{
        expected_status:selected.jobStatus || selected.expectedStatus,csrf_token:selected.csrf,
        operation_id:operation,message_sent:"yes"
      });
      if(n !== serial || !dialog.open) return;
      if(result.status !== "applied") throw new Error("Could not verify the saved status.");
      window.location.assign("/jobs/" + encodeURIComponent(selected.jobId));
    } catch(error) {
      if(n === serial) {blocked = true; notice.textContent = error.message;}
    } finally {if(n === serial) {busy = false; update();}}
  });

  async function milestone(control, wanted) {
    const section = control.closest("[data-manual-progress]");
    if (!section || section.dataset.busy) return;
    section.dataset.busy = "true";
    const controls = [...section.querySelectorAll("[data-manual-toggle]")];
    controls.forEach(item => {item.disabled = true;});
    const message = section.querySelector("[data-manual-progress-notice]");
    message.textContent = "Saving progress…";
    try {
      const result = await post(section.dataset.jobId,"milestone",{
        artifact_id:section.dataset.recordId,expected_status:"applied",csrf_token:section.dataset.csrf,
        milestone:control.dataset.manualToggle,recorded:wanted?"yes":"no",expected_revision:section.dataset.revision
      });
      if(result.checked !== wanted || result.recorded !== control.dataset.manualToggle) throw new Error("Could not verify saved progress.");
      const response = await fetch("/jobs/" + encodeURIComponent(section.dataset.jobId), {
        credentials:"same-origin",cache:"no-store",headers:{Accept:"text/html"}
      });
      if(!response.ok) throw new Error("Saved, but could not verify the new view. Refresh to check.");
      const fresh = new DOMParser().parseFromString(await response.text(),"text/html").querySelector("[data-manual-progress]");
      const row = fresh?.querySelector('[data-milestone-row="' + control.dataset.manualToggle + '"]');
      const toggle = row?.querySelector("[data-manual-toggle]");
      const checked = toggle?.tagName === "INPUT" ? toggle.hasAttribute("checked") : toggle?.getAttribute("aria-checked") === "true";
      if(fresh?.dataset.recordId !== section.dataset.recordId || !toggle || checked !== wanted) throw new Error("Could not verify saved progress. Refresh to check.");
      if(wanted) row.classList.add("just-recorded");
      section.replaceWith(fresh);
      fresh.querySelector("[data-manual-progress-notice]").textContent = "Progress saved.";
      toggle.focus({preventScroll:true});
    } catch(error) {
      if(control.tagName === "INPUT") control.checked = !wanted;
      message.textContent = error.message;
      controls.forEach(item => {item.disabled = false;});
      delete section.dataset.busy;
    }
  }
  document.addEventListener("change",event => {
    const box = event.target.closest("input[data-manual-toggle]");
    if(box && !box.disabled) void milestone(box, box.checked);
  });
  document.addEventListener("click",event => {
    const button = event.target.closest("button[data-manual-toggle]");
    if(button && !button.disabled) {event.preventDefault(); void milestone(button,button.getAttribute("aria-checked") !== "true");}
  });
})();
