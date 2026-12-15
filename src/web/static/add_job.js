(() => {
  const setup = () => {
    const trigger = document.querySelector('[data-add-job-open]');
    const dialog = document.querySelector('.add-job-dialog');
    if (!trigger || !dialog || trigger.dataset.ready) return;
    trigger.dataset.ready = 'true';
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
    trigger.onclick = () => { message.textContent = ''; dialog.showModal(); };
    dialog.querySelector('[data-add-job-close]').onclick = close;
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
