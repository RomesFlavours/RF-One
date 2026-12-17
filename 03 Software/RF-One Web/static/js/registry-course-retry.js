// Update only the failed delivery so other employees' results stay available.
document.querySelectorAll('[data-retry-delivery]').forEach(function (form) {
  form.addEventListener('submit', async function (event) {
    event.preventDefault();
    const status = form.previousElementSibling.querySelector('[role=status]');
    const button = form.querySelector('button');
    const data = new FormData(form);
    data.set('action', 'resend');
    button.disabled = true;
    try {
      const response = await fetch(form.action, {
        method: 'POST', body: data, headers: {Accept: 'application/json'}
      });
      if (!response.ok) throw new Error();
      const result = await response.json();
      status.textContent = result.message;
      if (!result.retry) form.remove();
    } catch {
      status.textContent = 'Delivery could not be confirmed. Check the employee card before retrying.';
    } finally {
      button.disabled = false;
    }
  });
});
