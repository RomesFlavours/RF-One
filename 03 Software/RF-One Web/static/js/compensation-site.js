(() => {
  const site = document.querySelector('[data-payroll-site]');
  const results = document.querySelector('[data-payroll-results]');
  if (!site || !results) return;
  const form = site.form;
  const button = form.querySelector('[data-location-submit]');
  if (button) button.hidden = true;
  const initial = site.value;
  let dirty = false;
  results.addEventListener('input', event => {
    if (event.target.form?.method === 'post') dirty = true;
  });
  const employee = document.querySelector('[data-payroll-employee]');
  const details = document.querySelector('[data-rate-details]');
  const originalEmployee = employee?.value;
  if (employee && details) {
    employee.addEventListener('change', () => {
      if (dirty && !window.confirm('Discard unsaved changes and switch employee?')) {
        employee.value = originalEmployee;
        return;
      }
      dirty = false;
      details.hidden = true;
      if (employee.value) employee.form.requestSubmit();
    });
  }
  site.addEventListener('change', () => {
    if (dirty && !window.confirm('Discard unsaved changes and switch payroll location?')) {
      site.value = initial;
      return;
    }
    dirty = false;
    results.hidden = true;
    if (site.value && form.checkValidity()) form.requestSubmit();
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      site.value = initial;
      results.hidden = false;
      if (employee) employee.value = originalEmployee;
      if (details) details.hidden = false;
    }
  });
})();
