(() => {
  const setup = () => {
    const trigger = document.querySelector('[data-add-job-open]');
    const dialog = document.querySelector('.add-job-dialog');
    if (!trigger || !dialog || trigger.dataset.ready) return;
    trigger.dataset.ready = 'true';
    const inline = dialog.hasAttribute('data-inline-job-bubble');
    const form = dialog.querySelector('form');
    const manual = dialog.querySelector('details');
    const fields = manual.querySelector('fieldset');
    const message = form.querySelector('[role=status]');
    const submit = form.querySelector('[type=submit]');
    const close = () => { if (!submit.disabled) dialog.close(); };
    const toast = document.querySelector('.add-job-toast');
    try {
      if (sessionStorage.getItem('ajob-added') === location.pathname + location.search) {
        sessionStorage.removeItem('ajob-added');
        toast.hidden = false;
        setTimeout(() => { toast.hidden = true; }, 3000);
      }
    } catch (_) { /* Optional storage on restricted browsers. */ }
    trigger.onclick = () => {
      if (dialog.open) { close(); return; }
      message.textContent = '';
      if (inline) {
        dialog.show();
        trigger.setAttribute('aria-expanded', 'true');
        form.elements.url.focus();
      } else dialog.showModal();
    };
    const closeButton = dialog.querySelector('[data-add-job-close]');
    if (closeButton) closeButton.onclick = close;
    if (inline) {
      dialog.addEventListener('close', () => trigger.setAttribute('aria-expanded', 'false'));
      document.addEventListener('pointerdown', e => {
        if (dialog.open && !dialog.contains(e.target) && !trigger.contains(e.target)) close();
      });
      dialog.addEventListener('keydown', e => {
        if (e.key === 'Escape' && !submit.disabled) {
          e.preventDefault(); close(); trigger.focus();
        }
      });
    }
    dialog.addEventListener('cancel', e => { if (submit.disabled) e.preventDefault(); });
    manual.ontoggle = () => { fields.disabled = !manual.open; };
    form.onsubmit = async (e) => {
      e.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      message.textContent = manual.open ? 'Saving…' : 'Reading the job posting…';
      try {
        const resp = await fetch(form.dataset.addUrl, {
          method: 'POST', credentials: 'same-origin',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(Object.fromEntries(new FormData(form))),
        });
        const data = await resp.json();
        if (!resp.ok || !data.added) {
          message.textContent = data.message || 'Could not add this job.';
          if (inline && resp.status === 422) manual.hidden = false;
          return;
        }
        try {
          const target = new URL(form.dataset.successUrl, location.origin);
          sessionStorage.setItem('ajob-added', target.pathname + target.search);
        } catch (_) { /* Navigation still works. */ }
        location.assign(form.dataset.successUrl);
      } catch (_) {
        message.textContent = 'Could not add this job. Try again.';
      } finally {
        submit.disabled = false;
      }
    };
  };
  setup();
  new MutationObserver(setup).observe(document.body, {childList:true, subtree:true});
})();
