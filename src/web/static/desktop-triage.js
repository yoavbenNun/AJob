(() => {
  let dragged = null, hovered = null, pending = false, undoAction = null;
  const grips = [...document.querySelectorAll('.triage-grip[draggable=true]')];
  const targets = [...document.querySelectorAll('[data-triage-target]')];
  const dropTargets = targets.filter(node => !node.hasAttribute('data-triage-drop-disabled'));
  const feedback = document.querySelector('.triage-feedback');
  const undo = feedback.querySelector('.triage-undo');
  const close = feedback.querySelector('.triage-close');
  function notify(message, callback = null) {
    undoAction = callback;
    feedback.querySelector('span').textContent = message;
    feedback.hidden = false;
    undo.hidden = !callback;
  }
  close.addEventListener('click', () => { feedback.hidden = true; });
  undo.addEventListener('click', async () => {
    if (!undoAction || pending) return;
    undo.disabled = true;
    try { await undoAction(); } catch (e) { notify(e.message, undoAction); }
    finally { undo.disabled = false; }
  });
  async function dismiss(card, action, reason) {
    const fields = {action, csrf_token:card.dataset.triageCsrf};
    if (reason) fields.reason = reason;
    const r = await fetch('/jobs/' + encodeURIComponent(card.dataset.jobId) + '/dismissal', {
      method:'POST', credentials:'same-origin',
      body:new URLSearchParams(fields)
    });
    const result = r.ok ? await r.json() : null;
    if (!result || result.status !== (action === 'dismiss' ? 'ignored' : card.dataset.status)) {
      throw Error(action === 'dismiss' ? 'Could not dismiss this job.' : 'Could not restore this job.');
    }
    return result;
  }
  function changeStageCount(stage, delta) {
    const target = targets.find(node => node.dataset.triageTarget === stage);
    const count = target?.querySelector('strong');
    if (count) count.textContent = Math.max(0, Number(count.textContent) + delta);
  }
  function updateShown() {
    const shown = document.querySelector('.results-meta .count');
    const visible = document.querySelectorAll('.job-card:not([hidden])').length;
    if (shown) shown.textContent = visible + ' shown';
    const grid = document.querySelector('.job-grid');
    if (!grid) return;
    let empty = document.querySelector('#desktop-empty-results');
    if (visible === 0 && !empty) {
      empty = document.createElement('div');
      empty.id = 'desktop-empty-results';
      empty.className = 'empty';
      const heading = document.createElement('h2');
      heading.textContent = 'No matching jobs';
      empty.append(heading);
      grid.after(empty);
    }
    if (empty) empty.hidden = visible > 0;
  }
  function changeCount(card, delta) {
    changeStageCount(card.dataset.triageStage, delta);
    updateShown();
  }
  document.querySelectorAll('.triage-dismiss').forEach(button => {
    button.addEventListener('click', async () => {
      if (pending) return;
      pending = true;
      const card = button.closest('.job-card');
      button.disabled = true;
      try {
        const result = await dismiss(card, 'dismiss', button.dataset.reason);
        card.hidden = true;
        changeCount(card, -1);
        notify(result.reason_saved === false ? 'Job dismissed. Reason not saved.' : 'Job dismissed.', async () => {
          pending = true;
          try {
            await dismiss(card, 'restore');
            card.hidden = false;
            changeCount(card, 1);
            notify('Job restored.');
            card.dispatchEvent(new CustomEvent('ajob:focused-restored', {bubbles:true}));
            button.focus();
          } finally { pending = false; }
        });
        undo.focus();
      } catch (failure) { notify(failure.message); }
      finally { button.disabled = false; pending = false; }
    });
  });
  function reset() {
    dragged?.classList.remove('triage-dragging');
    targets.forEach(node => node.classList.remove('triage-target', 'triage-over'));
    dragged = null;
    hovered = null;
  }
  grips.forEach(grip => {
    grip.addEventListener('dragstart', event => {
      if (pending || event.target !== grip) { event.preventDefault(); return; }
      const card = grip.closest('.job-card');
      dragged = card;
      event.dataTransfer.setData('text/plain', card.dataset.jobId);
      event.dataTransfer.effectAllowed = 'move';
      const chip = document.createElement('div');
      chip.className = 'triage-drag-preview';
      chip.textContent = card.querySelector('h2').textContent.trim();
      chip.setAttribute('aria-hidden','true');
      document.body.append(chip);
      event.dataTransfer.setDragImage(chip, 14, 18);
      requestAnimationFrame(() => chip.remove());
      card.classList.add('triage-dragging');
      dropTargets.forEach(node => node.classList.add('triage-target'));
    });
    grip.addEventListener('dragend', reset);
  });
  dropTargets.forEach(node => {
    node.addEventListener('dragover', event => {
      if (!dragged || pending) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
      if (hovered !== node) {
        hovered?.classList.remove('triage-over');
        node.classList.add('triage-over');
        hovered = node;
      }
    });
    node.addEventListener('dragleave', event => {
      if (!node.contains(event.relatedTarget)) {
        node.classList.remove('triage-over');
        if (hovered === node) hovered = null;
      }
    });
    node.addEventListener('drop', async event => {
      if (!dragged || pending) return;
      event.preventDefault();
      const card = dragged;
      reset();
      await moveCard(card, node);
    });
  });

  document.querySelectorAll('[data-focused-move]').forEach(button => {
    button.addEventListener('click', () => {
      const target = dropTargets.find(item => item.dataset.triageTarget === button.dataset.focusedMove);
      if (target && !pending) moveCard(button.closest('.job-card'), target);
    });
  });

  async function moveCard(card, node) {
      const from = card.dataset.triageStage;
      const to = node.dataset.triageTarget;
      if (from === to) return;
      const active = targets.find(target => target.getAttribute('aria-current') === 'page');
      const leavesView = Boolean(active ? active.dataset.triageTarget !== to : card.closest('.focused-grid'));
      pending = true;
      feedback.hidden = true;
      card.setAttribute('aria-busy', 'true');
      card.classList.add('triage-saving');
      // React immediately. Counts and success feedback are committed only after the server confirms.
      if (leavesView) card.hidden = true;
      try {
        const response = await fetch('/jobs/' + encodeURIComponent(card.dataset.jobId) + '/status', {
          method: 'POST', credentials: 'same-origin',
          headers: {Accept: 'application/json'},
          body: new URLSearchParams({status: to,
            expected_status: card.dataset.status, csrf_token: card.dataset.triageCsrf})
        });
        if (!response.ok) {
          throw Error(response.status === 409 ? 'This job changed. Refresh and try again.' : 'Could not save the status. Please try again.');
        }
        const saved = await response.json();
        if (saved.stage !== to || !['new', 'reviewed', 'applied'].includes(saved.status)) {
          throw Error('Could not confirm the save. Refresh to check the current status.');
        }
        const badge = card.querySelector('.status');
        if (badge) {
          badge.classList.remove('status--' + card.dataset.status);
          badge.classList.add('status--' + saved.status);
          badge.textContent = node.querySelector('span').textContent.trim();
        }
        card.dataset.status = saved.status;
        card.dataset.triageStage = saved.stage;
        card.querySelectorAll('[data-focused-move]').forEach(button => {
          const active = button.dataset.focusedMove === saved.stage;
          button.disabled = active;
          button.setAttribute('aria-pressed', String(active));
        });
        changeStageCount(from, -1);
        changeStageCount(saved.stage, 1);
        updateShown();
        document.dispatchEvent(new CustomEvent('ajob:status-saved', {detail: 'move'}));
      } catch (failure) {
        card.hidden = false;
        updateShown();
        notify(failure instanceof TypeError
          ? 'Could not confirm the save. Refresh to check the current status.'
          : failure.message);
      } finally {
        card.classList.remove('triage-saving');
        card.removeAttribute('aria-busy');
        pending = false;
      }
  }
})();
