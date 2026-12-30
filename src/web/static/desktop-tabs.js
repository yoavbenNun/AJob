(() => {
  "use strict";
  const container = document.querySelector("#desktop-tab-results");
  if (!container || !window.fetch || !window.AbortController) return;
  const views = ["relevant", "possible", "reviewed", "applied", "all"];
  const links = [...document.querySelectorAll("[data-triage-target], .desktop-all-discoveries")];
  const current = () => new URL(location.href).searchParams.get("relevance") || "relevant";
  let displayed = current(), snapshot = null, revision = null, rendered = null, epoch = 0, writes = 0;
  let controller = null, queued = null, refreshTimer = null, newestAt = 0;
  const idle = () => !writes && !document.querySelector(
    ".note-editor.is-open, .triage-dragging, .triage-feedback:not([hidden]), [aria-busy=true], .add-job-dialog[open]"
  ) && ![...container.querySelectorAll("textarea")].some(t => t.value !== t.defaultValue);
  function compatible(url) {
    return url.origin === location.origin && url.pathname === "/" &&
      [...url.searchParams.keys()].every(k => ["relevance","selected"].includes(k)) &&
      views.includes(url.searchParams.get("relevance") || "relevant");
  }
  function stats(data, view) {
    for (const link of links) {
      const stage = link.dataset.triageTarget;
      if (stage) {
        link.classList.toggle("stat-card--accent", stage === view);
        if (stage === view) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
        link.querySelector("strong").textContent = String(data.stats[stage]);
      } else link.hidden = view === "all";
    }
    document.querySelector(".results-meta .count").textContent = data.views[view].count + " shown";
  }
  function render(data, view, url = null, push = false) {
    if (writes) return false;
    if (url && push) history.pushState(null, "", url);
    displayed = view;
    stats(data, view);
    const html = data.views[view].html;
    const fragment = document.createElement("template");
    fragment.innerHTML = html;
    container.replaceChildren(fragment.content);
    rendered = html;
    document.dispatchEvent(new CustomEvent("ajob:tab-render"));
    if (url?.hash === "#opportunities") document.querySelector("#opportunities").scrollIntoView();
    return true;
  }
  function invalidate() {
    epoch++;
    snapshot = null; revision = null; newestAt = 0;
    delete container.dataset.batchReady;
    controller?.abort();
    controller = null;
    clearTimeout(refreshTimer);
  }
  async function refresh() {
    if (writes || document.hidden || controller || !compatible(new URL(location.href))) return;
    const version = epoch;
    const c = new AbortController();
    controller = c;
    const timeout = setTimeout(() => c.abort(), 12000);
    try {
      const r = await fetch("/?desktop_batch=true", {
        credentials:"same-origin", mode:"same-origin", cache:"no-store", signal:c.signal,
        headers:revision ? {Accept:"application/json","If-None-Match":revision} : {Accept:"application/json"}
      });
      if (r.status === 304 && snapshot && version === epoch && !writes && !c.signal.aborted) {
        newestAt = performance.now();
        if (idle() && rendered !== snapshot.views[displayed].html) render(snapshot,displayed);
        return;
      }
      if (!r.ok || !r.headers.get("content-type")?.includes("application/json")) throw Error("batch unavailable");
      const data = await r.json();
      if (version !== epoch || writes || c.signal.aborted) return;
      if (!views.every(v => typeof data.views?.[v]?.html === "string" &&
        Number.isSafeInteger(data.views[v].count) && data.views[v].count >= 0) ||
        !views.filter(v => v !== "all").every(v => Number.isSafeInteger(data.stats?.[v]))) throw Error("invalid batch");
      snapshot = data; revision = r.headers.get("etag"); newestAt = performance.now();
      container.dataset.batchReady = "true";
      // On the first batch (or after a write), avoid resetting the active card
      // immediately unless safe; a later refresh still sees any changed markup.
      if (idle() && (rendered !== data.views[displayed].html)) render(data, displayed);
    } catch (_) {
      if (version === epoch) { snapshot = null; revision = null; newestAt = 0; delete container.dataset.batchReady; }
    } finally {
      clearTimeout(timeout);
      if (controller === c) controller = null;
    }
  }
  const fresh = () => snapshot && performance.now() - newestAt < 20000;
  function navigate(url, push) {
    const view = url.searchParams.get("relevance") || "relevant";
    if (writes) { queued = {url,push}; return; }
    if (!fresh() || !compatible(url)) { location.assign(url); return; }
    if (view !== displayed || rendered !== snapshot.views[view].html) render(snapshot,view,url,push);
    else if (push) history.pushState(null,"",url);
  }
  document.addEventListener("click", event => {
    const link = event.target.closest("[data-triage-target], .desktop-all-discoveries");
    if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
      event.shiftKey || event.altKey || link.target) return;
    const url = new URL(link.href);
    if (!compatible(url)) return;
    // With no warm snapshot, the original link remains the safe fallback.
    if (!fresh() && !writes) return;
    event.preventDefault();
    navigate(url,true);
  });
  window.addEventListener("popstate", () => {
    const url = new URL(location.href);
    if (!compatible(url) || current() !== displayed) navigate(url,false);
  });
  document.addEventListener("ajob:cache-write", event => {
    if (event.detail === "start") { writes++; invalidate(); }
    if (event.detail === "end") {
      writes = Math.max(0,writes-1);
      if (!writes) {
        if (queued) { const target=queued; queued=null; location.assign(target.url); return; }
        refreshTimer = setTimeout(refresh,250);
      }
    }
  });
  window.addEventListener("focus", () => { if (!writes) { invalidate(); void refresh(); } });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !writes) { invalidate(); void refresh(); }
  });
  window.addEventListener("pageshow", event => { if (event.persisted) { invalidate(); void refresh(); } });
  // First paint is the original SSR page. Load after it has had a chance to paint.
  requestAnimationFrame(() => requestAnimationFrame(() => { void refresh(); }));
  setInterval(refresh,15000);
})();
