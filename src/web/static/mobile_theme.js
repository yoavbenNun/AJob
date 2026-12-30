(() => {
  "use strict";
  const controls = ".brand, .theme-toggle, .primary-button, .secondary-button, .job, .back-link, summary";
  let pressed, timeout;
  function showPress(control, duration) {
    clearTimeout(timeout);
    pressed?.removeAttribute("data-press-feedback");
    pressed = control;
    pressed.dataset.pressFeedback = "";
    timeout = setTimeout(() => {
      pressed.removeAttribute("data-press-feedback");
      pressed = undefined;
    }, duration);
  }
  document.addEventListener("click", event => {
    const control = event.target instanceof Element && event.target.closest(controls);
    if (control && !control.matches(":disabled, [aria-disabled='true']")) showPress(control, 480);
  }, true);
})();

(() => {
  "use strict";
  const storageKey = "ajob.appearance";
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)");
  let choice;
  try {
    const stored = localStorage.getItem(storageKey);
    if (stored === "dark" || stored === "light") choice = stored;
  } catch { /* System appearance is still available if storage is blocked. */ }

  function syncTheme() {
    if (choice) root.dataset.theme = choice;
    const isDark = choice ? choice === "dark" : system.matches;
    const color = isDark ? "#12211e" : "#f0f2ec";
    document.querySelectorAll('meta[name="theme-color"]').forEach(meta => {
      const systemColor = meta.media.includes("dark") ? "#12211e" : "#f0f2ec";
      meta.content = choice ? color : systemColor;
    });
    return isDark;
  }

  syncTheme(); // Run before the sheet is applied to prevent a flash on navigation.
  document.addEventListener("DOMContentLoaded", () => {
    const toggle = document.querySelector(".theme-toggle");
    if (!toggle) return;
    const refresh = () => toggle.setAttribute("aria-pressed", String(syncTheme()));
    toggle.addEventListener("click", () => {
      choice = syncTheme() ? "light" : "dark";
      try { localStorage.setItem(storageKey, choice); } catch { /* Apply it for this page anyway. */ }
      refresh();
    });
    system.addEventListener("change", refresh);
    refresh();
    toggle.hidden = false;
  });
})();

(() => {
  "use strict";
  let activeRequest;
  let pendingHistory = false;
  let loadingTimer;
  const main = document.querySelector.bind(document, "#main");
  const status = document.querySelector.bind(document, "#view-status");
  const slowResponseMs = 850;
  const tabMotion = matchMedia("(prefers-reduced-motion: no-preference)");

  function selectedView(tab) {
    return tab ? new URL(tab.href).searchParams.get("view") || "matches" : null;
  }

  function crossfadeTabSelection(previousMain, nextMain, selected) {
    if (!tabMotion.matches) return;
    const from = selectedView(previousMain.querySelector("[data-job-views] [aria-current='page']"));
    if (!from || from === selectedView(selected)) return;
    const previous = [...nextMain.querySelectorAll("[data-job-views] a")]
      .find(tab => selectedView(tab) === from);
    if (!previous) return;
    previous.dataset.tabMotion = "leave";
    selected.dataset.tabMotion = "enter";
    selected.addEventListener("animationend", event => {
      if (event.animationName !== "view-cloud-in") return;
      previous.removeAttribute("data-tab-motion");
      selected.removeAttribute("data-tab-motion");
    });
  }

  function resetLoading() {
    clearTimeout(loadingTimer);
    main().removeAttribute("aria-busy");
    main().querySelectorAll("[data-pending]").forEach(link => link.removeAttribute("data-pending"));
    status().textContent = "";
    status().classList.add("visually-hidden");
  }

  async function showView(url, { link, push, ready }) {
    activeRequest?.abort();
    const controller = new AbortController();
    activeRequest = controller;
    pendingHistory = !push;
    resetLoading();
    const label = link ? link.textContent.trim() : "";
    if (link) {
      link.dataset.pending = "";
      // Give instant visual feedback without announcing a new selected view before it loads.
      status().textContent = "Loading " + label + "…";
    }
    main().setAttribute("aria-busy", "true");
    loadingTimer = setTimeout(() => {
      if (!label) status().textContent = "Loading job view…";
      status().classList.remove("visually-hidden");
    }, slowResponseMs);
    // Stale results remain visible with their own title. No cache, prefetch or local job data.
    try {
      const requested = new URL(url, location.href);
      if (requested.origin !== location.origin || requested.pathname !== "/") throw new Error("Invalid view");
      const response = await fetch(requested, { signal: controller.signal, cache: "no-store",
                                         credentials: "same-origin", mode: "same-origin" });
      if (!response.ok || response.redirected) throw new Error("Could not open view");
      const dom = new DOMParser().parseFromString(await response.text(), "text/html");
      if (ready) await ready;
      if (activeRequest !== controller) return;
      const replacement = dom.querySelector("#main");
      const selected = replacement?.querySelector("[data-job-views] [aria-current='page'], [data-all-discoveries][aria-current='page']");
      if (!selected || !replacement.querySelector("#results-heading")) throw new Error("Unexpected view");
      const rendered = new URL(selected.getAttribute("href"), location.origin);
      const defaults = { view: "matches", q: "", company: "", location: "israel", status: "" };
      const fieldsMatch = Object.entries(defaults).every(([name, fallback]) =>
        (requested.searchParams.get(name) || fallback) === (rendered.searchParams.get(name) || fallback));
      if (rendered.origin !== requested.origin || rendered.pathname !== "/" || !fieldsMatch) {
        throw new Error("Wrong job view");
      }
      const keepFocus = main().contains(document.activeElement);
      if (!ready) crossfadeTabSelection(main(), replacement, selected);
      if (push) history.pushState({ ajobView: true }, "", url);
      pendingHistory = false;
      resetLoading();
      main().replaceWith(replacement);
      window.dispatchEvent(new Event("ajob:view-shown"));
      // Restore meaningful keyboard focus since the triggering anchor has been replaced.
      if (keepFocus) replacement.querySelector("[aria-current='page']").focus({ preventScroll: true });
      status().textContent = replacement.querySelector("#results-heading").textContent.trim() + " loaded.";
    } catch (err) {
      if (activeRequest !== controller || err.name === "AbortError") return;
      // The regular URL remains the source of truth on permissions/network errors.
      if (push) location.assign(url);
      else location.reload();
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    if (!document.querySelector("[data-job-views]") || !window.fetch || !window.AbortController) return;
    history.replaceState({ ajobView: true }, "", location.href);
    document.addEventListener("click", event => {
      if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      const link = event.target.closest("[data-job-views] a");
      if (!link || link.origin !== location.origin || link.pathname !== "/") return;
      event.preventDefault();
      if (!pendingHistory && link.getAttribute("aria-current") === "page") {
        activeRequest?.abort();
        activeRequest = undefined;
        resetLoading();
        window.dispatchEvent(new Event("ajob:swipe-interrupted"));
        return;
      }
      if (link.hasAttribute("data-pending")) return;
      showView(link.href, { link, push: true });
    });
    window.addEventListener("ajob:swipe-select", event => {
      const {link, ready} = event.detail;
      showView(link.href, {link, push: true, ready});
    });
    window.addEventListener("popstate", event => {
      if (event.state?.ajobView) showView(location.href, { push: false });
      else location.reload();
    });
  });
})();

(() => {
  "use strict";
  const mobile = matchMedia("(pointer: coarse)");
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const detailPath = /^\/jobs\/\d+\/?$/;
  const noGesture = "a, button, input, select, textarea, label, summary, [contenteditable], [role='button'], [role='link'], [role='slider'], [role='textbox']";
  const edge = 28;
  let start, surface, frame, settleTimer, suppressUntil = 0, leaving = false;
  let swipeBusy = false;
  const swipeQueue = [];


  const neighborCache = new Map();
  let preview, previewKey;

  function adjacent(main, step) {
    const tabs = [...main.querySelectorAll("[data-job-views] a.view-tab")];
    const index = tabs.findIndex(tab => tab.getAttribute("aria-current") === "page");
    if (tabs.length < 2) return null;
    if (index < 0) {
      // Discoveries is a separate browse page, not a fifth status.
      if (!main.querySelector("[data-all-discoveries][aria-current='page']")) return null;
      return step > 0 ? tabs[0] : tabs[tabs.length - 1];
    }
    return tabs[(index + step + tabs.length) % tabs.length];
  }
  function destination(gesture, dx) {
    if (gesture.detail) return dx > 0 ? new URL("/?view=all", location.origin) : null;
    const next = dx && adjacent(gesture.main, dx < 0 ? 1 : -1);
    if (!next) return null;
    const url = new URL(next.href);
    return url.origin === location.origin && url.pathname === "/" ? url : null;
  }
  function loadNeighbor(url) {
    if (!url || !window.fetch || reducedMotion.matches) return undefined;
    const key = url.href;
    const existing = neighborCache.get(key);
    if (existing && Date.now() - existing.created < 30000) return existing;
    if (neighborCache.size >= 5) neighborCache.delete(neighborCache.keys().next().value);
    const record = {created:Date.now()};
    neighborCache.set(key, record);
    fetch(key, {mode:"same-origin", credentials:"same-origin", cache:"no-store", redirect:"error", priority:"low"})
      .then(reply => {
        if (!reply.ok || reply.url !== key) throw new Error("Unexpected preview response");
        return reply.text();
      }).then(html => {
        const doc = new DOMParser().parseFromString(html, "text/html");
        const main = doc.querySelector("#main");
        const active = main?.querySelector("[data-job-views] [aria-current='page'], [data-all-discoveries][aria-current='page']");
        if (!active || !main.querySelector("#results-heading")) throw new Error("Preview did not contain a job list");
        const rendered = new URL(active.getAttribute("href"), location.origin);
        const defaults = {view:"matches", q:"", company:"", location:"israel", status:""};
        if (rendered.origin !== url.origin || rendered.pathname !== "/" ||
            !Object.entries(defaults).every(([field, fallback]) =>
              (url.searchParams.get(field) || fallback) === (rendered.searchParams.get(field) || fallback))) {
          throw new Error("Preview filters did not match");
        }
        main.removeAttribute("id");
        main.removeAttribute("tabindex");
        main.querySelectorAll("script,iframe,object,embed,input[type=hidden]").forEach(el => el.remove());
        main.querySelectorAll("[id],[data-move-token],[autofocus]").forEach(el => {
          el.removeAttribute("id"); el.removeAttribute("data-move-token"); el.removeAttribute("autofocus");
        });
        record.main = main;
        if (start?.locked && start.dx) follow(start, start.dx);
      }).catch(() => { if (neighborCache.get(key) === record) neighborCache.delete(key); });
    return record;
  }
  function warm(main, detail) {
    if (!main || (!detail && (!mobile.matches || !main.querySelector("[data-job-views]")))) return;
    const gesture = {main, detail};
    loadNeighbor(destination(gesture, 1));
    if (!detail) loadNeighbor(destination(gesture, -1));
  }
  function unmountPreview() {
    preview?.parentElement?.remove();
    preview = undefined;
    previewKey = undefined;
  }
  function showPreview(gesture, dx) {
    const url = destination(gesture, dx);
    const record = url && loadNeighbor(url);
    if (!url) { unmountPreview(); return false; }
    const nextKey = url.href + (record?.main ? ":ready" : ":pending");
    if (previewKey !== nextKey) {
      unmountPreview();
      preview = document.createElement("div");
      preview.className = "swipe-next-panel";
      preview.setAttribute("aria-hidden", "true");
      preview.inert = true;
      // Do not leave an empty white panel or hold the current page stationary on a cold swipe.
      const copy = record?.main ? document.importNode(record.main, true) : document.createElement("div");
      if (!record?.main) {
        copy.className = "wrap";
        const intro = gesture.main.querySelector(".intro");
        if (intro) {
          const heading = intro.cloneNode(true);
          heading.removeAttribute("aria-labelledby");
          heading.querySelectorAll("[id]").forEach(node => node.removeAttribute("id"));
          copy.append(heading);
        }
        const loading = document.createElement("p");
        loading.className = "view-status";
        loading.textContent = adjacent(gesture.main, dx < 0 ? 1 : -1)?.textContent.trim() || "All Discoveries";
        copy.append(loading);
      }
      const clip = document.createElement("div");
      clip.className = "swipe-next-window";
      clip.style.top = Math.max(0, gesture.top) + "px";
      preview.append(copy);
      // As a sibling it is never queried as part of the interactive job list.
      clip.append(preview);
      gesture.main.before(clip);
      previewKey = nextKey;
    }
    preview.style.setProperty("--swipe-origin", (dx > 0 ? -gesture.width : gesture.width) + "px");
    return true;
  }
  function clearMotion() {
    unmountPreview();
    if (frame) cancelAnimationFrame(frame);
    frame = 0;
    clearTimeout(settleTimer);
    if (surface) {
      surface.removeAttribute("data-swipe-motion");
      surface.style.removeProperty("--swipe-x");
      surface = undefined;
    }
  }
  function follow(gesture, dx) {
    if (reducedMotion.matches) return;
    gesture.dx = dx;
    const main = gesture.main;
    if (surface !== main) { clearMotion(); surface = main; }
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      const dx = gesture.dx;
      if (!dx) {
        main.style.setProperty("--swipe-x", "0px");
        if (preview) preview.style.setProperty("--swipe-x", "0px");
        return;
      }
      if (!showPreview(gesture, dx)) {
        main.removeAttribute("data-swipe-motion");
        main.style.removeProperty("--swipe-x");
        return;
      }
      main.dataset.swipeMotion = "tracking";
      main.style.setProperty("--swipe-x", dx + "px");
      preview.dataset.swipeMotion = "tracking";
      preview.style.setProperty("--swipe-x", dx + "px");
    });
  }
  function settle(to = 0, done) {
    if (frame) cancelAnimationFrame(frame);
    frame = 0;
    if (!surface || !preview || reducedMotion.matches) {
      clearMotion(); done?.(); return;
    }
    surface.dataset.swipeMotion = "settling";
    surface.style.setProperty("--swipe-x", to + "px");
    preview.dataset.swipeMotion = "settling";
    preview.style.setProperty("--swipe-x", to + "px");
    clearTimeout(settleTimer);
    settleTimer = setTimeout(() => { if (done) done(); else clearMotion(); }, 165);
  }
  function cancelGesture() {
    start = null;
    if (surface && !leaving && !swipeBusy) settle();
    queueMicrotask(drainSwipes);
  }
  function commitSwipe(step, gesture) {
    const next = adjacent(gesture.main, step);
    if (!next) { settle(); return; }
    swipeBusy = true;
    let release;
    const ready = new Promise(resolve => { release = resolve; });
    window.dispatchEvent(new CustomEvent("ajob:swipe-select", { detail:{link:next,ready} }));
    const dx = -step * gesture.width;
    if ((!preview || Math.sign(gesture.dx || dx) !== Math.sign(dx)) &&
        !reducedMotion.matches && showPreview(gesture, dx)) {
      surface = gesture.main;
      surface.dataset.swipeMotion = preview.dataset.swipeMotion = "tracking";
      surface.style.setProperty("--swipe-x", "0px");
      preview.style.setProperty("--swipe-x", "0px");
      // Establish the initial position before starting the queued transition.
      preview.getBoundingClientRect();
    }
    settle(dx, release);
  }
  function drainSwipes() {
    if (swipeBusy || start || !swipeQueue.length) return;
    const main = document.querySelector("#main");
    if (!main) return;
    commitSwipe(swipeQueue.shift(), {main, detail:false,
      top:main.getBoundingClientRect().top, width:document.documentElement.clientWidth});
  }

  document.addEventListener("DOMContentLoaded", () => {
    const onDetail = detailPath.test(location.pathname) && !!document.querySelector(".job-detail");
    const touchPoint = event => event.touches.length === 1 ? event.touches[0] : null;
    const zoomed = () => window.visualViewport && Math.abs(window.visualViewport.scale - 1) > .03;
    const isMovingJob = () => !!document.querySelector("[data-being-moved]");
    const passive = {passive:true};

    warm(document.querySelector("#main"), onDetail);
    window.addEventListener("ajob:view-shown", () => {
      if (!onDetail) {
        clearMotion(); swipeBusy = false;
        warm(document.querySelector("#main"), false);
        queueMicrotask(drainSwipes);
      }
    });

    window.addEventListener("ajob:swipe-interrupted", () => {
      start = null; swipeBusy = false; swipeQueue.length = 0; clearMotion();
    });
    document.addEventListener("touchstart", event => {
      if (leaving) return;
      if (event.touches.length !== 1) { cancelGesture(); return; }
      start = null;
      if (!swipeBusy) clearMotion();
      if ((!onDetail && !mobile.matches) || zoomed() || event.defaultPrevented ||
          !(event.target instanceof Element)) return;
      const control = event.target.closest(noGesture);
      if (control && (onDetail || !control.matches(".job-detail-trigger"))) return;
      const t = touchPoint(event);
      const main = document.querySelector("#main");
      if (!t || !main) return;
      const rect = main.getBoundingClientRect();
      const width = document.documentElement.clientWidth;
      const inGutter = (t.clientX <= edge || t.clientX >= width - edge) &&
        t.clientY >= Math.max(0, rect.top) && t.clientY <= rect.bottom;
      if (!main.contains(event.target) && !inGutter) return;
      start = {id:t.identifier, x:t.clientX, y:t.clientY, when:performance.now(), main, width,
               top:rect.top, detail:onDetail, locked:false, dx:0, queued:swipeBusy};
      warm(main, onDetail);
    }, passive);

    document.addEventListener("touchmove", event => {
      if (!start) return;
      const t = touchPoint(event);
      if (!t || t.identifier !== start.id || zoomed() || event.defaultPrevented ||
          (!start.queued && !start.main.isConnected) || isMovingJob()) { cancelGesture(); return; }
      const dx = t.clientX - start.x;
      const horizontal = Math.abs(dx);
      const vertical = Math.abs(t.clientY - start.y);
      if (!start.locked) {
        if ((onDetail && dx < -24) || (vertical > 16 && vertical > horizontal)) { cancelGesture(); return; }
        if (horizontal < 9 || horizontal < vertical * 1.65 || (onDetail && dx <= 0)) return;
        if (!event.cancelable) { cancelGesture(); return; }
        start.locked = true;
      }
      if (event.cancelable) event.preventDefault();
      const offset = onDetail ? Math.max(0, dx) : dx;
      if (!start.queued) follow(start, Math.max(-start.width, Math.min(start.width, offset)));
    }, {passive:false});

    window.addEventListener("ajob:job-drag", cancelGesture);
    window.addEventListener("ajob:job-list-updated", () => neighborCache.clear());
    document.addEventListener("touchcancel", () => { cancelGesture(); drainSwipes(); }, passive);
    document.addEventListener("touchend", event => {
      const began = start;
      start = null;
      if (!began) return;
      const t = [...event.changedTouches].find(touch => touch.identifier === began.id);
      if (!t || event.defaultPrevented || event.touches.length || zoomed() || isMovingJob() ||
          (!began.queued && !began.main.isConnected) || (!began.locked && performance.now() - began.when > 850)) {
        if (!swipeBusy) { settle(); drainSwipes(); } return;
      }
      const dx = t.clientX - began.x;
      const dy = Math.abs(t.clientY - began.y);
      const qualifies = Math.abs(dx) >= dy * 1.65 && (onDetail ? dx >= 54 : Math.abs(dx) >= 65);
      if (began.locked || qualifies) {
        if (event.cancelable) event.preventDefault();
        suppressUntil = performance.now() + 330;
      }
      if (!qualifies) { if (!swipeBusy) { settle(); drainSwipes(); } return; }
      if (onDetail) {
        leaving = true;
        settle(began.width, () => location.replace("/?view=all"));
        return;
      }
      const step = dx < 0 ? 1 : -1;
      if (swipeBusy || began.queued) {
        if (swipeQueue.length < 4) swipeQueue.push(step);
        drainSwipes();
      } else commitSwipe(step, began);
    }, {passive:false});
    document.addEventListener("click", event => {
      if (event.isTrusted && performance.now() < suppressUntil &&
          event.target instanceof Element && event.target.closest("#main")) {
        event.preventDefault(); event.stopImmediatePropagation();
      }
    }, true);
    window.addEventListener("pagehide", () => {
      start = null; leaving = false; swipeBusy = false; swipeQueue.length = 0; clearMotion();
    });
  });
})();

(() => {
  "use strict";
  const labels = { matches:"Relevant Roles", possible:"Needs Review", reviewed:"Reviewed", applied:"Applied", all:"All Discoveries" };
  const touchScreen = matchMedia("(pointer: coarse)");
  let press, rail, cue, ghost, over, note, pickerGrip, pickerCard, suppressUntil = 0, busy = false;

  function announce(message, undo) {
    note?.remove();
    const next = document.createElement("div");
    next.className = "job-move-note";
    next.role = "status";
    next.textContent = message;
    if (undo) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Undo";
      button.addEventListener("click", undo, {once:true});
      next.append(button);
    }
    document.body.append(next);
    note = next;
    setTimeout(() => next.remove(), undo ? 10500 : 3400);
  }
  async function save(id, view, token, expected, reason) {
    const fields = expected ? {view,csrf_token:token,expected} : {view,csrf_token:token};
    if (reason) fields.reason = reason;
    const undo = view === "undo-dismiss";
    if (!/^[1-9]\d{0,17}$/.test(id) || !(Object.hasOwn(labels,view) || view === "dismiss" || undo)
        || !(undo ? /^[0-9]{10}:[0-9a-f]{64}$/ : /^[0-9a-f]{64}$/).test(token)) throw new Error("Invalid job or view");
    const reply = await fetch("/jobs/" + id + "/view", {
      method:"POST", mode:"same-origin", credentials:"same-origin", cache:"no-store",
      redirect:"error", referrerPolicy:"same-origin",
      headers:{"Content-Type":"application/x-www-form-urlencoded"},
      body:new URLSearchParams(fields),
    });
    if (!reply.ok) throw new Error("Could not save view");
    const result = await reply.json();
    if (String(result.job_id) !== id || result.view !== view) throw new Error("Unexpected saved view");
    return result;
  }
  function updateDismissed(item, dismissed) {
    if (!item.isConnected || item.hidden === dismissed) return;
    item.hidden = dismissed;
    const section = item.closest(".list-section");
    const badge = section.querySelector(".result-count");
    if (badge) {
      const next = Math.max(0, parseInt(badge.textContent,10) + (dismissed ? -1 : 1));
      if (Number.isFinite(next)) badge.textContent = next + (next === 1 ? " job" : " jobs");
    }
    let empty = section.querySelector(".dismiss-empty");
    const isEmpty = !section.querySelector(".job-list-item:not([hidden])");
    if (isEmpty && !empty) {
      empty = document.createElement("p");
      empty.className = "empty-state dismiss-empty";
      empty.textContent = "No jobs on this page.";
      section.querySelector(".results").after(empty);
    }
    if (empty) empty.hidden = !isEmpty;
    window.dispatchEvent(new Event("ajob:job-list-updated"));
  }
  async function dismiss(button) {
    const card = button.closest(".job[data-move-job]");
    if (!card || busy) return;
    const item = card.closest(".job-list-item");
    const {moveJob:id, moveToken:token, moveExpected:expected} = card.dataset;
    cancel();
    busy = true;
    button.disabled = true;
    try {
      const reply = await save(id, "dismiss", token, expected, button.dataset.reason);
      const disclosure = button.closest(".mobile-reason-menu");
      if (disclosure) disclosure.open = false;
      updateDismissed(item, true);
      announce(reply.reason_saved === false ? "Job dismissed. Reason not saved." : "Job dismissed.", async () => {
        // An undo is bound to the dismissed job and its previous stored status.
        try {
          await save(id, "undo-dismiss", reply.undo, expected);
          updateDismissed(item, false);
          if (!item.isConnected) location.reload();
          else {announce("Job restored."); (disclosure?.querySelector("summary") || button).focus({preventScroll:true});}
        } catch { announce("Could not undo. Refresh to check the job."); }
      });
    } catch { announce("Could not dismiss this job. Refresh and try again."); }
    finally { button.disabled = false; busy = false; }
  }
  function targetAt(x,y) {
    if (!rail?.isConnected) return null;
    const bounds = rail.getBoundingClientRect();
    // Cover the gaps between pills and allow a small margin around the rail.
    if (x < bounds.left - 12 || x > bounds.right + 12 || y < bounds.top - 12 || y > bounds.bottom + 15) return null;
    const options = [...rail.querySelectorAll("[data-drop-view]")].map(node => [node,node.getBoundingClientRect()]);
    const direct = options.find(([,r]) => x >= r.left && x <= r.right);
    if (direct) return direct[0];
    const closest = options.reduce((best, option) => {
      const middle = ([,r]) => (r.left+r.right)/2;
      return !best || Math.abs(x-middle(option)) < Math.abs(x-middle(best)) ? option : best;
    }, null);
    return closest?.[0] || null;
  }
  function fillOver(x,y) {
    const next = targetAt(x,y);
    if (over !== next) {
      over?.removeAttribute("data-over");
      over = next;
      over?.setAttribute("data-over","");
    }
    if (ghost) {
      ghost.style.left = Math.max(10, Math.min(x - 42, innerWidth - ghost.offsetWidth - 10)) + "px";
      // Keep the tab and its cue unobstructed while approaching the bar.
      const belowCue = rail ? rail.getBoundingClientRect().bottom + 32 : 0;
      ghost.style.top = Math.max(4,y + 18,belowCue) + "px";
    }
    return over?.dataset.dropView;
  }
  function showTargets(byTouch) {
    const source = document.querySelector("#main [data-job-views]");
    const options = source ? [...source.querySelectorAll("a[data-drop-view]")] : [];
    if (options.length < 2) return false;
    rail = source;
    if (byTouch) {
      // Copy only the server-rendered permitted targets. Keep the real tab rail
      // in place for navigation; never copy its disabled Apply target.
      rail = document.createElement("nav");
      rail.className = source.className + " job-drag-rail";
      rail.setAttribute("aria-label","Move job between views");
      for (const option of options) {
        const target = option.cloneNode(true);
        target.tabIndex = -1; // Keyboard selection remains on the original rail.
        rail.append(target);
      }
      const card = press.card.getBoundingClientRect();
      const viewport = window.visualViewport;
      const left = viewport?.offsetLeft || 0;
      const top = viewport?.offsetTop || 0;
      const width = viewport?.width || document.documentElement.clientWidth;
      const height = viewport?.height || document.documentElement.clientHeight;
      // Anchor once to the card's top, as close as the visible safe area permits.
      // A viewport change during the gesture cancels instead of shifting targets.
      const railWidth = Math.min(card.width, width - 16);
      if (railWidth <= 0) { rail = null; return false; }
      rail.style.width = railWidth + "px";
      rail.style.left = Math.max(left+8,Math.min(card.left+(card.width-railWidth)/2,left+width-railWidth-8)) + "px";
      document.body.append(rail);
      const y = Math.max(top+8,Math.min(card.top-rail.offsetHeight-24,top+height-rail.offsetHeight-32));
      rail.style.top = "max(calc(env(safe-area-inset-top, 0px) + 8px), " + y + "px)";
    }
    rail.dataset.moveMode = byTouch ? "drag" : "pick";
    cue = document.createElement("span");
    cue.className = "job-move-cue";
    cue.setAttribute("role","status");
    cue.textContent = byTouch ? "Drop on a tab" : "Choose a tab to move";
    rail.append(cue);
    if (!byTouch) rail.querySelector("a[data-drop-view]").focus({preventScroll:true});
    return true;
  }
  function beginDrag() {
    if (!press || !press.card.isConnected || busy || press.drag) return;
    if (!showTargets(true)) return;
    press.drag = true;
    clearTimeout(press.timer);
    press.card.dataset.beingMoved = "";
    window.dispatchEvent(new Event("ajob:job-drag"));
    ghost = document.createElement("div");
    ghost.className = "job-move-preview";
    ghost.setAttribute("aria-hidden","true");
    ghost.textContent = press.card.querySelector("strong")?.textContent.trim() || "Job";
    document.body.append(ghost);
    // No target should get selected until the finger actually moves.
    fillOver(press.lastX,press.lastY);
    over?.removeAttribute("data-over");
    over = null;
  }
  function cancel() {
    if (press) {
      clearTimeout(press.timer);
      press.card.removeAttribute("data-being-moved");
      if (press.drag) suppressUntil = performance.now() + 550;
    }
    press = undefined;
    over?.removeAttribute("data-over");
    if (rail?.classList.contains("job-drag-rail")) rail.remove();
    else rail?.removeAttribute("data-move-mode");
    cue?.remove(); ghost?.remove();
    rail = cue = ghost = over = pickerGrip = pickerCard = null;
  }
  function navigate(view) {
    const link = [...document.querySelectorAll("[data-job-views] .view-tab")].find(a =>
      new URL(a.href).searchParams.get("view") === view);
    const dest = link ? new URL(link.href) : new URL("/?view="+view,location.origin);
    if (dest.origin !== location.origin || dest.pathname !== "/") return;
    location.assign(dest.href);
  }
  async function move(card, view) {
    if (!view || busy || !card.isConnected) return;
    busy = true;
    announce("Moving to " + labels[view] + "…");
    try {
      await save(card.dataset.moveJob,view,card.dataset.moveToken,card.dataset.moveExpected);
      navigate(view);
    } catch {
      announce("Could not move this job. Try again.");
    } finally { busy = false; }
  }
  document.addEventListener("touchstart", event => {
    if (pickerCard && rail?.contains(event.target)) return;
    cancel();
    if (!touchScreen.matches || !window.fetch || busy || event.touches.length !== 1 ||
        event.defaultPrevented || !(event.target instanceof Element) ||
        event.target.closest(".job-quick:not(.job-move-grip), button:not(.job-move-grip), input, select, textarea")) return;
    const card = event.target.closest(".job[data-move-job]");
    if (!card || !card.closest("#main") || Math.abs((window.visualViewport?.scale || 1)-1) > .03) return;
    const t = event.touches[0];
    press = {card,id:t.identifier,x:t.clientX,y:t.clientY,lastX:t.clientX,lastY:t.clientY,
             fromGrip:!!event.target.closest(".job-move-grip"),drag:false};
    press.timer = setTimeout(beginDrag,370);
  },{passive:true});
  document.addEventListener("touchmove", event => {
    if (!press) return;
    const t = event.touches.length === 1 && event.touches[0];
    if (!t || t.identifier !== press.id || !press.card.isConnected) { cancel(); return; }
    press.lastX = t.clientX; press.lastY = t.clientY;
    const distance = Math.hypot(t.clientX-press.x,t.clientY-press.y);
    if (!press.drag) {
      if (press.fromGrip && distance > 7) { beginDrag(); if (!press.drag) return; }
      else if (distance > 14) { cancel(); return; }
      else return;
    }
    if (event.cancelable) event.preventDefault();
    fillOver(t.clientX,t.clientY);
  },{passive:false,capture:true});
  document.addEventListener("touchend", event => {
    if (!press) return;
    const t = Array.from(event.changedTouches).find(t => t.identifier === press.id);
    const curr = press;
    const distance = t && Math.hypot(t.clientX-curr.x,t.clientY-curr.y);
    const view = curr.drag && !event.touches.length && distance > 10 && fillOver(t.clientX,t.clientY);
    if (curr.drag && event.cancelable) event.preventDefault();
    cancel();
    move(curr.card, view);
  },{passive:false,capture:true});
  document.addEventListener("touchcancel",cancel,{passive:true});
  function cancelOnViewportChange() { if (press?.drag) cancel(); }
  window.addEventListener("scroll",cancelOnViewportChange,{passive:true});
  window.addEventListener("resize",cancelOnViewportChange,{passive:true});
  window.visualViewport?.addEventListener("resize",cancelOnViewportChange,{passive:true});
  window.visualViewport?.addEventListener("scroll",cancelOnViewportChange,{passive:true});
  window.addEventListener("ajob:view-shown",cancel);
  document.addEventListener("keydown",event => {
    if (event.key !== "Escape" || !rail) return;
    const grip = pickerGrip;
    cancel(); grip?.focus({preventScroll:true});
  });
  document.addEventListener("click", event => {
    if (!(event.target instanceof Element) || event.defaultPrevented) return;
    if (event.isTrusted && performance.now() < suppressUntil &&
        event.target.closest(".job, [data-job-views]")) {
      event.preventDefault(); event.stopImmediatePropagation(); return;
    }
    if (busy) return;
    const remove = event.target.closest("button.card-dismiss");
    if (remove) {
      event.preventDefault();
      dismiss(remove);
      return;
    }
    const target = event.target.closest("a[data-drop-view]");
    if (pickerCard && target && rail?.contains(target)) {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      event.preventDefault();
      const card = pickerCard;
      cancel(); move(card, target.dataset.dropView);
      return;
    }
    const grip = event.target.closest(".job-move-grip");
    if (grip) {
      const card = grip.closest(".job[data-move-job]");
      cancel();
      if (card && showTargets(false)) { pickerGrip = grip; pickerCard = card; }
    } else if (rail && !rail.contains(event.target)) cancel();
  },true);
  document.addEventListener("contextmenu",event => {
    if (press && event.target instanceof Element && event.target.closest(".job") === press.card) event.preventDefault();
  });
  window.addEventListener("pagehide",cancel);
})();

(() => {
  "use strict";
  let rail, frame = 0;
  function checkDock() {
    frame = 0;
    if (!rail?.isConnected) return;
    const threshold = parseFloat(getComputedStyle(rail).top);
    const docked = scrollY > 0 && Number.isFinite(threshold) &&
      Math.abs(rail.getBoundingClientRect().top - threshold) <= 1;
    rail.toggleAttribute("data-docked", docked);
  }
  function queueDock() {
    if (!frame && rail) frame = requestAnimationFrame(checkDock);
  }
  function locateRail() {
    rail = document.querySelector("#main > [data-job-views]");
    queueDock();
  }
  document.addEventListener("DOMContentLoaded", locateRail);
  window.addEventListener("ajob:view-shown", locateRail);
  window.addEventListener("scroll", queueDock, {passive:true});
  window.addEventListener("resize", queueDock, {passive:true});
  window.addEventListener("pageshow", queueDock);
})();



document.addEventListener("DOMContentLoaded", () => {
  const headers = {"X-AJob-Notes":"1"};
  let current = null;
  const url = job => "/jobs/" + job + "/personal-note";
  const setOpen = (entry, open) => {
    entry.form.hidden = !open;
    entry.button.setAttribute("aria-expanded", String(open));
  };
  const setValue = (entry, value) => {
    entry.field.value = value;
    entry.mirror.textContent = value + "\n ";
  };
  const mark = (job, note) => {
    for (const button of document.querySelectorAll("[data-note-job]")) {
      if (button.dataset.noteJob === job) button.classList.toggle("has-note", Boolean(note));
    }
  };
  document.addEventListener("click", async event => {
    if (!(event.target instanceof Element)) return;
    const cancel = event.target.closest(".card-note-cancel");
    if (cancel && current?.form.contains(cancel) && !current.saving) {
      setValue(current,current.data.note);
      current.message.textContent = "";
      current.actions.hidden = true;
      current.button.focus({preventScroll:true});
      return;
    }
    const button = event.target.closest("button[data-note-job]");
    if (!button) return;
    event.preventDefault();
    if (current?.saving) return;
    if (current?.button === button && !current.form.hidden) {
      setOpen(current, false); current = null; return;
    }
    const job = button.dataset.noteJob;
    if (!/^[1-9][0-9]{0,17}$/.test(job)) return;
    const form = button.closest(".job").querySelector(".card-note-preview");
    if (!form) return;
    if (current) setOpen(current, false);
    const entry = { job, button, form, field:form.querySelector("textarea"),
      message:form.querySelector(".card-note-status"), actions:form.querySelector(".card-note-actions"),
      mirror:form.querySelector(".card-note-mirror"), data:null, saving:false };
    current = entry;
    setValue(entry, "");
    entry.field.disabled = true; entry.actions.hidden = true;
    entry.message.textContent = "Loading...";
    setOpen(entry, true);
    try {
      const result = await fetch(url(job), {headers, cache:"no-store"});
      if (!result.ok) throw new Error("Could not load the note. Tap the icon to retry.");
      const data = await result.json();
      if (current !== entry || !form.isConnected) return;
      entry.data = data; mark(job, data.note);
      setValue(entry, data.note);
      entry.field.disabled = false; entry.message.textContent = "";
    } catch (error) {
      if (current === entry) entry.message.textContent = error.message;
    }
  });
  document.addEventListener("focusin", event => {
    if (current?.data && event.target === current.field) current.actions.hidden = false;
  });
  document.addEventListener("input", event => {
    if (event.target === current?.field) current.mirror.textContent = current.field.value + "\n ";
  });
  window.addEventListener("ajob:view-shown", () => {
    if (current && !current.form.isConnected) current = null;
  });
  document.addEventListener("submit", async event => {
    if (!current || event.target !== current.form) return;
    event.preventDefault();
    if (!current.data || current.saving) return;
    const entry = current;
    const controls = [...entry.actions.querySelectorAll("button")];
    entry.saving = true;
    entry.field.readOnly = true;
    controls.forEach(button => button.disabled = true);
    entry.message.textContent = "Saving...";
    try {
      const result = await fetch(url(entry.job), {method:"POST", headers:{...headers,"Content-Type":"application/json"},
        body:JSON.stringify({note:entry.field.value,token:entry.data.token})});
      if (!result.ok) throw new Error(await result.text());
      const data = await result.json();
      entry.data = data;
      setValue(entry, data.note); mark(entry.job,data.note);
      entry.actions.hidden = true;
      entry.message.textContent = "";
      if (entry.form.isConnected) entry.button.focus({preventScroll:true});
      window.dispatchEvent(new Event("ajob:job-list-updated"));
    } catch (error) { entry.message.textContent = error.message || "Could not save. Try again."; }
    finally {
      entry.field.readOnly = false; entry.saving = false;
      controls.forEach(button => button.disabled = false);
    }
  });
});
