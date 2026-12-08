(() => {
  'use strict';
  const editor = document.getElementById('legal-template');
  const count = document.querySelector('[data-legal-count]');
  const forms = [...document.querySelectorAll('form[data-legal-guard]')];
  let submitting = false;
  const changed = form => [...form.querySelectorAll('input:not([type=hidden]), textarea')].some(field => field.value !== field.defaultValue);
  function update(form) {
    const note = form.querySelector('[data-legal-dirty]');
    if (note) { note.hidden = false; note.dataset.dirty = String(changed(form)); note.textContent = changed(form) ? 'Есть несохранённые изменения' : 'Нет несохранённых изменений'; }
    if (count && editor) count.textContent = `${editor.value.length} / 30 000`;
  }
  if (editor) document.querySelectorAll('.legal-variable').forEach(button => {
    button.addEventListener('click', () => {
      const token = button.dataset.token;
      if (editor.value.length - (editor.selectionEnd - editor.selectionStart) + token.length > editor.maxLength) return;
      editor.setRangeText(token, editor.selectionStart, editor.selectionEnd, 'end');
      editor.focus();
      editor.dispatchEvent(new Event('input', {bubbles:true}));
    });
  });
  forms.forEach(form => { form.addEventListener('input', () => update(form)); form.addEventListener('change', () => update(form)); form.addEventListener('submit', event => { if (!event.defaultPrevented) submitting = true; }); update(form); });
  window.addEventListener('beforeunload', event => { if (!submitting && forms.some(changed)) { event.preventDefault(); event.returnValue = ''; } });
  window.addEventListener('pageshow', () => { submitting = false; forms.forEach(update); });
})();
