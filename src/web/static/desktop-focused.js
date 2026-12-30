
(() => {
  'use strict';
  let cleanup, observer;
  function setup() {
  cleanup?.abort(); observer?.disconnect();
  cleanup = new AbortController();
  const options = {signal:cleanup.signal};
  const grid = document.querySelector('.focused-grid');
  if (!grid) return;
  const gridView = new URL(location.href).searchParams.get('relevance') || 'relevant';
  const inbox = grid.querySelector('.focused-inbox');
  const cards = [...grid.querySelectorAll('.job-card')];
  const rows = [...inbox.querySelectorAll('[data-focused-id]')];
  const pairs = new Map(cards.map(card => [card.dataset.jobId, card]));
  let selected = null;
  const available = () => rows.filter(row => !pairs.get(row.dataset.focusedId)?.hidden);
  function choose(id, historyMode = null) {
    const choices = available();
    const row = choices.find(item => item.dataset.focusedId === id) || choices[0];
    selected = row?.dataset.focusedId || null;
    for (const item of rows) {
      const active = item.dataset.focusedId === selected;
      item.hidden = !!pairs.get(item.dataset.focusedId)?.hidden;
      const stage = item.querySelector('[data-focused-row-stage]');
      if (stage) {
        const saved = pairs.get(item.dataset.focusedId)?.querySelector('[data-apply-stage]')?.textContent.trim();
        stage.textContent = saved || '';
        stage.hidden = !saved;
      }
      if (active) item.setAttribute('aria-current','true');
      else item.removeAttribute('aria-current');
    }
    for (const card of cards) card.toggleAttribute('data-focused-active', card.dataset.jobId === selected);
    if (historyMode && selected) {
      const url = new URL(location.href);
      url.searchParams.set('selected', selected);
      history[historyMode](history.state, '', url);
    }
  }
  function selectedFromUrl() { return new URL(location.href).searchParams.get('selected'); }
  inbox.addEventListener('click', event => {
    const row = event.target.closest('[data-focused-id]');
    if (row && !row.hidden && row.dataset.focusedId !== selected) choose(row.dataset.focusedId, 'pushState');
  });
  inbox.addEventListener('keydown', event => {
    const row = event.target.closest('[data-focused-id]');
    if (!row) return;
    const visible = available();
    const index = visible.indexOf(row);
    const next = {ArrowDown:index+1,ArrowUp:index-1,Home:0,End:visible.length-1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const target = visible[Math.max(0, Math.min(next, visible.length-1))];
    if (target) { choose(target.dataset.focusedId, 'pushState'); target.focus(); }
  });
  grid.addEventListener('ajob:focused-restored', event => choose(event.target.dataset.jobId, 'replaceState'));
  window.addEventListener('popstate', () => {
    if (grid.isConnected && (new URL(location.href).searchParams.get('relevance') || 'relevant') === gridView) choose(selectedFromUrl());
  }, options);
  // Existing triage logic owns hidden state, counts, status writes and undo.
  // React only to its actual card visibility; never hide a card via hidden ourselves.
  observer = new MutationObserver(() => choose(selected));
  observer.observe(grid.querySelector('.job-grid'), {
    subtree:true,attributes:true,attributeFilter:['hidden']
  });
  choose(selectedFromUrl(), 'replaceState');
  inbox.hidden = false;
  grid.classList.add('focused-ready');
  }
  setup();
  document.addEventListener('ajob:tab-render', setup);
})();
