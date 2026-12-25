// The landing page's request form (issue #355). Without this script the page still reads, switches
// language and signs in; only sending the form needs it (the button stays disabled without it).
// The API answers the same whatever it did with a request, so the page shows the same "sent"
// state for every accepted answer, and its own state only when the server could not be reached or
// asked to wait.
(() => {
  const form = document.querySelector('form.request');
  const sent = document.querySelector('.sent');
  if (!form || !sent) return;
  const button = form.querySelector('button[type="submit"]');
  const errors = {
    network: form.querySelector('[data-error="network"]'),
    limited: form.querySelector('[data-error="limited"]'),
  };
  const fields = [...form.querySelectorAll('input[name]:not([name="website"]), textarea[name]')];

  function showError(kind) {
    for (const [name, element] of Object.entries(errors)) element.hidden = name !== kind;
  }

  function markInvalid() {
    let first = null;
    for (const field of fields) {
      const valid = field.checkValidity();
      field.setAttribute('aria-invalid', valid ? 'false' : 'true');
      if (!valid && !first) first = field;
    }
    return first;
  }

  for (const field of fields) {
    field.addEventListener('input', () => {
      if (field.getAttribute('aria-invalid') === 'true' && field.checkValidity()) {
        field.setAttribute('aria-invalid', 'false');
      }
    });
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    showError(null);
    const invalid = markInvalid();
    if (invalid) {
      invalid.focus();
      invalid.reportValidity();
      return;
    }
    const data = new FormData(form);
    // One line each: the API refuses line breaks, so the note's become spaces here.
    const oneLine = (value) =>
      String(value ?? '')
        .replace(/\s+/g, ' ')
        .trim();
    const body = {
      displayName: oneLine(data.get('displayName')),
      email: oneLine(data.get('email')),
    };
    const note = oneLine(data.get('note'));
    if (note) body.note = note;
    const trap = oneLine(data.get('website'));
    if (trap) body.website = trap;

    button.disabled = true;
    form.setAttribute('aria-busy', 'true');
    let status = 0;
    try {
      const response = await fetch('/api/v1/access-requests', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify(body),
        credentials: 'omit',
        cache: 'no-store',
      });
      status = response.status;
    } catch {
      status = 0;
    } finally {
      button.disabled = false;
      form.removeAttribute('aria-busy');
    }
    if (status >= 200 && status < 300) {
      form.reset();
      for (const field of fields) field.removeAttribute('aria-invalid');
      form.hidden = true;
      sent.hidden = false;
      sent.querySelector('p').focus();
    } else {
      showError(status === 429 ? 'limited' : 'network');
    }
  });

  sent.querySelector('[data-again]').addEventListener('click', () => {
    sent.hidden = true;
    form.hidden = false;
    fields[0].focus();
  });

  button.disabled = false;
})();
