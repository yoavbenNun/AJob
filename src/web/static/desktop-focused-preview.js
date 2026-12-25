(() => {
  "use strict";
  const content = document.querySelector("#focused-content");
  if (!content) return;
  const feedback = document.querySelector("#focused-feedback");
  const undo = document.querySelector("#focused-undo");
  let controller, generation = 0, mutating = false, undoJob = null, dragged = null;
  const drafts = new Map();
  const workspace = () => content.querySelector("[data-focused-workspace]");
  const current = () => new URL(workspace().dataset.focusedUrl, location.href);
  const tell = value => { feedback.textContent = value; };
  function saveDraft() {
    const note = content.querySelector("[data-focused-note]:not([hidden]) [data-focused-note-form]");
    if (note) drafts.set(note.dataset.jobId, note.elements.note.value);
  }
  async function navigate(href, {historyMode = "push", focusId = null, focusDetail = false, force = false} = {}) {
    if (mutating && !force) return false;
    const url = new URL(href, location.href);
    if (url.origin !== location.origin || url.pathname !== "/focused") return false;
    url.searchParams.delete("fragment");
    saveDraft();
    controller?.abort();
    controller = new AbortController();
    const ticket = ++generation;
    const request = new URL(url);
    request.searchParams.set("fragment", "1");
    content.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(request, {credentials:"same-origin", signal:controller.signal, cache:"no-store"});
      if (!response.ok) throw Error("Could not load this workspace. Try again.");
      const doc = new DOMParser().parseFromString(await response.text(), "text/html");
      const next = doc.querySelector("[data-focused-workspace]");
      if (ticket !== generation) return false;
      if (!next || next.querySelector("script")) throw Error("Invalid preview response.");
      const canonical = new URL(next.dataset.focusedUrl, location.href);
      if (canonical.origin !== location.origin || canonical.pathname !== "/focused") throw Error("Invalid preview location.");
      content.replaceChildren(document.importNode(next, true));
      if (historyMode === "push") history.pushState(null, "", canonical);
      else if (historyMode === "replace") history.replaceState(null, "", canonical);
      // Focus survives a fragment swap without forcing scroll for desktop rows.
      if (focusId) content.querySelector(`[data-focused-row][data-job-id="${CSS.escape(String(focusId))}"] [data-focused-select]`)?.focus({preventScroll:true});
      if (focusDetail) { const panel = content.querySelector("#focused-detail"); panel?.focus({preventScroll:true}); panel?.scrollIntoView({block:"nearest"}); }
      document.dispatchEvent(new Event("ajob:focused-render"));
      return true;
    } catch (error) {
      if (error.name !== "AbortError" && ticket === generation) tell(error.message || "Could not load workspace.");
      return false;
    } finally {
      if (ticket === generation) content.removeAttribute("aria-busy");
    }
  }
  function stageUrl(stage, jobId = null) {
    const url = current();
    url.searchParams.set("relevance", stage);
    if (jobId) url.searchParams.set("selected", String(jobId)); else url.searchParams.delete("selected");
    return url;
  }
  async function post(url, fields) {
    const response = await fetch(url, {method:"POST", credentials:"same-origin",
      headers:{Accept:"application/json"}, body:fields instanceof URLSearchParams ? fields : new URLSearchParams(fields)});
    if (!response.ok) throw Error(response.status === 409 ? "This job changed. Refresh before trying again." : "Could not save. Please try again.");
    return response.json();
  }
  function startMutation() {
    if (mutating) return false;
    controller?.abort(); ++generation; content.removeAttribute("aria-busy");
    mutating = true; content.setAttribute("aria-busy", "true");
    return true;
  }
  function finishMutation() { mutating = false; content.removeAttribute("aria-busy"); }
  async function move(id, stage, status, csrf) {
    if (!["relevant","possible","reviewed"].includes(stage) || !startMutation()) return;
    try {
      const result = await post(`/jobs/${encodeURIComponent(id)}/status`, {status:stage, expected_status:status, csrf_token:csrf});
      if (result.stage !== stage || !["new","reviewed"].includes(result.status)) throw Error("Could not verify the saved status.");
      const ok = await navigate(stageUrl(stage,id),{focusId:id,force:true});
      if (ok) tell("Job status changed.");
    } catch(error) { tell(error.message); } finally { finishMutation(); }
  }
  content.addEventListener("click", async event => {
    const link = event.target.closest("[data-focused-nav]");
    if (link && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey && event.button === 0) {
      event.preventDefault();
      const row = link.closest("[data-focused-row]");
      const narrow = row && matchMedia("(max-width:730px)").matches && event.detail > 0;
      await navigate(link.href,{focusId:row?.dataset.jobId,focusDetail:narrow});
      return;
    }
    const open = event.target.closest("[data-focused-note-open]");
    if (open) {
      const note = content.querySelector("[data-focused-note]");
      const form = note.querySelector("form");
      if (!note.hidden) { saveDraft(); note.hidden=true; open.setAttribute("aria-expanded","false"); return; }
      if (drafts.has(form.dataset.jobId)) form.elements.note.value=drafts.get(form.dataset.jobId);
      note.hidden = false; open.setAttribute("aria-expanded","true"); form.elements.note.focus(); return;
    }
    const cancel = event.target.closest("[data-focused-note-cancel]");
    if (cancel) {
      const form = cancel.closest("form");
      drafts.delete(form.dataset.jobId); form.reset();
      content.querySelector("[data-focused-note]").hidden=true;
      const trigger=content.querySelector("[data-focused-note-open]"); trigger.setAttribute("aria-expanded","false"); trigger.focus(); return;
    }
    const dismiss = event.target.closest("[data-focused-dismiss]");
    if (dismiss && startMutation()) {
      try {
        const job = {...dismiss.dataset};
        const previousUrl = current();
        const result = await post(`/jobs/${encodeURIComponent(job.jobId)}/dismissal`,{action:"dismiss",csrf_token:job.csrf});
        if (result.status !== "ignored" || result.changed !== true) throw Error("Could not verify dismissal.");
        undoJob = {...job,url:previousUrl}; undo.hidden=false;
        const ok = await navigate(previousUrl,{historyMode:"replace",force:true});
        if (ok) tell("Job dismissed."); undo.focus();
      } catch(error){tell(error.message)} finally {finishMutation();}
    }
  });
  content.addEventListener("submit",async event=>{
    const form=event.target;
    if(form.matches(".focused-status-form")){
      event.preventDefault();
      const stage=event.submitter?.value;
      await move(form.dataset.jobId,stage,form.elements.expected_status.value,form.elements.csrf_token.value);
    }else if(form.matches("[data-focused-note-form]")){
      event.preventDefault(); if(!startMutation())return;
      const id=form.dataset.jobId,error=form.querySelector("[data-focused-note-error]");
      form.querySelectorAll("button").forEach(b=>b.disabled=true);
      try {
        const result=await post(form.action,new URLSearchParams(new FormData(form)));
        if(typeof result.note!=="string")throw Error("Could not verify note save.");
        drafts.delete(id);
        // Hide the editor before replacing it, avoiding saving a stale draft.
        form.closest("[data-focused-note]").hidden=true;
        const ok = await navigate(current(),{historyMode:"replace",force:true});
        if(ok){tell("Note saved.");content.querySelector("[data-focused-note-open]")?.focus();}
      }catch(e){ error.textContent=e.message;error.hidden=false; drafts.set(id,form.elements.note.value); }
      finally{form.querySelectorAll("button").forEach(b=>b.disabled=false);finishMutation();}
    }
  });
  content.addEventListener("keydown",event=>{
    const link=event.target.closest("[data-focused-select]");
    if(link && ["ArrowUp","ArrowDown","Home","End"].includes(event.key)){
      event.preventDefault();
      const links=[...content.querySelectorAll("[data-focused-select]")];
      const index=links.indexOf(link);
      const next=links[event.key==="Home"?0:event.key==="End"?links.length-1:Math.max(0,Math.min(links.length-1,index+(event.key==="ArrowDown"?1:-1)))];
      if(next!==link)navigate(next.href,{focusId:next.closest("[data-focused-row]").dataset.jobId});
    }else if(event.key==="Escape" && event.target.closest("[data-focused-note]")) {
      content.querySelector("[data-focused-note-cancel]")?.click();
    }
  });
  undo.addEventListener("click",async()=>{
    if(!undoJob||!startMutation())return;
    try{
      const job=undoJob;
      const result=await post(`/jobs/${encodeURIComponent(job.jobId)}/dismissal`,{action:"restore",csrf_token:job.csrf});
      if(result.status!==job.status||result.changed!==true)throw Error("Could not confirm restoration.");
      undoJob=null;undo.hidden=true;
      if(await navigate(job.url,{focusId:job.jobId,force:true}))tell("Job restored.");
    }catch(error){tell(error.message)}finally{finishMutation()}
  });
  content.addEventListener("dragstart",event=>{
    const grip=event.target.closest(".focused-grip"); if(!grip||mutating){event.preventDefault();return;}
    dragged={...grip.closest("[data-focused-row]").dataset};
    event.dataTransfer.setData("text/plain",dragged.jobId); event.dataTransfer.effectAllowed="move";
  });
  content.addEventListener("dragover",event=>{
    const tab=event.target.closest("[data-focused-stage]");
    if(dragged&&tab&&tab.dataset.focusedStage!=="applied"){event.preventDefault();tab.classList.add("focused-drag-over");}
  });
  content.addEventListener("dragleave",event=>{event.target.closest("[data-focused-stage]")?.classList.remove("focused-drag-over")});
  content.addEventListener("dragend",()=>{dragged=null;content.querySelectorAll(".focused-drag-over").forEach(tab=>tab.classList.remove("focused-drag-over"))});
  content.addEventListener("drop",async event=>{
    const tab=event.target.closest("[data-focused-stage]");if(!dragged||!tab||tab.dataset.focusedStage==="applied")return;
    event.preventDefault();const job=dragged;dragged=null;tab.classList.remove("focused-drag-over");
    if(job.stage!==tab.dataset.focusedStage)await move(job.jobId,tab.dataset.focusedStage,job.status,job.csrf);
  });
  window.addEventListener("popstate",()=>navigate(location.href,{historyMode:"replace",force:true}));
  document.addEventListener("ajob:focused-applied",async event=>{
    if(await navigate(stageUrl("applied",event.detail.jobId),{focusId:event.detail.jobId}))tell("Application recorded. Stage 1.");
  });
  document.addEventListener("ajob:focused-milestone",async event=>{
    const active=content.querySelector("[data-apply-progress]");
    if(active?.dataset.jobId===event.detail.jobId && await navigate(current(),{historyMode:"replace"}))tell("Milestone recorded.");
  });
  history.replaceState(null,"",current());
})();
